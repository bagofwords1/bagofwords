"""Bind training to a viewer-authorized saved query version."""

import json
import random

from fastapi import HTTPException
from sqlalchemy import select

from app.ai.persisted_summary import SHOWN_TO_MODEL_FIELD, tool_context_for_replay
from app.models.query import Query
from app.models.step import Step
from app.models.tool_execution import ToolExecution
from app.services.bow_source_access import assert_read, step_access
from app.services.memory_privacy import MEMORY_TOOL_NAMES
from app.services.viewer_data_policy import resolve_step_data, step_run_data_source_ids


async def read_rows(db, org, user, report, step_id, agents):
    step = await db.scalar(
        select(Step)
        .join(Query, Query.id == Step.query_id)
        .where(
            Step.id == step_id,
            Step.status == "success",
            Step.deleted_at.is_(None),
            Query.deleted_at.is_(None),
            Query.report_id == report.id,
            Query.default_step_id == Step.id,
            Query.organization_id == org.id,
        )
    )
    if not step or report.organization_id != org.id:
        raise HTTPException(404, "Choose a current successful Step from this report")
    sources = await step_run_data_source_ids(db, report.id, step.code)
    if sources is None or not set(sources).issubset(agents):
        raise HTTPException(403, "Include every source used by this Step")
    access = await step_access(db, step)
    await assert_read(db, access, user)
    resolved = await resolve_step_data(db, step, report, user)
    if resolved.withheld:
        raise HTTPException(403, "Step data is unavailable for this identity")
    grid = resolved.data or {}
    rows = grid.get("rows", [])
    if not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Select a non-empty tabular Step")
    total = int((grid.get("info") or {}).get("total_rows") or grid.get("total_rows") or len(rows))
    if grid.get("truncated") or total > len(rows):
        from app.services.step_service import StepService

        frame = await StepService().full_step_frame(db, report, step_id, org, user)
        if len(frame) != total or not frame.columns.is_unique:
            raise ValueError("Source rows changed or columns are ambiguous. Refresh the Step first.")
        rows = json.loads(frame.to_json(orient="records", date_format="iso", double_precision=15))
    return rows, access


async def reserve_evals(db, org, rows):
    """Keep reports that supplied agent evals out of BOW-derived training."""
    from app.models.agent_execution import AgentExecution
    from app.models.completion import Completion
    from app.models.eval import TestCase, TestSuite

    evals = (
        await db.execute(
            select(TestCase.prompt_json, AgentExecution.report_id, Completion.report_id)
            .select_from(TestCase)
            .join(TestSuite, TestSuite.id == TestCase.suite_id)
            .outerjoin(AgentExecution, AgentExecution.id == TestCase.source_agent_execution_id)
            .outerjoin(Completion, Completion.id == TestCase.source_completion_id)
            .where(TestSuite.organization_id == org.id)
        )
    ).all()
    reports = {rid for _, a, b in evals for rid in (a, b) if rid}
    prompts = {
        " ".join(str(p["content"]).casefold().split()) for p, _, _ in evals if isinstance(p, dict) and p.get("content")
    }
    ids = [r["run_id"] for r in rows if isinstance(r.get("run_id"), str)]
    excluded = set()
    for i in range(0, len(ids), 500):
        results = await db.execute(
            select(AgentExecution.id, AgentExecution.report_id, AgentExecution.is_eval_run).where(
                AgentExecution.organization_id == org.id, AgentExecution.id.in_(ids[i : i + 500])
            )
        )
        excluded.update(rid for rid, report_id, is_eval in results if is_eval or report_id in reports)
    return [
        r
        for r in rows
        if r.get("eval") is not True
        and r.get("run_id") not in excluded
        and r.get("report_id") not in reports
        and " ".join(str(r.get("prompt", "")).casefold().split()) not in prompts
    ]


def split(records):
    from collections import Counter

    counts = Counter(row["group"] for row in records)
    groups = sorted(counts)
    if len(groups) < 3:
        raise ValueError("At least three independent examples or groups are required")
    random.Random(17).shuffle(groups)
    # Large conversations can dominate a split by row count. Fill each
    # holdout towards its row target while keeping whole reports together.
    assignment = {}
    target = max(1, round(len(records) * 0.1))
    for name, reserve in (("test", 2), ("validation", 1)):
        remaining = target
        while len(groups) > reserve and remaining > 0:
            idx = next((i for i, k in enumerate(groups) if counts[k] <= remaining), None)
            if idx is None:
                if remaining < target:
                    break
                idx = min(range(len(groups)), key=lambda i: counts[groups[i]])
            key = groups.pop(idx)
            assignment[key] = name
            remaining -= counts[key]
    assignment.update(dict.fromkeys(groups, "train"))
    return [dict(row, split=assignment[row["group"]]) for row in records]


def from_rows(rows, spec):
    records = []
    seen = {}
    for row in rows:
        if spec.messages_column:
            messages = row.get(spec.messages_column)
            if isinstance(messages, str):
                messages = json.loads(messages)
            if (
                not isinstance(messages, list)
                or not messages
                or not all(
                    isinstance(m, dict)
                    and m.get("role") in {"assistant", "system", "user", "tool"}
                    and isinstance(m.get("train", True), bool)
                    for m in messages
                )
                or not any(m["role"] == "assistant" and m.get("train", True) for m in messages)
            ):
                raise ValueError("Expected a chat trajectory with at least one supervised assistant action")
            record = {"messages": messages}
            identity = next((m.get("content") for m in messages if m["role"] == "user"), None)
            if not identity:
                raise ValueError("Each trajectory needs a user request")
        else:
            if any(c not in row for c in spec.input_columns) or row.get(spec.target_column) is None:
                raise ValueError("Missing input column or target value")
            inputs = {k: row[k] for k in spec.input_columns}
            if not any(v is not None for v in inputs.values()):
                raise ValueError("Each example needs at least one input value")
            label = row[spec.target_column]
            identity = json.dumps(inputs, sort_keys=True, ensure_ascii=False, allow_nan=False)
            if spec.model_type == "decision":
                if not isinstance(label, (str, int, bool, float)) or not str(label).strip() or len(str(label)) > 100:
                    raise ValueError("Decision targets must be short class labels")
                from app.ai.code_execution.sandbox_llm import normalize_value

                if normalize_value(inputs) != inputs:
                    raise ValueError(
                        "Use non-null scalar inputs that fit llm.decide. Fill missing fields in create_data."
                    )
                if isinstance(label, float) and label.is_integer():
                    label = int(label)
                if identity in seen:
                    if seen[identity] != str(label):
                        raise ValueError("Identical inputs have conflicting labels. Resolve them in create_data.")
                    continue
                seen[identity] = str(label)
                record = {"inputs": inputs, "label": str(label)}
                if row.get("run_id"):
                    record["source_execution_id"] = str(row["run_id"])
                if row.get("eval") is True:
                    raise ValueError("Exclude eval runs before creating a training dataset")
                for field, column in (
                    ("teacher", spec.teacher_column),
                    ("baseline", spec.baseline_column),
                    ("confidence", spec.confidence_column),
                ):
                    if not column:
                        continue
                    if column not in row:
                        raise ValueError(f"Missing {field} column")
                    if row[column] is not None:
                        record[field] = float(row[column]) if field == "confidence" else str(row[column])
                if not 0 <= record.get("confidence", 1) <= 1:
                    raise ValueError("Confidence must be between 0 and 1")
            else:
                prompt = next(iter(inputs.values())) if len(inputs) == 1 else identity
                record = {
                    "messages": [{"role": "user", "content": str(prompt)}, {"role": "assistant", "content": str(label)}]
                }
        group = row.get(spec.group_column) if spec.group_column else row.get("report_id", identity)
        if group is None:
            raise ValueError("Missing group column or group value")
        records.append(dict(record, group=str(group)))
    return split(records)


def _tool_content(summary):
    """The stored result, with a file read's text as the model was shown it."""
    if isinstance(summary, dict) and SHOWN_TO_MODEL_FIELD in summary:
        return tool_context_for_replay(summary)
    return summary


async def trajectories(db, rows, column, eligible):
    ids = {row.get(column) for row in rows}
    selected = {eid: (report, prompt, answer) for report, prompt, answer, eid in eligible if eid in ids}
    if not ids or ids != selected.keys():
        raise ValueError("Select only authorized, reviewed, successful non-eval runs")
    dataset = split(
        [
            {
                "source_execution_id": eid,
                "group": report,
                "messages": [{"role": "user", "content": prompt}, {"role": "assistant", "content": answer}],
            }
            for eid, (report, prompt, answer) in selected.items()
        ]
    )
    await attach_actions(db, dataset)
    return dataset


async def attach_actions(db, dataset):
    """Rehydrate successful and failed actions without copying private memory or runtime prompts."""
    history = {r["source_execution_id"]: [] for r in dataset if r.get("source_execution_id")}
    if not history:
        return
    calls = await db.scalars(
        select(ToolExecution)
        .where(
            ToolExecution.agent_execution_id.in_(history.keys()),
            ToolExecution.deleted_at.is_(None),
            ToolExecution.tool_name.not_in(MEMORY_TOOL_NAMES | {"route_model"}),
        )
        .order_by(ToolExecution.created_at, ToolExecution.action_index, ToolExecution.id)
    )
    for call in calls:
        call_id = call.provider_call_id or call.id
        history[call.agent_execution_id].extend(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "train": bool(call.success),
                    "tool_calls": [
                        {
                            "type": "function",
                            "id": call_id,
                            "function": {"name": call.tool_name, "arguments": call.arguments_json or {}},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": call.tool_name,
                    "content": json.dumps(
                        _tool_content(call.context_summary_json) or call.result_summary or call.error_message, ensure_ascii=False
                    ),
                },
            ]
        )
    for row in dataset:
        row["messages"][1:1] = history.get(row.get("source_execution_id"), [])
