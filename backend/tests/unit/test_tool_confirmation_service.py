"""Regression tests for ToolConfirmationService.poll_decision.

The waiting 'ask' run polls the tool_confirmations row every few seconds on a
fresh short-lived session. poll_decision used to read ``row.status`` AFTER
``session.rollback()`` and after the ``async with`` block closed the session —
rollback expires every loaded instance (regardless of expire_on_commit), so the
very first poll raised DetachedInstanceError ("Instance <ToolConfirmation> is
not bound to a Session"), the tool errored out after its retry, and the
Allow/Deny buttons in the report did nothing no matter what the user clicked.
"""

from uuid import uuid4

import pytest

from app.dependencies import async_session_maker
from app.services.tool_confirmation_service import ToolConfirmationService

pytestmark = pytest.mark.db  # opens real sessions — see tests/unit/conftest.py



async def _create_pending(svc: ToolConfirmationService) -> str:
    cid = str(uuid4())
    async with async_session_maker() as db:
        await svc.create(
            db,
            confirmation_id=cid,
            tool_name="echo",
            arguments={"message": "hi"},
        )
    return cid


@pytest.mark.asyncio
async def test_poll_decision_pending_returns_none_without_raising():
    svc = ToolConfirmationService()
    cid = await _create_pending(svc)
    assert await svc.poll_decision(cid) is None


@pytest.mark.asyncio
async def test_poll_decision_reads_resolved_row_after_its_session_closed():
    """The other-worker path: the decision is only visible via the DB row."""
    svc = ToolConfirmationService()
    cid = await _create_pending(svc)

    # Resolve on a separate session, the way the approval POST's worker does.
    resolver = str(uuid4())
    async with async_session_maker() as db:
        await svc.resolve(
            db, confirmation_id=cid, approved=True, remember=True, user_id=resolver
        )

    assert await svc.poll_decision(cid) == {
        "approved": True, "remember": True, "scope": "always", "resolved_by_user_id": resolver,
    }


@pytest.mark.asyncio
async def test_poll_decision_denied_and_expired():
    svc = ToolConfirmationService()

    denied = await _create_pending(svc)
    async with async_session_maker() as db:
        await svc.resolve(
            db, confirmation_id=denied, approved=False, remember=False, user_id=None
        )
    assert await svc.poll_decision(denied) == {
        "approved": False, "remember": False, "scope": "once", "resolved_by_user_id": None,
    }

    expired = await _create_pending(svc)
    async with async_session_maker() as db:
        await svc.expire(db, expired)
    assert await svc.poll_decision(expired) is None

    assert await svc.poll_decision(str(uuid4())) is None


# ---------------------------------------------------------------------------
# Review state for read paths (reload / shared conversation)
# ---------------------------------------------------------------------------

async def _ask(svc, *, completion_id, tool_name, kind="builtin_tool", arguments=None, tool_execution_id=None) -> str:
    cid = str(uuid4())
    async with async_session_maker() as db:
        await svc.create(
            db, confirmation_id=cid, kind=kind, tool_name=tool_name,
            system_completion_id=completion_id, arguments=arguments or {},
            tool_execution_id=tool_execution_id,
        )
    return cid


@pytest.mark.asyncio
async def test_running_tool_review_state_follows_its_latest_confirmation():
    from app.services.tool_confirmation_service import (
        confirmation_payload, review_states_for_running_tools,
    )
    svc = ToolConfirmationService()
    comp = str(uuid4())
    # First proposal was declined, the revised one is pending.
    first = await _ask(svc, completion_id=comp, tool_name="create_demo_dataset", arguments={"dataset_name": "v1"})
    async with async_session_maker() as db:
        await svc.resolve(db, confirmation_id=first, approved=False, remember=False, user_id=None)
    pending = await _ask(svc, completion_id=comp, tool_name="create_demo_dataset", arguments={"dataset_name": "v2"})

    te_id = str(uuid4())
    async with async_session_maker() as db:
        states = await review_states_for_running_tools(db, [(te_id, comp, "create_demo_dataset")])
        assert states[te_id]["state"] == "pending"
        payload = confirmation_payload(states[te_id]["row"])
    assert payload["confirmation_id"] == pending and payload["dataset_name"] == "v2"

    async with async_session_maker() as db:
        await svc.resolve(db, confirmation_id=pending, approved=True, remember=False, user_id=None)
        states = await review_states_for_running_tools(db, [(te_id, comp, "create_demo_dataset")])
    assert states[te_id]["state"] == "approved"


@pytest.mark.asyncio
async def test_review_state_is_scoped_to_completion_and_tool():
    from app.services.tool_confirmation_service import review_states_for_running_tools
    svc = ToolConfirmationService()
    comp, other = str(uuid4()), str(uuid4())
    await _ask(svc, completion_id=other, tool_name="create_demo_dataset")
    await _ask(svc, completion_id=comp, tool_name="set_report_agents")
    async with async_session_maker() as db:
        states = await review_states_for_running_tools(db, [(str(uuid4()), comp, "create_demo_dataset")])
    assert states == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatched_name", ["execute_mcp", "mcp__billing_api__create_invoice"])
async def test_mcp_confirmation_found_by_tool_execution_despite_different_name(dispatched_name):
    """An MCP / Custom API / SSH confirmation stores the INNER tool name while
    the running execution carries the dispatched name — the pending card must
    still be found for it (it was lost on every reload)."""
    from app.services.tool_confirmation_service import (
        KIND_MCP_TOOL_POLICY, confirmation_payload, review_states_for_running_tools,
    )
    svc = ToolConfirmationService()
    comp, te_id = str(uuid4()), str(uuid4())
    cid = await _ask(
        svc, completion_id=comp, tool_name="create_invoice", kind=KIND_MCP_TOOL_POLICY,
        arguments={"amount": 12}, tool_execution_id=te_id,
    )
    async with async_session_maker() as db:
        states = await review_states_for_running_tools(db, [(te_id, comp, dispatched_name)])
        payload = confirmation_payload(states[te_id]["row"])
    assert states[te_id]["state"] == "pending"
    assert payload["confirmation_id"] == cid
    assert payload["arguments"] == {"amount": 12} and "amount" not in payload


@pytest.mark.asyncio
async def test_each_running_tool_gets_its_own_confirmation():
    """Two tools waiting in the same completion — even with the same name —
    each get their own card, never the other's."""
    from app.services.tool_confirmation_service import review_states_for_running_tools
    svc = ToolConfirmationService()
    comp, te_a, te_b = str(uuid4()), str(uuid4()), str(uuid4())
    cid_a = await _ask(svc, completion_id=comp, tool_name="send_message", tool_execution_id=te_a)
    cid_b = await _ask(svc, completion_id=comp, tool_name="send_message", tool_execution_id=te_b)
    async with async_session_maker() as db:
        states = await review_states_for_running_tools(
            db, [(te_a, comp, "send_message"), (te_b, comp, "send_message"), (str(uuid4()), comp, "send_message")]
        )
    assert {k: str(v["row"].id) for k, v in states.items()} == {te_a: cid_a, te_b: cid_b}


@pytest.mark.asyncio
async def test_confirmation_without_tool_execution_id_falls_back_to_name():
    """Rows written before tool_execution_id existed still restore by name."""
    from app.services.tool_confirmation_service import review_states_for_running_tools
    svc = ToolConfirmationService()
    comp, te_id = str(uuid4()), str(uuid4())
    cid = await _ask(svc, completion_id=comp, tool_name="create_demo_dataset")
    async with async_session_maker() as db:
        states = await review_states_for_running_tools(db, [(te_id, comp, "create_demo_dataset")])
    assert str(states[te_id]["row"].id) == cid


@pytest.mark.asyncio
@pytest.mark.parametrize("siblings", [2, 3])
async def test_name_fallback_never_guesses_between_running_calls_of_the_same_tool(siblings):
    """A row without an execution id cannot say which of several running calls
    of that tool asked — none of them may be handed the card by guesswork."""
    from app.services.tool_confirmation_service import review_states_for_running_tools
    svc = ToolConfirmationService()
    comp = str(uuid4())
    await _ask(svc, completion_id=comp, tool_name="create_demo_dataset")
    running = [(str(uuid4()), comp, "create_demo_dataset") for _ in range(siblings)]
    async with async_session_maker() as db:
        states = await review_states_for_running_tools(db, running)
    assert states == {}



@pytest.mark.asyncio
async def test_builtin_tool_keepalives_carry_the_card(monkeypatch):
    """Builtin tools pause through stream_user_confirmation. Its card event is
    sent once; every keepalive must carry the same card so a client that missed
    the first event can still render the Allow / Deny buttons."""
    import app.ai.tools.confirmation as conf

    monkeypatch.setattr(conf, "ASK_POLL_S", 0.05)
    monkeypatch.setattr(conf, "ASK_KEEPALIVE_S", 0.05)

    events, result = [], {}
    async with async_session_maker() as db:
        async for ev in conf.stream_user_confirmation(
            {"db": db}, kind=conf.KIND_BUILTIN_TOOL, tool_name="set_report_agents",
            payload={"agents": ["Sales"], "reason": "needs sales data"},
            result=result, timeout_s=0.3,
        ):
            events.append(ev)

    cards = [e.payload for e in events if e.type == "tool.confirmation"]
    keepalives = [e.payload for e in events
                  if e.type == "tool.progress" and e.payload.get("stage") == "awaiting_approval"]
    assert len(cards) == 1 and keepalives
    assert all(k.get("confirmation") == cards[0] for k in keepalives)
    assert cards[0]["agents"] == ["Sales"]
    assert result["timed_out"] is True and result["approved"] is False



# ---------------------------------------------------------------------------
# Several calls in one planner turn: each has its own block
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("calls,waiting", [(1, 0), (2, 0), (2, 1), (3, 1)])
async def test_waiting_call_is_restored_on_its_own_block(calls, waiting):
    """Calls of a turn run one at a time, so the one waiting for approval is
    usually followed by queued ones. A reload must show the card on the waiting
    call's block, and nothing on the others."""
    from app.schemas.ai.planner import Action, PlannerDecision
    from app.models.completion import Completion
    from app.project_manager import ProjectManager
    from app.serializers.completion_v2 import running_tools_by_block, serialize_block_v2
    from tests.unit.test_durable_agent_context import _seed_execution

    manager = ProjectManager()
    svc = ToolConfirmationService()
    async with async_session_maker() as db:
        execution = await _seed_execution(db)
        completion = await db.get(Completion, str(execution.completion_id))
        decision = await manager.save_plan_decision_from_model(
            db, agent_execution=execution, seq=3, loop_index=0, persist_tool_intents=True,
            planner_decision_model=PlannerDecision(
                analysis_complete=False, plan_type="action",
                actions=[
                    Action(type="tool_call", name="mcp__jira__create_issue", arguments={"n": i}, id=f"call-{i}")
                    for i in range(calls)
                ],
            ),
        )
        intents = list(decision.durable_tool_executions)
        blocks = [
            await manager.upsert_block_for_decision(
                db, completion, execution, decision, force_insert=i > 0, tool_index=i)
            for i in range(calls)
        ]
        waiting_te = str(intents[waiting].id)
        # The calls before the waiting one have finished and are on their blocks.
        for i in range(waiting):
            await manager.finish_tool_execution(
                db, tool_execution=intents[i], status="success", success=True, result_summary="ok")
            blocks[i].tool_execution_id = str(intents[i].id)
            blocks[i].status = "completed"
        await db.commit()
        cid = await _ask(
            svc, completion_id=str(completion.id), tool_name="create_issue",
            kind="mcp_tool_policy", tool_execution_id=waiting_te)

        # The transcript reads all blocks at once; the watch stream one by one.
        by_block = await running_tools_by_block(db, blocks)
        assert str(by_block[str(blocks[waiting].id)].id) == waiting_te
        shown = [(await serialize_block_v2(db, b)).tool_execution for b in blocks]

    assert shown[waiting].id == waiting_te
    assert shown[waiting].review_state == "pending"
    assert shown[waiting].confirmation["confirmation_id"] == cid
    assert all(te is None or not te.confirmation for i, te in enumerate(shown) if i != waiting)
