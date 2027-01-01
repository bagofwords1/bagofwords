"""What an eval case must satisfy to be saved.

The API and the chat tools save cases through ``TestCaseService``, which runs
these checks: a rule that can't be evaluated is refused when it is written, not
reported as the agent's failure when the case runs.

Only what a save adds is checked. A case saved before a check existed stays
editable, and running it is unaffected.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from sqlalchemy import or_, select

from app.errors import AppError, ErrorCode

# Field-rule categories TestEvaluationService.evaluate_final implements.
RULE_CATEGORIES = frozenset({
    "completion", "judge", "tool:create_data", "tool:clarify", "tool:create_artifact", "tool:edit_artifact",
    "tool:create_instruction", "tool:edit_instruction", "tool:search_instructions", "tool:submit_list",
    "tool:create_scheduled_task",
})


def _invalid(reason: str, message: str, **params: Any) -> AppError:
    return AppError.bad_request(ErrorCode.TEST_CASE_INVALID, message, reason=reason, **params)


def _rules(expectations: Any) -> List[Dict[str, Any]]:
    if hasattr(expectations, "model_dump"):
        expectations = expectations.model_dump()
    return [r for r in ((expectations or {}).get("rules") or []) if isinstance(r, dict)]


def require_prompt(prompt: Any) -> None:
    content = (prompt.get("content") or prompt.get("text")) if isinstance(prompt, dict) else None
    if not str(content or "").strip():
        raise AppError.bad_request(ErrorCode.TEST_CASE_PROMPT_REQUIRED, "Write a prompt for this eval.")


def require_valid_rules(expectations: Any, stored: Any = None) -> None:
    """Refuse a new or changed rule that can't be evaluated as written."""
    from app.schemas.test_expectations import ExpectationsSpec

    known = [] if stored is None else _rules(ExpectationsSpec.model_validate(stored))
    for rule in _rules(expectations):
        if rule not in known:
            _require_valid_rule(rule)


def _require_valid_rule(rule: Dict[str, Any]) -> None:
    kind = rule.get("type")
    if kind == "judge":
        if not str(rule.get("prompt") or "").strip():
            raise _invalid("judge_prompt", "Tell the judge what to check, or remove the rule.")
    elif kind == "tool.calls":
        _require_tool(rule.get("tool"))
        most = rule.get("max_calls")
        if most is not None and most < (rule.get("min_calls") or 0):
            raise _invalid("calls_range", "A tool rule's maximum number of calls is below its minimum.")
    elif kind == "ordering":
        steps = rule.get("sequence") or []
        if not steps:
            raise _invalid("ordering_empty", "An order rule needs at least one tool.")
        for step in steps:
            _require_tool(step.get("tool_or_bind"))
    elif kind == "field":
        _require_valid_field_rule(rule.get("target") or {}, rule.get("matcher") or {})


def _require_valid_field_rule(target: Dict[str, Any], matcher: Dict[str, Any]) -> None:
    category, field = target.get("category"), target.get("field")
    if category not in RULE_CATEGORIES:
        raise _invalid("target", f"'{category}' can't be checked by an eval rule.", value=category)
    if category == "judge" and field == "model_id":
        return
    op = matcher.get("type")
    if category == "judge":
        if not str(matcher.get("value") or "").strip():
            raise _invalid("judge_prompt", "Tell the judge what to check, or remove the rule.")
    elif op in ("text.contains", "text.not_contains"):
        if not str(matcher.get("value") or ""):
            raise _invalid("empty_value", f"Enter the text to look for in {field}.", value=field)
    elif op in ("list.contains_any", "list.contains_all"):
        if not [v for v in matcher.get("values") or [] if str(v).strip()]:
            raise _invalid("empty_value", f"Enter the values to look for in {field}.", value=field)
    elif op == "text.regex":
        pattern = str(matcher.get("pattern") or "")
        if not pattern:
            raise _invalid("empty_value", f"Enter the pattern to look for in {field}.", value=field)
        try:
            re.compile(pattern)
        except re.error as e:
            raise _invalid("regex", f"'{pattern}' is not a valid pattern: {e}", value=pattern)


def _require_tool(name: Any) -> None:
    from app.ai.registry import ToolRegistry

    if str(name or "") not in {meta.name for meta in ToolRegistry().list_tools()}:
        raise _invalid("tool", f"There is no tool named '{name}'.", value=str(name or ""))


async def require_known_agents(db, organization_id: str, agent_ids: Optional[List[str]]) -> None:
    ids = {str(a) for a in agent_ids or []}
    if not ids:
        return
    from app.models.data_source import DataSource

    found = set(await db.scalars(select(DataSource.id).where(
        DataSource.id.in_(ids), DataSource.organization_id == str(organization_id), DataSource.deleted_at.is_(None))))
    if found != ids:
        raise _invalid("agent", "An agent this eval targets no longer exists.")


async def require_known_model(db, organization_id: str, model_ref: Optional[str]) -> None:
    if not model_ref:
        return
    from app.models.llm_model import LLMModel

    found = await db.scalar(select(LLMModel.id).where(
        or_(LLMModel.id == str(model_ref), LLMModel.model_id == str(model_ref)),
        LLMModel.organization_id == str(organization_id), LLMModel.deleted_at.is_(None)).limit(1))
    if found is None:
        raise _invalid("model", "The model chosen for this eval is no longer available. Choose another one.")


async def require_viewable_files(db, organization, user, file_ids: List[str]) -> None:
    """A case runs with its files for whoever starts it, so its author must be
    able to open each one they attach."""
    if not file_ids:
        return
    from app.services.file_access_service import filter_viewable_files

    viewable = {str(f.id) for f in await filter_viewable_files(db, user, organization, file_ids) if not f.deleted_at}
    if set(file_ids) - viewable:
        raise _invalid("file", "An attached file is not available.")
