"""create_broadcast — bind the analysis's final table to a broadcast, write
samples, and show them on an inline review card (docs/design/broadcasts-plan.md §3a).

The agent does the reasoning (create_data); this tool prepares. Flow:

1. Validate and create (or revise) the broadcast; write the samples (top,
   median, bottom, edge) with the code checks.
2. Return at once with status ``awaiting_review``. The card stays open in the
   conversation for as long as its samples are the current ones: approving
   goes to the broadcast's own approve route (as in the panel), and a request
   for changes is a normal chat message, answered by calling this tool again
   with ``broadcast_id``.

The tool used to hold the run open until someone answered, for eight minutes;
a user who looked later found a closed card.

Gates: org ``enable_broadcasts``; ``create_broadcasts`` to create,
``send_broadcasts`` to approve.
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Dict, List, Optional, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.broadcast import (
    BroadcastSampleOut, CreateBroadcastInput, CreateBroadcastOutput,
)
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent

logger = logging.getLogger(__name__)

TOOL_NAME = "create_broadcast"
DEFAULT_CHANNELS = ["in_app", "email"]


def _end(output: CreateBroadcastOutput, summary: str) -> ToolEndEvent:
    if not output.message:
        output.message = summary
    return ToolEndEvent(type="tool.end", payload={"output": output.model_dump(),
                                                  "observation": {"summary": summary, "artifacts": []}})


async def _resolve_audience(db, organization_id, group_names: List[str], emails: List[str]):
    from sqlalchemy import func, select
    from app.models.group import Group
    from app.models.membership import Membership
    from app.models.user import User
    gids, missing = [], []
    for name in group_names or []:
        gid = await db.scalar(select(Group.id).where(Group.organization_id == str(organization_id),
                                                     func.lower(Group.name) == name.strip().lower()))
        (gids.append(str(gid)) if gid else missing.append(f"group '{name}'"))
    uids = []
    for e in emails or []:
        uid = await db.scalar(select(User.id).join(Membership, Membership.user_id == User.id).where(
            Membership.organization_id == str(organization_id), Membership.deleted_at.is_(None),
            func.lower(User.email) == e.strip().lower()))
        (uids.append(str(uid)) if uid else missing.append(e))
    return gids, uids, missing


def merge_message(current: Optional[Dict[str, Any]], spec: CreateBroadcastInput) -> Dict[str, Any]:
    """The message after a revision: parts not passed (None) stay as they are.

    Template and ai_prompt meet at ``{{ai}}``. Without that slot the model's
    text goes nowhere, so passing one of them alone replaces the other when
    the two can't work together."""
    from app.services import broadcast_engine as eng
    out = {k: (current or {}).get(k) for k in ("subject", "template", "ai_prompt")}
    given = {k: v for k in out if (v := getattr(spec, k)) is not None}
    out.update(given)
    if out["template"] and out["ai_prompt"] and eng.AI_SLOT not in eng.template_fields(out["template"]):
        if "ai_prompt" not in given:
            out["ai_prompt"] = None
        elif "template" not in given:
            out["template"] = ""
    return out


def message_problem(message: Dict[str, Any], columns: Optional[List[str]]) -> Optional[str]:
    """Why this message can't come out as written, for the model to fix, or None.

    ``render`` leaves an unknown ``{{field}}`` in the text, and drops the
    model's text when a template has no ``{{ai}}``. A person editing in the
    panel sees that in the sample; the agent doesn't look, and reports a broken
    draft as ready. ``columns``: the recipients table's, [] when there is no
    table, None when they aren't known (then only the slot is checked)."""
    from app.services import broadcast_engine as eng
    template, problems = message.get("template"), []
    if columns is not None:
        unknown = sorted(set(eng.unknown_fields(template, columns)) | set(eng.unknown_fields(message.get("subject"), columns)))
        if unknown:
            known = ", ".join(dict.fromkeys([*columns, "name", "first_name", "email"]))
            problems.append("No such merge field: " + ", ".join("{{%s}}" % f for f in unknown)
                            + f". Fields you can use: {known}. Rows from `details` have no merge field: to place "
                              "them in the text, put {{ai}} there and say in ai_prompt how to write them.")
    if message.get("ai_prompt") and not eng.uses_ai_text(template):
        problems.append("The template has no {{ai}}, so the text written from ai_prompt would not appear. Put {{ai}} "
                        "where it goes, or pass ai_prompt='' to send the template alone.")
    return " ".join(problems) or None


async def _recipient_columns(db, step_id: Optional[str]) -> Optional[List[str]]:
    """Columns of the recipients table; [] without one, None when it has no
    saved result to read them from."""
    if not step_id:
        return []
    from sqlalchemy import select
    from app.models.step import Step
    from app.services import broadcast_engine as eng
    cols, rows = eng.rows_of(await db.scalar(select(Step.data).where(Step.id == str(step_id))))
    return list(dict.fromkeys([*(c for c in cols if c), *(rows[0] if rows else {})])) or None


def revision_changes(b, spec: CreateBroadcastInput, *, recipients_step_id: Optional[str], details: List[Dict[str, Any]],
                     shared_ids: List[str], group_ids: List[str], user_ids: List[str]) -> Dict[str, Any]:
    """The update for a revision: only what the call passed. Sending an
    omitted field as its default would wipe it (a wording change once removed
    the recipients and reset the channels)."""
    data: Dict[str, Any] = {"title": spec.title, "message": merge_message(b.message, spec)}
    if recipients_step_id:
        data["recipients_step_id"] = recipients_step_id
    if spec.key_column:
        data["key_column"] = spec.key_column
    if spec.match_attribute is not None:
        data["match_attribute"] = spec.match_attribute or None
    if spec.run_as_recipient is not None:
        data["run_as_recipient"] = spec.run_as_recipient
    if spec.audience_groups is not None:
        data["audience_group_ids"] = group_ids
    if spec.audience_emails is not None:
        data["audience_user_ids"] = user_ids
    if spec.shared_step_ids is not None:
        data["shared_step_ids"] = shared_ids
    if spec.details is not None:
        data["details"] = details
    if spec.channels:
        data["channels"] = list(spec.channels)
    # A recipients table and an audience only combine when running as each
    # recipient. Otherwise passing one switches the broadcast to it.
    run_as = b.run_as_recipient if spec.run_as_recipient is None else spec.run_as_recipient
    if not run_as:
        if (group_ids or user_ids) and not recipients_step_id:
            data.update(recipients_step_id=None, key_column=None, match_attribute=None)
            data.setdefault("details", [])
        elif recipients_step_id and not (group_ids or user_ids):
            data.update(audience_group_ids=[], audience_user_ids=[])
    return data


def sample_view(d) -> Dict[str, Any]:
    return {"delivery_id": d.id, "recipient": d.display_name or d.recipient_key, "email": d.email,
            "subject": d.subject, "body": d.body, "short_body": d.short_body, "status": d.status,
            "checks": d.checks or [], "facts": d.facts or {}, "channel": d.channel, "edited": d.edited,
            "error": d.error,
            "attachments": [{"filename": a.get("filename"), "rows": a.get("rows")} for a in (d.attachments or [])]}


def nobody_summary(b, run, not_sent: List[Dict[str, Any]]) -> str:
    """Why a prepared broadcast reaches nobody, and that it was saved."""
    from app.services.broadcast_service import no_recipients_reason
    if not (b.recipients_step_id or b.audience_group_ids or b.audience_user_ids):
        why = ("It has no recipients. Call create_broadcast again with this broadcast_id plus recipients_step_id "
               "and key_column (or audience_groups/audience_emails).")
    else:
        why = no_recipients_reason(b, run) or ""
        people = "; ".join(f"{n['recipient']}: {n['reason']}" for n in not_sent[:5])
        if people:
            why = f"{why} {people}."
    return (f"Nobody can receive this broadcast: {why} Your changes to it were saved (broadcast_id={b.id}); "
            "nothing was sent.")


async def run_summary(db, run, b=None) -> Dict[str, Any]:
    from sqlalchemy import select
    from app.models.broadcast import BroadcastDelivery, DELIVERY_HELD
    from app.services.broadcast_service import broadcast_service as svc
    rows = (await db.execute(select(BroadcastDelivery).where(BroadcastDelivery.run_id == run.id)
                             .order_by(BroadcastDelivery.position))).scalars().all()
    review = await svc.review_facts(db, b, run, rows) if b is not None else {}
    return {
        "review": review,
        "run_id": run.id, "status": run.status, "total": run.total, "to_send": run.to_send,
        "skipped": run.skipped, "unreachable": run.unreachable, "failed": run.failed,
        "samples": [sample_view(d) for d in rows if d.is_sample],
        "not_sent": [{"recipient": d.display_name or d.recipient_key, "status": d.status, "reason": d.skip_reason}
                     for d in rows if d.status in DELIVERY_HELD][:50],
    }


class CreateBroadcastTool(Tool):

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=TOOL_NAME,
            description=(
                "ACTION: send one message to many people, each with their own numbers (e.g. 'send every sales rep "
                "their quota attainment vs the team'). First do the analysis with create_data so the FINAL step has "
                "ONE ROW PER PERSON: a unique key (email, or an id matching a member attribute), that person's facts "
                "and any benchmark columns (team average, rank) computed in SQL (window functions). Then call this "
                "tool with key_column and WITHOUT recipients_step_id: the newest table in the conversation that has "
                "key_column is used. Pass recipients_step_id only to pick an older table, copied from a create_data "
                "result (a query or visualization id of that table also works). Many rows per "
                "person (their deals) go in `details` as a separate step. For the same message to everyone, pass "
                "audience_groups/audience_emails instead. Give `ai_prompt` (how to write each message) and/or a "
                "`template` with {{column}} merge fields. Samples are written and checked (every number must come "
                "from that person's row) and shown to the user on a card to approve or request changes; the call "
                "returns without waiting for them. When they request changes, revise and call again with the same "
                "broadcast_id, passing only what changes: fields you leave out stay as they are. After rebuilding the recipients table, pass its "
                "recipients_step_id. Never claim it was sent: sending starts when a person approves. "
                "Don't ask before calling whether to review first (the card always shows "
                "samples for approval; nothing is sent without it) or which channel to use (default in-app and "
                "email; the user can change channels on the card's panel): once the data is ready, call this tool. "
                "To send it on a schedule ('every Thursday at 18:00'), pass `schedule`; for a broadcast that "
                "already exists, use schedule_broadcast. Never use create_scheduled_task for a broadcast."
            ),
            category="action",
            version="1.0.0",
            input_schema=CreateBroadcastInput.model_json_schema(),
            output_schema=CreateBroadcastOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=900,
            idempotent=False,
            required_permissions=["create_broadcasts"],
            allowed_modes=["chat", "training"],
            tags=["broadcast", "notify", "personalized"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return CreateBroadcastInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return CreateBroadcastOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            spec = CreateBroadcastInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        yield ToolStartEvent(type="tool.start", payload={"title": spec.title})

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        report = runtime_ctx.get("report")
        if not all([db, organization, user, report]):
            yield ToolErrorEvent(type="tool.error", payload={"error": "Missing runtime context.", "code": "MISSING_CONTEXT"})
            return

        from app.errors import AppError
        from app.services.broadcast_service import broadcast_service as svc

        b = None
        if spec.broadcast_id:
            try:
                b = await svc.get(db, spec.broadcast_id, organization.id)
            except AppError as e:
                yield _end(CreateBroadcastOutput(success=False, status="invalid"), f"Could not prepare the broadcast: {e.message}")
                return

        gids, uids, missing = await _resolve_audience(
            db, organization.id, spec.audience_groups or [], spec.audience_emails or [])
        if missing:
            yield _end(CreateBroadcastOutput(success=False, status="invalid"),
                       "Not found in this organization: " + ", ".join(missing) + ". Check the names and call again.")
            return

        # Step references: accept the step, query or visualization id of a
        # table in this conversation (or a unique prefix), default the
        # recipients to the newest table with key_column, and on a miss list
        # the tables instead of a bare "not found" (_broadcast_steps.py).
        from app.ai.tools.implementations._broadcast_steps import StepRefError, load_report_tables, resolve_all
        step_notes: List[str] = []
        try:
            tables = await load_report_tables(db, str(report.id))
            recipients_step_id, detail_ids, shared_ids, step_notes = resolve_all(
                tables,
                recipients_step_id=spec.recipients_step_id,
                key_column=spec.key_column,
                # A revision keeps its recipients unless it has none to keep.
                personal=not (spec.audience_groups or spec.audience_emails or (b is not None and (
                    b.recipients_step_id or b.audience_group_ids or b.audience_user_ids))),
                detail_step_ids=[d.step_id for d in spec.details or []],
                shared_step_ids=list(spec.shared_step_ids or []),
            )
        except StepRefError as e:
            yield _end(CreateBroadcastOutput(success=False, status="invalid"), f"Could not prepare the broadcast: {e}")
            return
        details = [{**d.model_dump(), "step_id": sid} for d, sid in zip(spec.details or [], detail_ids)]
        if step_notes:
            logger.info("create_broadcast step refs: %s", "; ".join(step_notes))

        if b is not None:
            data = revision_changes(b, spec, recipients_step_id=recipients_step_id, details=details,
                                    shared_ids=shared_ids, group_ids=gids, user_ids=uids)
            if not (data["message"]["template"] or data["message"]["ai_prompt"]):
                yield _end(CreateBroadcastOutput(success=False, status="invalid", broadcast_id=b.id),
                           "Give the message a template or an ai_prompt. The broadcast was not changed.")
                return
        else:
            data = {
                "report_id": str(report.id), "title": spec.title, "recipients_step_id": recipients_step_id,
                "key_column": spec.key_column, "match_attribute": spec.match_attribute,
                "audience_group_ids": gids, "audience_user_ids": uids, "shared_step_ids": shared_ids,
                "details": details,
                "message": {"subject": spec.subject, "template": spec.template, "ai_prompt": spec.ai_prompt},
                "channels": list(spec.channels or DEFAULT_CHANNELS),
            }
            if spec.run_as_recipient is not None:
                data["run_as_recipient"] = spec.run_as_recipient
        # A call that touches neither the wording nor the table (a new title or
        # schedule) is not held up by a message that was already there.
        if b is None or recipients_step_id or any(
                v is not None for v in (spec.subject, spec.template, spec.ai_prompt, spec.audience_groups, spec.audience_emails)):
            step_id = data.get("recipients_step_id", b.recipients_step_id if b is not None else None)
            # Neither a table nor an audience: that is the problem to report,
            # and nobody_summary does, after saving.
            anyone = step_id or any(data.get(k, getattr(b, k, None)) for k in ("audience_group_ids", "audience_user_ids"))
            columns = await _recipient_columns(db, step_id) if anyone else None
            if problem := message_problem(data["message"], columns):
                yield _end(CreateBroadcastOutput(success=False, status="invalid", broadcast_id=b.id if b is not None else None),
                           f"The broadcast was not {'changed' if b is not None else 'created'}. {problem} "
                           "Fix it and call create_broadcast again.")
                return
        if spec.schedule is not None:
            from app.ai.tools.implementations.schedule_broadcast import cron_problem
            if problem := cron_problem(spec.schedule.cron):
                yield _end(CreateBroadcastOutput(success=False, status="invalid"), problem)
                return
        sched_note = ""
        try:
            if b is not None:
                b = await svc.update(db, organization, b, user, data)
            else:
                # Messages are written by the conversation's own chat model
                # unless the user picks another one in the Broadcast panel.
                chat_model = runtime_ctx.get("model")
                if getattr(chat_model, "id", None):
                    data["llm_model_id"] = str(chat_model.id)
                b = await svc.create(db, organization, user, data)
            if spec.schedule is not None:
                # Saved on the broadcast (as the panel's Schedule does), not
                # as a separate scheduled task.
                from app.ai.tools.implementations.schedule_broadcast import apply_schedule, describe
                res = await apply_schedule(db, b, user, spec.schedule.cron, spec.schedule.mode)
                b = res["broadcast"]
                sched_note = " " + describe(b.title, res["schedule"], res["auto_send"])
            run = await svc.start_run(db, b, user, trigger="tool")
        except AppError as e:
            code = getattr(e, "error_code", "")
            status = "disabled" if "disabled" in str(code) else ("permission_denied" if getattr(e, "status_code", 0) == 403 else "invalid")
            yield _end(CreateBroadcastOutput(success=False, status=status), f"Could not prepare the broadcast: {e.message if hasattr(e, 'message') else e}")
            return
        except Exception as e:  # noqa: BLE001
            logger.exception("create_broadcast failed")
            yield _end(CreateBroadcastOutput(success=False, status="failed"), f"Could not prepare the broadcast: {e}")
            return

        def _end_s(output: CreateBroadcastOutput, summary: str) -> ToolEndEvent:
            return _end(output, summary + sched_note)

        summary = await run_summary(db, run, b)
        can_approve = await svc.can_approve(db, b, user)
        if summary["to_send"] == 0:
            yield _end_s(CreateBroadcastOutput(success=False, status="draft", broadcast_id=b.id, run_id=run.id,
                                             skipped=run.skipped, unreachable=run.unreachable),
                       nobody_summary(b, run, summary["not_sent"]))
            return

        samples = summary["samples"]
        if samples and summary["review"].get("samples_failed", 0) >= len(samples):
            reason = summary["review"].get("failure") or "The model did not return a message"
            yield _end_s(CreateBroadcastOutput(success=False, status="failed", broadcast_id=b.id, run_id=run.id),
                       f"No sample could be written ({reason}). Nothing was shown or sent. Tell the user, and "
                       f"suggest trying again or picking another model in the Broadcast panel; to retry, call "
                       f"create_broadcast again with broadcast_id={b.id}.")
            return

        await db.commit()
        out = CreateBroadcastOutput(success=True, status="awaiting_review", broadcast_id=b.id, run_id=run.id,
                                    message="Prepared; waits for approval.",
                                    to_send=run.to_send, skipped=run.skipped, unreachable=run.unreachable,
                                    failed=run.failed,
                                    samples=[BroadcastSampleOut(delivery_id=s["delivery_id"], recipient=s["recipient"],
                                                                subject=s["subject"], body=s["body"], status=s["status"],
                                                                checks=s["checks"]) for s in samples])
        who = ("the user can approve it there" if can_approve else
               "this user can't approve sends, so someone with send rights has to")
        # A customer run once answered an unapproved broadcast by building a
        # page that imitated the approval card: say plainly where it stands.
        yield _end_s(out, f"The broadcast is prepared (broadcast_id={b.id}): {run.to_send} to send, {run.skipped} skipped, "
                        f"{run.unreachable} unreachable. Nothing was sent. Its samples are on a review card in the "
                        f"conversation and in the Broadcast panel; {who}, now or later. Your part is done: tell the "
                        "user briefly that it waits for approval, and don't call create_broadcast again unless they "
                        "ask for changes. You can't approve it for them: if they approve in writing, point them to "
                        "the card. Do not build a page, artifact or summary that imitates the card, and do not say "
                        "it was sent.")
