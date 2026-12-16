"""Bind training and prediction to a viewer-authorized saved query version."""

import json
import random

from fastapi import HTTPException
from sqlalchemy import select

from app.models.query import Query
from app.models.step import Step
from app.models.tool_execution import ToolExecution
from app.services.bow_source_access import assert_read, step_access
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


def split(records):
    groups = sorted({row["group"] for row in records})
    if len(groups) < 3:
        raise ValueError("At least three independent examples or groups are required")
    random.Random(17).shuffle(groups)
    size = max(1, len(groups) // 10)
    assignment = {
        key: "test" if i < size else "validation" if i < 2 * size else "train" for i, key in enumerate(groups)
    }
    return [dict(row, split=assignment[row["group"]]) for row in records]


def from_rows(rows, spec):
    records = []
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
                record = {"inputs": inputs, "label": str(label)}
            else:
                prompt = next(iter(inputs.values())) if len(inputs) == 1 else identity
                record = {
                    "messages": [{"role": "user", "content": str(prompt)}, {"role": "assistant", "content": str(label)}]
                }
        group = row.get(spec.group_column) if spec.group_column else identity
        if group is None:
            raise ValueError("Missing group column or group value")
        records.append(dict(record, group=str(group)))
    return split(records)


async def trajectories(db, rows, column, eligible):
    ids = {row.get(column) for row in rows}
    selected = {eid: (report, prompt, answer) for report, prompt, answer, eid in eligible if eid in ids}
    if not ids or ids != selected.keys():
        raise ValueError("Select only authorized, reviewed, successful non-eval runs")
    calls = await db.scalars(
        select(ToolExecution)
        .where(ToolExecution.agent_execution_id.in_(ids))
        .order_by(ToolExecution.created_at, ToolExecution.action_index, ToolExecution.id)
    )
    history = {eid: [{"role": "user", "content": prompt}] for eid, (_, prompt, _) in selected.items()}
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
                            "function": {"name": call.tool_name, "arguments": call.arguments_json},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": call.tool_name,
                    "content": json.dumps(
                        call.context_summary_json or call.result_summary or call.error_message, ensure_ascii=False
                    ),
                },
            ]
        )
    return split(
        [
            {
                "source_execution_id": eid,
                "group": report,
                "messages": history[eid] + [{"role": "assistant", "content": answer}],
            }
            for eid, (report, _, answer) in selected.items()
        ]
    )
