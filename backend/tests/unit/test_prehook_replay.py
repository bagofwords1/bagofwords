"""A decision model's choice is harness bookkeeping, not a planner tool call:
the next turn's replayed history must not present it to the model as a call to
a tool named "decision", which the model cannot call."""
from types import SimpleNamespace

from app.ai.context.durable_transcript import build_durable_transcript
from app.ai.context.parts import ToolCallPart


def _execution(eid, tool_name, *, kind=None, trigger=None):
    return SimpleNamespace(
        id=eid, tool_name=tool_name, tool_action=None, kind=kind, trigger=trigger,
        plan_decision_id=None, agent_execution_id="ae-1", action_index=None,
        provider_call_id=None, provider_signature=None, provider_name=None,
        arguments_json={}, status="success", success=True,
        result_summary="ok", result_json={"summary": "ok"}, error_message=None,
        completion_id="c-1", started_at=None, context_summary_json=None, artifact_refs_json=None,
    )


def _replayed_tool_names(executions):
    completion = SimpleNamespace(id="c-1", role="system")
    blocks = [SimpleNamespace(tool_execution_id=e.id, plan_decision_id=None,
                              agent_execution_id="ae-1", block_index=i)
              for i, e in enumerate(executions)]
    transcript, represented = build_durable_transcript(
        completions=[completion],
        blocks_by_completion={"c-1": blocks},
        tool_exec_by_id={e.id: e for e in executions},
    )
    names = [p.tool_name for turn in transcript.turns for p in turn.parts if isinstance(p, ToolCallPart)]
    return names, represented


def test_decisions_are_not_replayed_but_ordinary_calls_are():
    executions = [
        _execution("d-1", "decision", kind="decision", trigger="prehook"),
        _execution("t-1", "describe_entity", trigger="prehook"),   # the call a decision issued: a real tool call
        _execution("t-2", "create_data"),
    ]
    names, represented = _replayed_tool_names(executions)
    assert "decision" not in names
    assert names == ["describe_entity", "create_data"]
    # Accounted for, so no other part of the history renders it either.
    assert "d-1" in represented


def test_a_decision_with_no_display_block_is_not_replayed_either():
    decision = _execution("d-2", "decision", kind="decision", trigger="prehook")
    completion = SimpleNamespace(id="c-1", role="system")
    transcript, _ = build_durable_transcript(
        completions=[completion], blocks_by_completion={"c-1": []}, tool_exec_by_id={"d-2": decision},
    )
    assert transcript.turns == []


def test_a_replayed_call_keeps_why_it_was_made_and_does_not_send_it():
    call = _execution("t-1", "read_file")
    block = SimpleNamespace(tool_execution_id="t-1", plan_decision_id=None, agent_execution_id="ae-1", block_index=0,
                            content="Reading the contract", reasoning="I will quote it later")
    transcript, _ = build_durable_transcript(
        completions=[SimpleNamespace(id="c-1", role="system")],
        blocks_by_completion={"c-1": [block]}, tool_exec_by_id={"t-1": call})
    [part] = [p for turn in transcript.turns for p in turn.parts if isinstance(p, ToolCallPart)]
    assert part.why == "Reading the contract I will quote it later"
    assert "quote it later" not in str(transcript.to_model_messages())
