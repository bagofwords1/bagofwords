"""A person overrules the overfit check: "Accept anyway" / "Dismiss".

The check rejects an instruction before anything is stored. Contract:

- the rejection carries a proposal, and a person with authority over its scope
  can turn it into a live instruction with that text and that scope, once;
- everyone else is refused, and nothing is created;
- only an overfit rejection can be answered, and only from its own report.
"""
import asyncio
import uuid

import pytest
from tests.fixtures.http import auth_headers as _hdr

pytestmark = pytest.mark.e2e


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    ds = sqlite_data_source(name=f"ov_{uuid.uuid4().hex[:6]}", user_token=admin["token"], org_id=org_id)
    other = sqlite_data_source(name=f"ov_{uuid.uuid4().hex[:6]}", user_token=admin["token"], org_id=org_id)
    manager = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    r = grant_resource(
        resource_type="data_source", resource_id=ds["id"], principal_type="user",
        principal_id=manager["user_id"], permissions=["manage_instructions"],
        user_token=admin["token"], org_id=org_id,
    )
    assert r.status_code == 200, r.text
    return {
        "org_id": org_id, "admin": admin, "manager": manager, "ds": ds, "other": other,
        "member": invite_user_to_org(org_id=org_id, admin_token=admin["token"]),
    }


@pytest.fixture
def rejected(world, monkeypatch):
    """Run the real tool with a critic that says "overfit" and store its output
    the way the agent does. The critic is the LLM boundary; the conversation
    rows have no API that creates them without an agent run."""
    import app.ai.instruction_quality as iq

    class _Critic:
        def inference(self, prompt, **kwargs):
            return '{"verdict": "overfit", "reason": "names one record"}'

    monkeypatch.setattr(iq, "resolve_gate_llm", lambda ctx: _Critic())

    async def _go(author, tool_input, owner):
        from app.ai.tools.implementations.create_instruction import CreateInstructionTool
        from app.dependencies import async_session_maker
        from app.models.agent_execution import AgentExecution
        from app.models.completion import Completion
        from app.models.organization import Organization
        from app.models.report import Report
        from app.models.tool_execution import ToolExecution
        from app.models.user import User

        async with async_session_maker() as db:
            org = await db.get(Organization, world["org_id"])
            user = await db.get(User, author["user_id"])
            report = Report(title="Training", slug=f"ov-{uuid.uuid4().hex[:8]}", status="draft",
                            mode="training", user_id=owner["user_id"], organization_id=org.id)
            db.add(report)
            await db.flush()
            completion = Completion(prompt={"content": "x"}, completion={"content": ""}, status="success",
                                    role="system", report_id=report.id, user_id=user.id, turn_index=0)
            db.add(completion)
            await db.flush()
            run = AgentExecution(completion_id=completion.id, organization_id=org.id, user_id=user.id,
                                 report_id=report.id, status="success")
            db.add(run)
            await db.flush()
            output = None
            async for evt in CreateInstructionTool().run_stream(
                tool_input, {"db": db, "user": user, "organization": org, "mode": "chat"},
            ):
                if evt.type == "tool.end":
                    output = evt.payload["output"]
            te = ToolExecution(agent_execution_id=run.id, tool_name="create_instruction", status="success",
                               success=True, arguments_json=tool_input, result_json=output)
            db.add(te)
            await db.commit()
            return {"report_id": str(report.id), "id": str(te.id), "output": output}

    def _reject(*, author=None, owner=None, **overrides):
        author = author or world["admin"]
        tool_input = {
            "text": f"Exclude order {uuid.uuid4().hex[:8]} from every revenue total.",
            "category": "code_gen", "confidence": 0.9, "load_mode": "always",
            "destination": "agents", "data_source_ids": [world["ds"]["id"]], **overrides,
        }
        step = asyncio.run(_go(author, tool_input, owner or author))
        return {**step, "text": tool_input["text"]}

    return _reject


@pytest.fixture
def answer(test_client, world):
    def _answer(step, action, user, report_id=None):
        return test_client.post(
            f"/api/reports/{report_id or step['report_id']}/tool_executions/{step['id']}/rejected_instruction",
            json={"action": action}, headers=_hdr(user["token"], world["org_id"]),
        )
    return _answer


def _with_text(test_client, world, text):
    r = test_client.get("/api/instructions", params={"limit": 200, "include_drafts": True},
                        headers=_hdr(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return [i for i in r.json()["items"] if i["text"] == text]


def _live_ids(test_client, world):
    h = _hdr(world["admin"]["token"], world["org_id"])
    main = test_client.get("/api/builds/main", headers=h)
    if main.status_code == 404:
        return set()
    contents = test_client.get(f"/api/builds/{main.json()['id']}/contents", headers=h)
    return {i["instruction_id"] for i in contents.json()["items"]}


@pytest.mark.parametrize("who", ["admin", "manager"])
def test_accept_makes_the_proposal_live_in_its_scope(test_client, world, rejected, answer, who):
    step = rejected(author=world[who])
    assert step["output"]["success"] is False
    assert _with_text(test_client, world, step["text"]) == []

    r = answer(step, "accept", world[who])
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "accepted" and r.json()["pending_review"] is False

    instruction_id = r.json()["instruction_id"]
    assert instruction_id in _live_ids(test_client, world)
    row = test_client.get(f"/api/instructions/{instruction_id}",
                          headers=_hdr(world["admin"]["token"], world["org_id"])).json()
    assert row["text"] == step["text"]
    assert row["load_mode"] == "always" and row["category"] == "code_gen"
    assert [d["id"] for d in row["data_sources"]] == [world["ds"]["id"]]


def test_accepting_again_returns_the_same_instruction(test_client, world, rejected, answer):
    step = rejected()
    first = answer(step, "accept", world["admin"])
    second = answer(step, "accept", world["admin"])
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["instruction_id"] == second.json()["instruction_id"]
    assert len(_with_text(test_client, world, step["text"])) == 1
    assert answer(step, "dismiss", world["admin"]).status_code == 409


def test_a_second_accept_while_the_first_is_running_creates_nothing(test_client, world, rejected, answer, monkeypatch):
    """The first request holds the row; whatever arrives before it finishes is refused."""
    from app.services.instruction_service import InstructionService

    step = rejected()
    create = InstructionService.create_instruction
    during = []

    async def _slow(self, db, *args, **kwargs):
        from fastapi import HTTPException
        from app.dependencies import async_session_maker
        from app.models.organization import Organization
        from app.models.tool_execution import ToolExecution
        from app.models.user import User
        from app.services.instruction_override_service import resolve_rejected_instruction

        async with async_session_maker() as other:
            try:
                await resolve_rejected_instruction(
                    other, await other.get(ToolExecution, step["id"]), action="accept",
                    organization=await other.get(Organization, world["org_id"]),
                    current_user=await other.get(User, world["admin"]["user_id"]),
                )
            except HTTPException as e:
                during.append(e.status_code)
        return await create(self, db, *args, **kwargs)

    monkeypatch.setattr(InstructionService, "create_instruction", _slow)
    assert answer(step, "accept", world["admin"]).status_code == 200
    assert during == [409]
    assert len(_with_text(test_client, world, step["text"])) == 1


def test_a_failed_accept_can_be_tried_again(test_client, world, rejected, answer, monkeypatch):
    from fastapi import HTTPException
    from app.services.instruction_service import InstructionService

    step = rejected()

    async def _busy(self, *args, **kwargs):
        raise HTTPException(status_code=503, detail="busy")

    with monkeypatch.context() as m:
        m.setattr(InstructionService, "create_instruction", _busy)
        assert answer(step, "accept", world["admin"]).status_code == 503
    assert answer(step, "accept", world["admin"]).status_code == 200
    assert len(_with_text(test_client, world, step["text"])) == 1


def test_dismiss_creates_nothing_and_is_final(test_client, world, rejected, answer):
    step = rejected()
    for _ in range(2):
        r = answer(step, "dismiss", world["admin"])
        assert r.status_code == 200 and r.json()["state"] == "dismissed"
    assert answer(step, "accept", world["admin"]).status_code == 409
    assert _with_text(test_client, world, step["text"]) == []


@pytest.mark.parametrize("scope", ["global", "other_agent"])
def test_a_manager_cannot_accept_outside_their_agents(test_client, world, rejected, answer, scope):
    """The manager owns the conversation, but not the proposal's scope."""
    where = (
        {"destination": "global", "data_source_ids": None} if scope == "global"
        else {"data_source_ids": [world["ds"]["id"], world["other"]["id"]]}
    )
    step = rejected(owner=world["manager"], **where)
    assert answer(step, "accept", world["manager"]).status_code == 403
    assert answer(step, "dismiss", world["manager"]).status_code == 403
    assert _with_text(test_client, world, step["text"]) == []


def test_a_member_without_authority_is_refused(test_client, world, rejected, answer):
    own = rejected(owner=world["member"])
    assert answer(own, "accept", world["member"]).status_code == 403
    someone_elses = rejected()
    assert answer(someone_elses, "accept", world["member"]).status_code in (403, 404)
    for step in (own, someone_elses):
        assert _with_text(test_client, world, step["text"]) == []


def test_only_an_overfit_rejection_in_its_own_report_can_be_answered(world, rejected, answer):
    low_confidence = rejected(confidence=0.3)
    assert low_confidence["output"]["rejected_reason"] == "low_confidence"
    assert answer(low_confidence, "accept", world["admin"]).status_code == 409

    step, elsewhere = rejected(), rejected()
    assert answer(step, "accept", world["admin"], report_id=elsewhere["report_id"]).status_code == 404


def test_an_author_without_authority_gets_no_proposal(world, rejected):
    """The tool would have refused the write anyway, so there is nothing to offer."""
    step = rejected(author=world["manager"], data_source_ids=[world["other"]["id"]])
    assert step["output"]["rejected_reason"] == "overfit"
    assert step["output"]["proposal"] is None
