"""End-to-end: what a finished run leaves in the WhatsApp chat.

Contract:
  * an answer reaches the user whatever its length ("42" is an answer);
  * a run that replied adds no ✅ — the reply says it — and neither does one
    where the agent already reacted;
  * a run that succeeded but left nothing gets ✅, so it isn't silence;
  * a failed run gets its message and ❌.

Mocked boundaries only: Meta's credential probe, Meta's send API and the agent
run itself. The persisted completion/blocks and the reply path are real.
"""
import asyncio
import uuid

import pytest

from tests.e2e.test_whatsapp_agent_scope import (  # noqa: F401  (fixtures)
    _headers,
    _inbound_event,
    _post_inbound,
    _seed_verified_mapping,
    inbound_boundaries,
    mock_whatsapp_probe,
)
from tests.e2e.test_whatsapp_reply_multi_number import _texts, sent_messages  # noqa: F401  (fixture)

CHECK, CROSS = "\u2705", "\u274C"


@pytest.fixture
def conversation(
    mock_whatsapp_probe, inbound_boundaries, sent_messages,  # noqa: F811
    create_user, login_user, whoami, test_client,
):
    """A verified user's WhatsApp conversation; the inbound's own sends dropped."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    pnid, wa_id = "PNID_" + uuid.uuid4().hex[:8], "1555" + uuid.uuid4().hex[:7]
    r = test_client.post(
        "/api/settings/integrations/whatsapp",
        json={"access_token": "tok", "phone_number_id": pnid, "waba_id": "waba-1",
              "app_secret": "secret", "verify_token": "verify-" + pnid},
        headers=_headers(token, org_id),
    )
    assert r.status_code == 200, r.json()
    _seed_verified_mapping(org_id, r.json()["id"], wa_id, me["id"])
    r = _post_inbound(test_client, _inbound_event(pnid, wa_id, "how many orders?"))
    assert r.status_code == 200, r.json()
    sent_messages.clear()
    return inbound_boundaries[-1], wa_id


def _finish_run(conversation, *, status="success", content=None, tool=None):
    """Persist what a finished agent run leaves behind, then run the finish hook."""
    from app.dependencies import async_session_maker
    from app.models import completion_block as cb
    from app.models.agent_execution import AgentExecution
    from app.models.completion import Completion
    from app.models.completion_block import CompletionBlock
    from app.models.tool_execution import ToolExecution

    report_id, wa_id = conversation

    async def _run():
        async with async_session_maker() as db:
            error = {"error": {"summary": "The model is unavailable"}} if status == "error" else {}
            comp = Completion(
                prompt=None, completion={"content": content or "", **error}, status=status,
                role="system", report_id=report_id, turn_index=1,
                external_platform="whatsapp", external_user_id=wa_id,
                external_channel_id=wa_id, external_channel_type="im",
                external_thread_ts="wamid.root", external_message_ts="wamid.root",
            )
            db.add(comp)
            await db.flush()
            te_id = None
            if tool:
                execution = AgentExecution(completion_id=comp.id, report_id=report_id, status="success")
                db.add(execution)
                await db.flush()
                te = ToolExecution(agent_execution_id=execution.id, tool_name=tool, status="success",
                                   success=True, arguments_json={}, result_json={"success": True})
                db.add(te)
                await db.flush()
                te_id = te.id
            if status == "success":
                db.add(CompletionBlock(
                    completion_id=comp.id, source_type="decision", block_index=0,
                    title="Step", status="completed", content=content, tool_execution_id=te_id,
                ))
            await db.commit()
            comp_id = str(comp.id)

        if status == "error":
            await cb.send_completion_error_to_slack(comp_id)
        else:
            await cb.send_completion_blocks_to_slack(comp_id)
        # Let the per-block listener the insert spawned finish too.
        await asyncio.sleep(0.6)

    asyncio.run(_run())


def _reactions(sent):
    return [p["reaction"]["emoji"] for _, p in sent if p.get("type") == "reaction"]


@pytest.mark.e2e
@pytest.mark.parametrize("answer, sent", [
    ("42", "42"),
    ("Yes", "Yes"),
    # A Hebrew line opens with an invisible right-to-left mark.
    ("בוצע", "\u200fבוצע"),
    ("Total revenue last month was 42,000.", "Total revenue last month was 42,000."),
])
def test_an_answer_of_any_length_arrives_once_and_without_a_checkmark(conversation, sent_messages, answer, sent):  # noqa: F811
    _finish_run(conversation, content=answer)

    assert _texts(sent_messages) == [sent]
    assert _reactions(sent_messages) == []


@pytest.mark.e2e
def test_a_run_whose_reply_was_the_agents_reaction_adds_nothing(conversation, sent_messages):  # noqa: F811
    _finish_run(conversation, tool="react_to_message")
    assert sent_messages == []


@pytest.mark.e2e
def test_a_run_that_left_the_user_nothing_is_acknowledged(conversation, sent_messages):  # noqa: F811
    _finish_run(conversation, tool="search_files")
    assert _texts(sent_messages) == []
    assert _reactions(sent_messages) == [CHECK]


@pytest.mark.e2e
def test_a_failed_run_is_explained_and_marked(conversation, sent_messages):  # noqa: F811
    _finish_run(conversation, status="error")
    assert len(_texts(sent_messages)) == 1
    assert _reactions(sent_messages) == [CROSS]
