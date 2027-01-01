"""E2E tests for search_instructions in CHAT mode.

Chat mode differs from training/knowledge:
  - scope is FORCED to the report's data sources (agent-supplied
    data_source_ids are ignored); no report context → refusal
  - published-only (the training draft build is never merged in)
  - compact output: text is a ~140-char snippet, not the full body
"""
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.fixtures.http import auth_headers as _auth

_SQLITE_DB = (Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite").resolve()


def _new_admin(create_user, login_user, whoami):
    email = f"searchchat_{uuid.uuid4().hex[:6]}@test.com"
    create_user(email=email, password="test123")
    token = login_user(email=email, password="test123")
    me = whoami(token)
    return token, me["id"], me["organizations"][0]["id"]


def _create(test_client, token, org_id, **fields):
    resp = test_client.post(
        "/api/instructions", json={"status": "published", **fields}, headers=_auth(token, org_id)
    )
    assert resp.status_code == 200, resp.json()
    return resp.json()


async def _run(tool_input, *, user_id, org_id, mode="chat", scope_ds_ids=None, with_report=True, folder_id=None):
    from app.dependencies import async_session_maker
    from app.ai.tools.implementations.search_instructions import SearchInstructionsTool

    tool = SearchInstructionsTool()
    async with async_session_maker() as db:
        # user must be a real ORM user for the service permission checks
        from sqlalchemy import select
        from app.models.user import User
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one()
        from app.models.organization import Organization
        org = (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one()
        ctx = {"db": db, "user": user, "organization": org, "mode": mode}
        if with_report:
            ctx["report"] = SimpleNamespace(
                id=str(uuid.uuid4()), agent_folder_id=folder_id,
                data_sources=[SimpleNamespace(id=d) for d in (scope_ds_ids or [])],
            )
        end = None
        async for evt in tool.run_stream(tool_input, ctx):
            if evt.type == "tool.end":
                end = evt
            if evt.type == "tool.error":
                return {"success": False, "error": evt.payload}
        assert end is not None
        return {**end.payload["output"], "observed": end.payload["observation"]["summary"]}


@pytest.mark.e2e
def test_search_instructions_allows_chat_mode():
    from app.ai.tools.implementations.search_instructions import SearchInstructionsTool

    md = SearchInstructionsTool().metadata
    assert "chat" in md.allowed_modes
    assert "training" in md.allowed_modes


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_chat_mode_returns_snippets_not_full_text(create_user, login_user, whoami, test_client):
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    long_body = "Refund handling rule. " + "Detail sentence about refunds. " * 30
    inst = _create(
        test_client, token, org_id,
        text=long_body, title="Refunds", load_mode="intelligent",
    )

    out = await _run({"query": ["refund"], "limit": 10}, user_id=uid, org_id=org_id)
    assert out["success"] is True, out
    hits = [i for i in out["instructions"] if i["id"] == inst["id"]]
    assert hits, out
    assert len(hits[0]["text"]) <= 140
    assert hits[0]["text"].endswith("…")
    assert "read_instruction" in (out["message"] or "")


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_chat_mode_without_report_is_refused(create_user, login_user, whoami, test_client):
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    out = await _run({"query": ["anything"]}, user_id=uid, org_id=org_id, with_report=False)
    assert out["success"] is False, out
    assert "report session" in (out["message"] or "")


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_chat_mode_forces_report_scope(
    create_user, login_user, whoami, test_client, create_data_source
):
    """Agent-supplied data_source_ids are ignored in chat mode — the report's
    scope wins, so a rule attached to an out-of-scope data source stays hidden."""
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    ds_a = create_data_source(
        name="ds_a", type="sqlite", config={"database": str(_SQLITE_DB)},
        credentials={}, user_token=token, org_id=org_id,
    )
    ds_b = create_data_source(
        name="ds_b", type="sqlite", config={"database": str(_SQLITE_DB)},
        credentials={}, user_token=token, org_id=org_id,
    )
    inst = _create(
        test_client, token, org_id,
        text="Rule about margins, scoped to ds_a.", title="Margins",
        load_mode="intelligent", data_source_ids=[ds_a["id"]],
    )

    # Report scoped to ds_b; the agent tries to sneak ds_a into the input.
    out = await _run(
        {"query": ["margins"], "data_source_ids": [ds_a["id"]]},
        user_id=uid, org_id=org_id, scope_ds_ids=[ds_b["id"]],
    )
    assert out["success"] is True, out
    assert not any(i["id"] == inst["id"] for i in out["instructions"]), (
        "chat mode must ignore agent-supplied data_source_ids"
    )

    # Same call from a report scoped to ds_a finds it.
    out_a = await _run(
        {"query": ["margins"]}, user_id=uid, org_id=org_id, scope_ds_ids=[ds_a["id"]],
    )
    assert any(i["id"] == inst["id"] for i in out_a["instructions"]), out_a


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["chat", "training"])
async def test_a_requested_agent_outside_the_session_is_named_as_not_searched(
    create_user, login_user, whoami, test_client, create_data_source, mode
):
    """"Found nothing" must not read as "that agent has no such instruction"."""
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    here, elsewhere = (create_data_source(
        name=name, type="sqlite", config={"database": str(_SQLITE_DB)}, credentials={},
        user_token=token, org_id=org_id)["id"] for name in ("Ferry", "Air Cargo"))
    _create(test_client, token, org_id, text="Cargo weight is in tonnes.", title="Cargo weight",
            load_mode="intelligent", data_source_ids=[elsewhere])
    unknown = str(uuid.uuid4())

    out = await _run({"query": ["cargo weight"], "data_source_ids": [here, elsewhere, unknown]},
                     user_id=uid, org_id=org_id, mode=mode, scope_ds_ids=[here])
    assert out["instructions"] == []
    assert out["agents_not_searched"] == [
        {"id": elsewhere, "name": "Air Cargo"},
        {"id": unknown, "name": None},  # never says what an agent they cannot open is called
    ]
    # Both what the planner reads now and what it replays later say so.
    for text in (out["message"], out["observed"]):
        assert "NOT searched" in text and "Air Cargo" in text

    # Nothing to say when everything asked for was searched.
    out = await _run({"query": ["cargo weight"], "data_source_ids": [here]},
                     user_id=uid, org_id=org_id, mode=mode, scope_ds_ids=[here])
    assert out["agents_not_searched"] == [] and "NOT searched" not in out["observed"]


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_training_mode_scopes_own_drafts_to_report_agents(
    create_user, login_user, whoami, test_client, create_data_source
):
    """The own-drafts widening must respect the session's agent scope.

    Author-scoping alone is not enough: the same user works across agents, and
    an unfiltered drafts query leaks e.g. a hospital agent's draft into a music
    store training session (where a keyword hit then presents it as an existing
    instruction)."""
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    ds_a = create_data_source(
        name="ds_a", type="sqlite", config={"database": str(_SQLITE_DB)},
        credentials={}, user_token=token, org_id=org_id,
    )
    ds_b = create_data_source(
        name="ds_b", type="sqlite", config={"database": str(_SQLITE_DB)},
        credentials={}, user_token=token, org_id=org_id,
    )
    draft = _create(
        test_client, token, org_id,
        text="Draft margin rule for agent A.", title="A-margins",
        load_mode="intelligent", status="draft", data_source_ids=[ds_a["id"]],
    )

    out_b = await _run(
        {"query": ["margin"]}, user_id=uid, org_id=org_id,
        mode="training", scope_ds_ids=[ds_b["id"]],
    )
    assert out_b["success"] is True, out_b
    assert not any(i["id"] == draft["id"] for i in out_b["instructions"]), (
        "another agent's draft must not surface in this session"
    )

    out_a = await _run(
        {"query": ["margin"]}, user_id=uid, org_id=org_id,
        mode="training", scope_ds_ids=[ds_a["id"]],
    )
    assert any(i["id"] == draft["id"] for i in out_a["instructions"]), out_a


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_training_mode_global_drafts_stay_visible(
    create_user, login_user, whoami, test_client, create_data_source
):
    """A draft with no agent association is global and must keep surfacing in
    a scoped session (mirrors the main query's include_global semantics)."""
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    ds = create_data_source(
        name="ds_scope", type="sqlite", config={"database": str(_SQLITE_DB)},
        credentials={}, user_token=token, org_id=org_id,
    )
    draft = _create(
        test_client, token, org_id,
        text="Global draft rule about margins.", title="Global-margins",
        load_mode="intelligent", status="draft",
    )

    out = await _run(
        {"query": ["margin"]}, user_id=uid, org_id=org_id,
        mode="training", scope_ds_ids=[ds["id"]],
    )
    assert out["success"] is True, out
    assert any(i["id"] == draft["id"] for i in out["instructions"]), out


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_training_mode_keeps_full_text(create_user, login_user, whoami, test_client):
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    long_body = "Margin rule. " + "More margin detail. " * 30
    inst = _create(
        test_client, token, org_id, text=long_body, title="Margins", load_mode="intelligent",
    )
    out = await _run({"query": ["margin"]}, user_id=uid, org_id=org_id, mode="training")
    assert out["success"] is True, out
    hits = [i for i in out["instructions"] if i["id"] == inst["id"]]
    assert hits, out
    assert hits[0]["text"] == long_body


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["chat", "knowledge", "training"])
async def test_chat_search_exact_folder(create_user, login_user, whoami, test_client, mode):
    token, uid, org_id = _new_admin(create_user, login_user, whoami)
    headers = _auth(token, org_id)
    def create(path, **body):
        response = test_client.post("/api/" + path, json=body, headers=headers)
        assert response.is_success, response.text
        return response.json()["id"]
    parent = create("folders", name="Marketing")
    child = create("folders", name="Acquisition", parent_id=parent)
    ids = [create(f"folders/{fid}/knowledge/instructions", title="Campaign glossary",
                  text="Campaign glossary for " + name) for fid, name in [(parent, "parent"), (child, "child")]]
    for folder, expected in [(parent, [ids[0]]), (child, [ids[1]])]:
        result = await _run({"query": ["Campaign glossary"]}, user_id=uid, org_id=org_id, folder_id=folder, mode=mode)
        assert result["success"], result
        assert {item["id"] for item in result["instructions"]} == set(expected)
    if mode == "chat":
        outside = await _run({"query": ["Campaign glossary"]}, user_id=uid, org_id=org_id, mode=mode)
        assert outside["success"] and not outside["instructions"]
