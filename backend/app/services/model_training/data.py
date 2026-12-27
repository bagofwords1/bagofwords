"""Read a run's frozen dataset, and try a trained classifier on one input."""

import asyncio
import json

from sqlalchemy import select

from app.models.agent_execution import AgentExecution
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.services.model_training import decision


def _messages(row):
    if "messages" in row:
        return row["messages"]
    return [
        {"role": "user", "content": json.dumps(row["inputs"], ensure_ascii=False)},
        {"role": "assistant", "content": row["label"]},
    ]


async def page(db, run, *, q="", split="", offset=0, limit=20):
    """One page of rows, numbered by their place in the dataset, with links to where they came from."""
    needle = q.strip().casefold()
    rows = [
        (number, row, messages)
        for number, row in enumerate(run.dataset, 1)
        if not split or row["split"] == split
        for messages in [_messages(row)]
        if not needle or needle in json.dumps(messages, ensure_ascii=False).casefold()
    ]
    shown = rows[offset : offset + limit]
    executions = {row["source_execution_id"] for _, row, _ in shown if row.get("source_execution_id")}
    reports = {}
    if executions:
        found = await db.execute(
            select(AgentExecution.id, Report.id)
            .join(Report, Report.id == AgentExecution.report_id)
            .where(
                AgentExecution.id.in_(executions),
                Report.organization_id == run.organization_id,
                Report.user_id == run.created_by,
                Report.deleted_at.is_(None),
            )
        )
        reports = dict(found.all())
    query = None
    if run.recipe.get("step_id"):
        query = (
            await db.execute(
                select(Query.title, Query.report_id)
                .join(Step, Step.query_id == Query.id)
                .join(Report, Report.id == Query.report_id)
                .where(
                    Step.id == run.recipe["step_id"],
                    Query.organization_id == run.organization_id,
                    Query.deleted_at.is_(None),
                    Report.deleted_at.is_(None),
                )
            )
        ).first()
    return {
        "total": len(rows),
        "query": {"title": query.title, "report_id": query.report_id} if query else None,
        "items": [
            {
                "number": number,
                "split": row["split"],
                "messages": messages,
                "report_id": reports.get(row.get("source_execution_id")),
            }
            for number, row, messages in shown
        ],
    }


def _typed(name, text, rows):
    """Match the type the column had in training: the encoder sees 5 and "5" differently."""
    kinds = {type(row["inputs"][name]) for row in rows if row["inputs"].get(name) is not None}
    if kinds == {bool} and text.strip().lower() in ("true", "false"):
        return text.strip().lower() == "true"
    if kinds and kinds <= {int, float}:
        try:
            return int(text) if kinds == {int} else float(text)
        except ValueError:
            raise ValueError(f"{name} needs a number") from None
    return text


async def classify(run, inputs):
    if run.recipe.get("model_type") != "decision" or not run.decision_head:
        raise ValueError("Train this decision model first")
    columns = run.recipe["input_columns"]
    if set(inputs) != set(columns):
        raise ValueError("Fill in the trained input columns")
    record = {name: _typed(name, inputs[name], run.dataset) for name in columns}
    head = run.decision_head
    scores = await asyncio.to_thread(decision.probabilities, head, [record])
    ranked = sorted(zip(head["classes"], scores[0].tolist(), strict=True), key=lambda pair: -pair[1])
    return {"label": ranked[0][0], "scores": [{"label": k, "probability": v} for k, v in ranked]}
