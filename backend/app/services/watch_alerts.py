"""Telling a watch's owner what happened: always in their inbox, plus one
nudge on the chat platform they verified, or by email.

One inbox row per trip: a reminder, the prompt's start and its result update
that row instead of adding more.
"""
from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import SOURCE_SHARE, SOURCE_WATCH, Notification
from app.models.organization import Organization
from app.models.user import User
from app.models.watch import ACTION_PROMPT, STATUS_NO_DATA, Watch, WatchCheck
from app.services import watch_text
from app.services.watch_rules import EVENT_NORMAL, EVENT_PROBLEM, EVENT_REMINDER, EVENT_TRIPPED

logger = logging.getLogger(__name__)

# What the prompt is told of the earlier checks.
HISTORY_CHECKS = 200
HISTORY_VALUES = 10

SEVERITY = {EVENT_TRIPPED: "warning", EVENT_REMINDER: "warning", EVENT_NORMAL: "info", EVENT_PROBLEM: "error"}


def link_to(w: Watch, *, run: bool = False) -> str:
    """`run` starts the prompt on opening, for this trip only: an old link does nothing."""
    return f"/automations?tab=watches&watch={w.id}" + (f"&run={w.trip_check_id}" if run else "")


def _absolute(link: str) -> str:
    from app.settings.config import settings
    base = getattr(settings.bow_config, "base_url", None) or "http://localhost:3000"
    return f"{base.rstrip('/')}{link}"


async def _locale(db: AsyncSession, org: Organization) -> str:
    from app.dependencies import _locale_from_org
    await db.refresh(org, ["settings"])
    return _locale_from_org(org) or "en"


def describe_value(value: Optional[dict]) -> str:
    return watch_text.value("en", value)


async def facts_for_agent(db: AsyncSession, w: Watch, value: Optional[dict], org: Organization) -> str:
    """What tripped, for the prompt. The rows stay out when the organization
    does not let the model see data."""
    import json

    await db.refresh(org, ["settings"])
    cfg = org.settings.get_config("allow_llm_see_data") if org.settings is not None else None
    sees = getattr(cfg, "value", cfg)
    lines = [f"Watch: {w.title}", f"Rule: {watch_text.rule('en', w.rule)}"]
    if sees is False:
        lines.append("The values are hidden from you by the organization's settings.")
    else:
        lines.append(f"Now: {describe_value(value)}")
        rows = (value or {}).get("rows") or []
        if rows:
            lines.append(f"Matching rows ({len(rows)} of {(value or {}).get('matched_rows')}): "
                         + json.dumps(rows, ensure_ascii=False, default=str))
    lines += await _history(db, w, with_values=sees is not False)
    return "\n".join(lines)


async def _history(db: AsyncSession, w: Watch, *, with_values: bool) -> list:
    """The checks so far, in a few lines however many there were."""
    total, trips, first = (await db.execute(select(
        func.count(WatchCheck.id), func.sum(case((WatchCheck.tripped.is_(True), 1), else_=0)),
        func.min(WatchCheck.checked_at)).where(WatchCheck.watch_id == str(w.id)))).one()
    if not total or total < 2:
        return []
    lines = [f"Checked {total} times since {first:%Y-%m-%d %H:%M} UTC, tripped {int(trips or 0)} times including now."]
    if not with_values:
        return lines
    recent = (await db.execute(select(WatchCheck).where(WatchCheck.watch_id == str(w.id))
                               .order_by(WatchCheck.checked_at.desc()).limit(HISTORY_CHECKS))).scalars().all()
    series: dict = {}
    for c in recent:
        for item in (c.value or {}).get("items") or []:
            v = item.get("value")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                series.setdefault(str(item.get("column")), []).append((v, c.status))
    for column, points in list(series.items())[:3]:
        normal = [v for v, status in points if status == "normal"]
        if normal:
            lines.append(f"{column} while normal, last {len(points)} checks: {min(normal):g} to {max(normal):g}")
        lines.append(f"{column}, latest checks, oldest first: "
                     + ", ".join(f"{v:g}" for v, _ in reversed(points[:HISTORY_VALUES])))
    return lines


async def _last_check(db, w: Watch) -> Optional[WatchCheck]:
    return (await db.execute(select(WatchCheck).where(WatchCheck.watch_id == str(w.id))
                             .order_by(WatchCheck.checked_at.desc()).limit(1))).scalar_one_or_none()


def _subject(w: Watch, event: str, value: Optional[dict], **extra: Any) -> dict:
    """What the inbox renders in the reader's own language."""
    slim = {k: v for k, v in (value or {}).items() if k != "rows"}
    return {"kind": "watch", "watch_id": str(w.id), "event": event, "rule": w.rule, "value": slim,
            "trip_check_id": w.trip_check_id, "i18n": {"name": w.title}, **extra}


async def _withdraw_offers(db: AsyncSession, w: Watch) -> None:
    """Only the latest trip's prompt can be started: earlier rows stop offering it."""
    rows = (await db.execute(select(Notification).where(
        Notification.organization_id == str(w.organization_id), Notification.user_id == str(w.user_id),
        Notification.source == SOURCE_WATCH, Notification.group_key.like(f"watch:{w.id}:%"),
        Notification.group_key != f"watch:{w.id}:{w.trip_check_id}",
        Notification.deleted_at.is_(None)))).scalars().all()
    for row in rows:
        if (row.subject_json or {}).get("run") == "offer":
            row.subject_json = {**row.subject_json, "run": None}
    await db.commit()


async def send(db: AsyncSession, w: Watch, event: str, *, running: bool = False, run_limit: Optional[int] = None) -> None:
    """`run_limit`: the prompt stayed off because it ran that often today."""
    from app.services.inbox_service import inbox_service
    from app.services.watch_service import masked

    org = await db.get(Organization, str(w.organization_id))
    user = await db.get(User, str(w.user_id))
    locale = await _locale(db, org)
    # A trip told late is still told with its own values.
    check = (await db.get(WatchCheck, str(w.trip_check_id)) if event == EVENT_TRIPPED and w.trip_check_id
             else None) or await _last_check(db, w)
    value = await masked(check.value if check is not None else None, org.id)
    problem = event == EVENT_PROBLEM
    key = "no_data" if problem and w.status == STATUS_NO_DATA else event
    title = watch_text.text(locale, key, name=w.title)
    detail = watch_text.text(locale, "problem_body") if problem else " ".join(filter(None, [
        f"{watch_text.value(locale, value)}." if watch_text.value(locale, value) else "",
        watch_text.text(locale, "watching", rule=watch_text.rule(locale, w.rule)) if event != EVENT_NORMAL else "",
        watch_text.text(locale, "run_limit", n=run_limit) if run_limit else ""]))
    offers_run = (event in (EVENT_TRIPPED, EVENT_REMINDER) and w.action == ACTION_PROMPT
                  and not running and not w.prompt_started_at)
    episode = "problem" if problem else f"{w.trip_check_id}" + (":normal" if event == EVENT_NORMAL else "")
    subject = _subject(w, event, value, status=w.status, error_code=w.error_code,
                       run="running" if running else ("offer" if offers_run else None))
    if run_limit:
        subject["run_limit"] = run_limit
    if event == EVENT_REMINDER and w.prompt_report_id:
        subject.update(run="done", report_id=str(w.prompt_report_id))
    try:
        if event == EVENT_TRIPPED:
            await _withdraw_offers(db, w)
        await inbox_service.notify_users(
            db, organization_id=str(org.id), user_ids=[str(user.id)], source=SOURCE_WATCH, type=f"watch_{key}",
            title=title, body=detail, severity=SEVERITY[event], link=link_to(w), subject=subject,
            source_id=str(check.id) if check is not None else None, group_key=f"watch:{w.id}:{episode}",
            # Told once per outage: a cleared row is an earlier one.
            resurface_after_hours=0 if problem else None,
        )
    except Exception:
        logger.warning("watch %s: inbox notification failed", w.id, exc_info=True)
    if not running:  # the prompt's result is the nudge
        await _nudge(db, org, user, locale, title, detail, link_to(w),
                     run_link=link_to(w, run=True) if offers_run else None)


async def prompt_finished(db: AsyncSession, w: Watch, trip_check_id: str, report_id: Optional[str], outcome) -> None:
    from app.services.automation_alerts import notify_owner_of_failure
    from app.services.inbox_service import inbox_service

    org = await db.get(Organization, str(w.organization_id))
    user = await db.get(User, str(w.user_id))
    row = (await db.execute(select(Notification).where(
        Notification.organization_id == str(org.id), Notification.user_id == str(user.id),
        Notification.group_key == f"watch:{w.id}:{trip_check_id}",
        Notification.deleted_at.is_(None)).limit(1))).scalar_one_or_none()
    if row is not None:
        row.subject_json = {**(row.subject_json or {}), "run": "done" if outcome.ok else "failed", "report_id": report_id}
        await db.commit()
    if not outcome.ok:
        await notify_owner_of_failure(db, kind="watch", automation_id=str(w.id), automation_name=w.title, owner=user,
                                      organization=org, outcome=outcome, report_id=report_id, link=None if report_id else link_to(w))
        return
    locale = await _locale(db, org)
    title = watch_text.text(locale, "run_done", name=w.title)
    link = f"/reports/{report_id}"
    try:
        await inbox_service.notify_users(
            db, organization_id=str(org.id), user_ids=[str(user.id)], source=SOURCE_WATCH, type="watch_run_done",
            title=title, link=link, group_key=f"watch:{w.id}:{trip_check_id}:run",
            subject={"kind": "watch", "watch_id": str(w.id), "event": "run_done", "report_id": report_id, "i18n": {"name": w.title}})
    except Exception:
        logger.warning("watch %s: inbox notification failed", w.id, exc_info=True)
    await _nudge(db, org, user, locale, title, "", link, cta="open_run")


async def notify_shared(db: AsyncSession, t: Any, actor: User, user_ids: Iterable[str]) -> None:
    user_ids = list(user_ids)
    if not user_ids:
        return
    from app.services.inbox_service import inbox_service
    try:
        locale = await _locale(db, await db.get(Organization, str(t.organization_id)))
        name = actor.name or actor.email
        await inbox_service.notify_users(
            db, organization_id=str(t.organization_id), user_ids=user_ids, source=SOURCE_SHARE, type="share_watch",
            title=watch_text.text(locale, "shared", actor=name), body=watch_text.text(locale, "shared_body", name=t.title),
            link="/automations?tab=watches",
            subject={"kind": "shared_watch", "shared_watch_id": str(t.id), "i18n": {"actor": name, "name": t.title}},
            group_key=f"share_watch:{t.id}")
    except Exception:
        logger.warning("shared watch %s: share notification failed", t.id, exc_info=True)


async def _nudge(db, org, user, locale: str, title: str, body: str, link: str, *,
                 run_link: Optional[str] = None, cta: str = "open") -> None:
    """Chat when the person verified a platform, else email. Never raises:
    the inbox row is the record."""
    from app.services.email_renderer import render_watch_email
    from app.services.notification_service import notification_service
    from app.services.notify_service import ResolvedRecipient, notify_service

    links = [(watch_text.text(locale, cta), _absolute(link))]
    if run_link:
        links.insert(0, (watch_text.text(locale, "run"), _absolute(run_link)))
    try:
        message = "\n\n".join(filter(None, [title, body, "\n".join(f"{label}: {url}" for label, url in links)]))
        sent = await notify_service._chat_nudge(
            db, str(org.id), None, ResolvedRecipient(email=user.email, name=user.name, user_id=str(user.id)),
            message, "text", [], None, None)
        if sent is not None and sent[1]:
            return
    except Exception:
        logger.warning("watch: chat nudge failed", exc_info=True)
    if not user.email:
        return
    try:
        subject, html = render_watch_email(locale, title=title, body=body, links=links)
        await notification_service.send_custom_email(
            [user.email], subject, html, subtype="html", db=db, organization_id=str(org.id), purpose="system")
    except Exception:
        logger.warning("watch: email failed", exc_info=True)
