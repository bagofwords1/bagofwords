"""What a conversation shared without "Include code and data" still carries.

The code gate (app/core/code_visibility.py) removes source; this removes the
rows and logs the data steps returned, keeping what a step's row needs to say
what it did.
"""
import re
from typing import Any

# Tools whose result is query code's output.
DATA_RESULT_TOOLS = frozenset({
    "create_data", "create_widget", "describe_entity", "inspect_data", "read_query", "run_query",
    "write_csv", "run_in_sandbox", "create_and_execute_code", "execute_code", "execute_sql",
})

# An allowlist, so a field a tool starts returning is withheld until listed.
_KEPT_RESULT_KEYS = (
    "success", "title", "widget_title", "description", "query_id", "entity_id", "entity_type",
    "file_id", "file_name", "row_count", "codegen_ms", "execution_ms", "execution_duration_ms",
    "verification_group_id",
    # What the answer's citations and saved files are found by.
    "created_visualization_ids", "artifacts",
)

# ``{{show:<id>}}``: a chart or table the answer places in its text. The id may
# be a prefix. Same marker as app/ai/citations.py.
_SHOWN = re.compile(r"\{\{\s*show\s*:\s*([0-9A-Za-z-]{1,64})")


def without_result_data(result: Any, tool_name: str | None) -> Any:
    if tool_name not in DATA_RESULT_TOOLS:
        return result
    if not isinstance(result, dict):
        return {}
    return {k: result[k] for k in _KEPT_RESULT_KEYS if k in result}


def _compact(value: Any) -> str:
    return re.sub(r"[^0-9a-z]", "", str(value or "").lower())


def drawn_result_ids(blocks, plan_decisions: dict, tool_executions: dict) -> set[str]:
    """Tool executions whose result an answer among ``blocks`` draws in its text."""
    shown: set[str] = set()
    for block in blocks:
        decision = plan_decisions.get(block.plan_decision_id)
        for text in (block.content, getattr(decision, "final_answer", None), getattr(decision, "assistant", None)):
            shown.update(filter(None, map(_compact, _SHOWN.findall(text or ""))))
    if not shown:
        return set()

    drawn = set()
    for te in tool_executions.values():
        result = te.result_json if isinstance(te.result_json, dict) else {}
        nested = [r for r in (result.get("results") or []) if isinstance(r, dict)] \
            if isinstance(result.get("results"), list) else []
        ids = [
            *((te.artifact_refs_json or {}).get("visualizations") or []),
            *(result.get("created_visualization_ids") or []),
            *(r.get(k) for r in (result, *nested) for k in ("visualization_id", "query_id", "step_id")),
            te.created_step_id,
        ]
        if any(_compact(i).startswith(marker) for i in ids if i for marker in shown):
            drawn.add(str(te.id))
    return drawn
