"""Which saved entities the planner gets to see for a turn.

- Discovery runs against the agents in play (the run's resolved agents),
  so an Auto report — no attachments — still surfaces the entities saved on
  the agents it executes against.
- Saved queries that share a word with the ask, in any script, are shown in
  full, best match first, however many newer ones sit on the agent.
- Every other one is still listed by title in the index (with its parameter
  names), so a synonym, another language or an inflected word never hides it.
  The index carries no stored rows.
- Entities on agents outside the run never appear, and neither does one that
  also reads an agent the user cannot reach.

Run:
    cd backend && uv run pytest tests/e2e/test_entity_context_discovery.py -v
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.ai.context.builders.entity_context_builder import EntityContextBuilder
from tests.fixtures.http import auth_headers as _hdr


CODE = "def generate_df(ds_clients, excel_files, params):\n    import pandas as pd\n    return pd.DataFrame({'a': [1]})\n"


def _entity(test_client, token, org_id, title, ds_ids, description=None, data=None, **fields):
    resp = test_client.post(
        "/api/entities/global",
        json={"type": "model", "title": title, "slug": f"q-{uuid.uuid4().hex[:10]}",
              "description": description, "code": CODE, "data": data or {}, "status": "published",
              "parameters": [{"name": "genre", "type": "string", "source": "input", "default": None, "required": False}],
              "data_source_ids": ds_ids, **fields},
        headers=_hdr(token, org_id),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _section(org_id, user_id, report_id, text, data_source_ids=None, top_k=5):
    async with async_session_maker() as db:
        org = await db.get(Organization, org_id)
        user = await db.get(User, user_id)
        report = None
        if report_id:
            report = (await db.execute(
                select(Report).options(selectinload(Report.data_sources)).where(Report.id == report_id)
            )).scalars().first()
        return await EntityContextBuilder(db, org, report, user=user).build_for_turn(
            top_k=top_k, require_source_assoc=True, user_text=text, data_source_ids=data_source_ids,
        )


async def _titles(org_id, user_id, report_id, text, data_source_ids=None, top_k=5):
    """The saved queries shown in full: the ones that match the ask."""
    section = await _section(org_id, user_id, report_id, text, data_source_ids, top_k)
    return [i.title for i in section.items]


async def _indexed(org_id, user_id, report_id, text, data_source_ids=None, top_k=5):
    """The saved queries listed by title only."""
    section = await _section(org_id, user_id, report_id, text, data_source_ids, top_k)
    return [i.title for i in section.index]


@pytest.fixture
def world(test_client, create_user, login_user, whoami, create_data_source, dynamic_sqlite_db, create_report):
    user = create_user()
    token = login_user(user["email"], user["password"])
    info = whoami(token)
    org_id = info["organizations"][0]["id"]
    admin = {"token": token, "user_id": info["id"]}

    def agent(name):
        return create_data_source(name=name, type="sqlite", config={"database": dynamic_sqlite_db},
                                  credentials={}, user_token=token, org_id=org_id)

    music = agent(f"music_{uuid.uuid4().hex[:4]}")
    other = agent(f"other_{uuid.uuid4().hex[:4]}")
    albums = _entity(test_client, token, org_id, "Albums by Genre", [music["id"]])
    _entity(test_client, token, org_id, "Payroll by Department", [other["id"]])
    attached = create_report(title="attached", user_token=token, org_id=org_id, data_sources=[music["id"]])
    auto = create_report(title="auto", user_token=token, org_id=org_id, data_sources=[])
    return {"admin": admin, "org_id": org_id, "music": music, "other": other, "albums": albums,
            "attached": attached["id"], "auto": auto["id"]}


@pytest.mark.e2e
def test_keyword_match_surfaces_the_entity_on_an_attached_report(world):
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"], "show me all rock albums"))
    assert titles == ["Albums by Genre"]


@pytest.mark.e2e
def test_auto_report_discovers_entities_on_the_runs_agents(world):
    """No attachments on the report, but the run resolves to the music agent."""
    with_run_agents = asyncio.run(_titles(
        world["org_id"], world["admin"]["user_id"], world["auto"], "show me all rock albums",
        data_source_ids=[world["music"]["id"]],
    ))
    assert with_run_agents == ["Albums by Genre"]
    without = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["auto"], "show me all rock albums"))
    assert without == [], "no agents in play means no entities, never the whole org"


@pytest.mark.e2e
@pytest.mark.parametrize("text", ["which rock records do we have?", "why didnt u use the saved query?"])
def test_an_ask_that_matches_nothing_still_sees_the_catalog(world, text):
    section = asyncio.run(_section(world["org_id"], world["admin"]["user_id"], world["attached"], text))
    assert section.items == []
    assert [(e.title, e.parameters) for e in section.index] == [("Albums by Genre", ["genre"])]
    assert "Albums by Genre" in section.render(), "the planner must at least see what exists on its agents"


@pytest.mark.e2e
def test_entities_on_agents_outside_the_run_never_appear(world):
    section = asyncio.run(_section(world["org_id"], world["admin"]["user_id"], world["attached"], "payroll by department"))
    assert "Payroll by Department" not in section.render()


@pytest.mark.e2e
def test_discovered_entities_carry_their_declared_parameters(world):
    """An entity reaches the planner with the values it accepts.

    Without them the reader cannot tell a parameterized saved query from a
    fixed one, and asks for a rebuild instead of passing values.
    """
    section = asyncio.run(_section(
        world["org_id"], world["admin"]["user_id"], world["attached"], "show me all rock albums",
    ))
    item = next(i for i in section.items if i.title == "Albums by Genre")
    assert [p["name"] for p in (item.parameters or [])] == ["genre"]
    assert '<param name="genre"' in section.render()


def _others(test_client, world, n, title="Weekly report {i}"):
    """``n`` saved queries on the music agent, newer than anything created before."""
    return [_entity(test_client, world["admin"]["token"], world["org_id"],
                    title.format(i=i), [world["music"]["id"]]) for i in range(n)]


@pytest.mark.e2e
@pytest.mark.parametrize("title,text", [
    ("העברות בינלאומיות - דוח יומי", "כמה העברות יצאו לספקים השבוע"),
    ("دفعات الموردين الشهرية", "كم دفعات تمت هذا الأسبوع"),
    # A capital outside ASCII: SQLite's LIKE does not fold its case.
    ("Übersicht Umsatz", "zeig mir die übersicht"),
    ("Отчет по продажам", "покажи отчет"),
    # A Latin name with a Hebrew prefix, or CJK text, glued to it.
    ("Salesforce pipeline", "כמה לידים יש בSalesforce השבוע"),
    ("Salesforce pipeline", "查看Salesforce数据"),
])
def test_an_ask_in_any_script_finds_the_match_behind_newer_ones(test_client, world, title, text):
    _entity(test_client, world["admin"]["token"], world["org_id"], title, [world["music"]["id"]])
    _others(test_client, world, 6)
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"], text))
    assert titles == [title]


@pytest.mark.e2e
def test_an_inflected_word_is_left_to_the_index(test_client, world):
    """"ההעברות" (the transfers) is not cut down to "העברות": a leading letter
    is often part of the word, so stripping it matched unrelated queries
    ("הוצאות", expenses, inside "תוצאות", results). The title is in the index."""
    token, org_id, music = world["admin"]["token"], world["org_id"], [world["music"]["id"]]
    _entity(test_client, token, org_id, "העברות בינלאומיות", music)
    _entity(test_client, token, org_id, "תוצאות סקר", music)
    args = (org_id, world["admin"]["user_id"], world["attached"])
    assert "העברות בינלאומיות" in asyncio.run(_indexed(*args, "מה המצב היום עם ההעברות?"))
    assert asyncio.run(_titles(*args, "כל ההוצאות")) == []


@pytest.mark.e2e
def test_the_best_match_wins_over_any_number_of_newer_weaker_ones(test_client, world):
    """Ranked before it is cut: sixty newer queries share one common word with
    the ask, the oldest shares them all."""
    token, org_id, music = world["admin"]["token"], world["org_id"], [world["music"]["id"]]
    _entity(test_client, token, org_id, "Churn report by region", music)
    _others(test_client, world, 60)
    titles = asyncio.run(_titles(org_id, world["admin"]["user_id"], world["attached"],
                                 "show the churn report by region"))
    assert titles[0] == "Churn report by region"
    assert len(titles) == 5


@pytest.mark.e2e
def test_a_query_on_several_agents_is_listed_once(test_client, world):
    token, org_id = world["admin"]["token"], world["org_id"]
    both = [world["music"]["id"], world["other"]["id"]]
    for title in ("Shared ledger", "Shared inventory"):
        _entity(test_client, token, org_id, title, both)
    args = (org_id, world["admin"]["user_id"], world["auto"], "ledger", both)
    assert asyncio.run(_titles(*args)) == ["Shared ledger"]
    assert asyncio.run(_indexed(*args)) == ["Albums by Genre", "Payroll by Department", "Shared inventory"]


def _member(test_client, world, create_user, whoami, login_user):
    """A member of the organization with no grant on any agent."""
    email = f"member_{uuid.uuid4().hex[:6]}@test.com"
    invited = test_client.post(
        f"/api/organizations/{world['org_id']}/members",
        json={"organization_id": world["org_id"], "email": email, "role": "member"},
        headers=_hdr(world["admin"]["token"], world["org_id"]))
    assert invited.status_code == 200, invited.text
    user = create_user(email=email)
    return whoami(login_user(user["email"], user["password"]))["id"]


@pytest.mark.e2e
def test_a_query_that_also_reads_an_agent_the_user_cannot_reach_is_not_named(
    test_client, world, create_user, whoami, login_user,
):
    """describe_entity would refuse it, so its title is not given away."""
    _entity(test_client, world["admin"]["token"], world["org_id"], "Payroll against royalties",
            [world["music"]["id"], world["other"]["id"]])
    member = _member(test_client, world, create_user, whoami, login_user)
    seen = {
        who: asyncio.run(_section(world["org_id"], who, world["attached"], "payroll against royalties")).render()
        for who in (member, world["admin"]["user_id"])
    }
    assert "Payroll against royalties" not in seen[member] and "Albums by Genre" in seen[member]
    assert "Payroll against royalties" in seen[world["admin"]["user_id"]]


@pytest.mark.e2e
def test_queries_with_the_same_title_are_told_apart_by_id(test_client, world):
    twins = _others(test_client, world, 2, title="Invoices list")
    section = asyncio.run(_section(world["org_id"], world["admin"]["user_id"], world["attached"], "albums"))
    listed = {e.id for e in section.index if e.title == "Invoices list"}
    assert listed == {t["id"] for t in twins}
    assert all(t["id"] in section.render() for t in twins)


@pytest.mark.e2e
def test_the_index_is_bounded_and_says_how_many_there_are(test_client, world, monkeypatch):
    monkeypatch.setattr("app.ai.context.builders.entity_context_builder.INDEX_MAX", 3)
    _others(test_client, world, 5)
    section = asyncio.run(_section(world["org_id"], world["admin"]["user_id"], world["attached"], "albums"))
    assert (len(section.index), section.index_total) == (3, 5)
    assert 'shown="3" total="5"' in section.render()
    assert "INCOMPLETE LIST: 2 more" in section.render(), "a cut list must not read as the whole catalog"


ROWS = {"rows": [{"a": "stored-row"}], "columns": [{"field": "a", "headerName": "a"}]}


@pytest.mark.e2e
@pytest.mark.parametrize("text,shown", [("show the payments ledger", True), ("why?", False)])
def test_stored_rows_are_shown_only_for_a_match(test_client, world, text, shown):
    """Also when nothing matches at all: a follow-up like "why?" used to load
    the rows of the most recent queries."""
    token, org_id, music = world["admin"]["token"], world["org_id"], [world["music"]["id"]]
    _entity(test_client, token, org_id, "Payments ledger", music, data=ROWS)
    section = asyncio.run(_section(org_id, world["admin"]["user_id"], world["attached"], text))
    assert "Payments ledger" in section.render()
    assert ("stored-row" in section.render()) is shown
