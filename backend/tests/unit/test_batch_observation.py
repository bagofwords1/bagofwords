"""Batch observation semantics for the main planner loop.

Two contracts (both from the live Terra trace review on PR #837):

1. A parallel batch must never yield LESS data than serial calls — every
   substantive member embeds its full observation in the aggregate;
   bookkeeping members (notes/memory) stay as one-line acks.
2. A bookkeeping-only step (solo or batched) must not evict the previous
   substantive observation — the create_data preview / read_query rows the
   model is about to answer from stay in last_observation, with the ack
   attached.
"""

from app.ai.agent_v2 import AgentV2


def _outcome(tool, obs):
    return {"tool_name": tool, "observation": obs}


# --- aggregation: substantive members keep their full observation -----------


def test_single_action_batch_stays_verbatim():
    obs = {"summary": "5 rows", "data_preview": {"rows": []}}
    agg = AgentV2._aggregate_batch_observation([_outcome("read_query", obs)], [])
    assert agg is obs


# --- non-eviction: bookkeeping-only steps carry the previous observation ----

PREV = {"summary": "5 rows", "query_id": "q1", "data_preview": {"rows": [[1]]}}


def test_bookkeeping_batch_carries_previous_observation():
    agg = AgentV2._aggregate_batch_observation(
        [
            _outcome("edit_note", {"summary": "ticked"}),
            _outcome("create_memory", {"summary": "remembered"}),
        ],
        [],
    )
    out = AgentV2._carry_substantive_observation(
        PREV, agg,
        [_outcome("edit_note", {"summary": "ticked"}), _outcome("create_memory", {"summary": "remembered"})],
    )
    assert out["query_id"] == "q1"
    assert "bookkeeping_ack" in out


def test_substantive_member_passes_new_observation_through():
    new = {"summary": "read result", "parallel_actions": []}
    out = AgentV2._carry_substantive_observation(
        PREV, new, [_outcome("edit_note", {"summary": "t"}), _outcome("read_query", {"summary": "r"})]
    )
    assert out is new


def test_failed_bookkeeping_passes_through_so_the_error_surfaces():
    failed = {"summary": "anchor not found", "error": {"message": "anchor_not_found"}}
    out = AgentV2._carry_substantive_observation(PREV, failed, [_outcome("edit_note", failed)])
    assert out is failed


def test_no_previous_observation_passes_through():
    ack = {"summary": "Note created", "note_id": "n1"}
    out = AgentV2._carry_substantive_observation(None, ack, [_outcome("create_note", ack)])
    assert out is ack
