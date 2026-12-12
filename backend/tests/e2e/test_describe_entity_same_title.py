"""describe_entity when a name fits more than one entity.

A title is not unique: two agents can each publish an "Invoices list". Asking
for it by name used to fail the whole tool call with the database's "Multiple
rows were found when one or none was required", and the agent carried on
without the entity. The contract now: the entity of an agent attached to the
conversation wins; otherwise the tool lists the candidates with their ids, and
asking by id always works.

Run:
    cd backend && uv run pytest tests/e2e/test_describe_entity_same_title.py -v
"""
import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.user import User

CHINOOK = (Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite").resolve()

CODE = """
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame([{"invoice": 1, "total": 10}])
"""


def _hdr(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    info = whoami(token)
    return {"token": token, "org_id": info["organizations"][0]["id"], "user_id": info["id"]}


def _entity(test_client, admin, title, data_source_ids=(), description=None):
    resp = test_client.post(
        "/api/entities",
        json={
            "type": "model", "title": title, "slug": f"inv-{uuid.uuid4().hex[:8]}", "code": CODE,
            "description": description,
            "data": {"rows": [{"invoice": 1, "total": 10}], "columns": [{"field": "invoice"}, {"field": "total"}]},
            "status": "published", "data_source_ids": list(data_source_ids),
        },
        headers=_hdr(admin["token"], admin["org_id"]),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _describe(admin, name_or_id, attached=()):
    """The tool's final payload. `attached`: ids of the agents (data sources)
    on the conversation, as the context hub carries them in a real run."""
    from app.ai.tools.implementations.describe_entity import DescribeEntityTool

    async def _run():
        async with async_session_maker() as db:
            org = await db.get(Organization, admin["org_id"])
            user = await db.get(User, admin["user_id"])
            ctx = {"db": db, "organization": org, "user": user, "settings": await org.get_settings(db)}
            if attached:
                ctx["context_hub"] = SimpleNamespace(
                    db=db, organization=org, user=user,
                    data_sources=[SimpleNamespace(id=i) for i in attached])
            events = [e async for e in DescribeEntityTool().run_stream({"name_or_id": name_or_id}, ctx)]
            return events[-1].payload

    return asyncio.run(_run())


@pytest.mark.e2e
def test_a_name_that_fits_two_entities_lists_both_instead_of_failing(test_client, admin):
    title = f"Invoices list {uuid.uuid4().hex[:6]}"
    first, second = _entity(test_client, admin, title), _entity(test_client, admin, title)

    payload = _describe(admin, title)

    assert payload["output"]["success"] is False
    error = payload["observation"]["error"]
    assert error["type"] == "ambiguous"
    assert {m["id"] for m in error["matches"]} == {first["id"], second["id"]}
    # The ids reach the model in the text it reads, not only in a structure.
    assert first["id"] in payload["observation"]["summary"]
    assert second["id"] in payload["observation"]["summary"]


@pytest.mark.e2e
def test_asking_by_id_returns_that_entity_even_when_its_title_is_shared(test_client, admin):
    title = f"Invoices list {uuid.uuid4().hex[:6]}"
    _entity(test_client, admin, title)
    wanted = _entity(test_client, admin, title)

    payload = _describe(admin, wanted["id"])

    assert payload["output"]["success"], payload["output"]["errors"]
    assert payload["output"]["entity_id"] == wanted["id"]


@pytest.mark.e2e
def test_the_entity_of_the_conversations_agent_wins_over_a_namesake(test_client, admin, create_data_source):
    if not CHINOOK.exists():
        pytest.skip(f"SQLite test database missing at {CHINOOK}")
    title = f"Invoices list {uuid.uuid4().hex[:6]}"
    agent = create_data_source(
        name="Chinook", type="sqlite", config={"database": str(CHINOOK)}, credentials={},
        user_token=admin["token"], org_id=admin["org_id"])
    _entity(test_client, admin, title)
    here = _entity(test_client, admin, title, data_source_ids=[agent["id"]])

    payload = _describe(admin, title, attached=[agent["id"]])

    assert payload["output"]["success"], payload["output"]["errors"]
    assert payload["output"]["entity_id"] == here["id"]


@pytest.mark.e2e
def test_a_unique_name_still_resolves_by_title(test_client, admin):
    title = f"Invoices list {uuid.uuid4().hex[:6]}"
    only = _entity(test_client, admin, title)

    payload = _describe(admin, title.upper())

    assert payload["output"]["success"], payload["output"]["errors"]
    assert payload["output"]["entity_id"] == only["id"]


@pytest.mark.e2e
def test_the_conversations_entity_wins_however_many_newer_namesakes_there_are(test_client, admin, create_data_source):
    """More namesakes than the tool lists, all newer than the one that
    belongs to this conversation's agent: it is still the one returned."""
    from app.ai.tools.implementations.describe_entity import MAX_AMBIGUOUS

    if not CHINOOK.exists():
        pytest.skip(f"SQLite test database missing at {CHINOOK}")
    title = f"Invoices list {uuid.uuid4().hex[:6]}"
    agent = create_data_source(
        name="Chinook", type="sqlite", config={"database": str(CHINOOK)}, credentials={},
        user_token=admin["token"], org_id=admin["org_id"])
    here = _entity(test_client, admin, title, data_source_ids=[agent["id"]])
    for _ in range(MAX_AMBIGUOUS + 2):
        _entity(test_client, admin, title)

    payload = _describe(admin, title, attached=[agent["id"]])

    assert payload["output"]["success"], payload["output"]["errors"]
    assert payload["output"]["entity_id"] == here["id"]


@pytest.mark.e2e
def test_a_loose_name_returns_the_best_match_not_a_list(test_client, admin):
    """A word that several entities mention is a search, not a reference to
    one of them by name: it answers with the closest entity (its title before
    a description), as it did before names could be ambiguous."""
    word = f"revenue{uuid.uuid4().hex[:6]}"
    _entity(test_client, admin, "Orders by region", description=f"Mentions {word} in passing")
    titled = _entity(test_client, admin, f"Monthly {word} report")
    _entity(test_client, admin, "Customers", description=f"Also about {word}")

    payload = _describe(admin, word)

    assert payload["output"]["success"], payload["output"]["errors"]
    assert payload["output"]["entity_id"] == titled["id"]
