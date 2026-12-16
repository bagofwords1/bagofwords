"""Which published dashboards a schema change breaks, and who hears about it.

A Publish records the tables and columns each of a dashboard's steps read
(``dashboard_usage``: ``table_usage_events`` rows on the release's own steps,
``report_id`` NULL). When an agent's catalog changes (``notify_schema_change``
after a connection's schema refresh, scheduled or by hand), the tables and
columns the diff removed are matched against the rows of the live releases.

* Agent managers already get the ``schema_changed`` notification. Each one's
  row gets the affected dashboards *they* may see: name, what broke and a Fix
  button for those they may edit, a count for the rest (a dashboard's name can
  itself be confidential). The shared ``ReviewItem`` never carries names.
* Each dashboard's owner and last publisher who is not already such a manager
  gets ``dashboard_schema_broken`` about that dashboard alone.

A column that changed type breaks nothing for sure: the queries that read it
run again in the background (dashboard_type_check), and only a result whose
shape changed is reported, the same way.

A table the diff lists as removed may also have been turned off for the agent:
queries on it are refused all the same ("not enabled for this agent"), so it
breaks the dashboard and counts. Best-effort: nothing here can fail a sync.
"""
from __future__ import annotations

import logging
from collections import defaultdict
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, func, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactRelease
from app.models.notification import SOURCE_DASHBOARD, SOURCE_REVIEW, Notification
from app.models.query import Query
from app.models.step import Step
from app.models.table_usage_event import TableUsageEvent
from app.models.user import User

logger = logging.getLogger(__name__)

TABLE_REMOVED = "table_removed"
COLUMN_REMOVED = "column_removed"
RESULT_CHANGED = "result_changed"  # a retyped column changed the result (dashboard_type_check)

STATUS_WILL_FAIL = "will_fail"
STATUS_CHANGED = "changed"

ACCESS_EDIT = "edit"
ACCESS_VIEW = "view"

# Org setting (OrganizationSettings.config): also email the people notified.
# Off by default: an admin opts in from Settings → Email.
EMAIL_ENABLED_KEY = "dashboard_schema_alerts_email"


async def org_email_enabled(db, organization_id: str) -> bool:
    """Whether the org emails dashboard schema alerts (default False; a
    missing row or key, or a read error, all mean no)."""
    from app.models.organization_settings import OrganizationSettings

    try:
        row = (await db.execute(select(OrganizationSettings).where(
            OrganizationSettings.organization_id == str(organization_id)))).scalar_one_or_none()
        return bool(row.get_config(EMAIL_ENABLED_KEY, False)) if row is not None else False
    except Exception:
        logger.warning("dashboard alerts: reading the org email setting failed", exc_info=True)
        return False


def retyped(diff: dict | None) -> dict[str, list[dict]]:
    """{table (lower-cased): [{"column", "from", "to"}]} of a schema diff."""
    out: dict[str, list[dict]] = {}
    for change in (diff or {}).get("changed") or []:
        name = str(change.get("table") or "").lower()
        moves = [{"column": str(t.get("col")), "from": t.get("from"), "to": t.get("to")}
                 for t in change.get("type_changes") or [] if isinstance(t, dict) and t.get("col")]
        if name and moves:
            out[name] = moves
    return out


async def _dependent_rows(db, organization_id: str, data_source_id: str, names: set[str]) -> list:
    """Usage rows of live releases on the agent's tables ``names`` (lower-cased):
    (artifact id, title, owner, last publisher, step id, query title, table, columns)."""
    return (await db.execute(
        select(Artifact.id, Artifact.title, Artifact.owner_id, ArtifactRelease.published_by,
               Step.id, Query.title, TableUsageEvent.table_fqn, TableUsageEvent.columns)
        .select_from(TableUsageEvent)
        .join(Step, Step.id == TableUsageEvent.step_id)
        .join(Query, Query.id == Step.query_id)
        .join(ArtifactRelease, ArtifactRelease.id == Query.artifact_release_id)
        .join(Artifact, and_(Artifact.published_release_id == ArtifactRelease.id,
                             Artifact.id == ArtifactRelease.artifact_id))
        .where(
            TableUsageEvent.org_id == str(organization_id),
            TableUsageEvent.data_source_id == str(data_source_id),
            TableUsageEvent.report_id.is_(None),
            func.lower(TableUsageEvent.table_fqn).in_(sorted(names)),
            ArtifactRelease.status == "ready",
            ArtifactRelease.deleted_at.is_(None),
            Artifact.deleted_at.is_(None),
        )
    )).all()


def _base(aid, title, owner_id, published_by) -> dict:
    return {"id": str(aid), "title": title, "owner_id": str(owner_id) if owner_id else None,
            "published_by": str(published_by) if published_by else None, "link": f"/d/{aid}",
            "status": STATUS_WILL_FAIL, "problems": [], "added": {}, "added_tables": []}


def added_tables(diff: dict | None) -> list[str]:
    """Tables the same change added, turned on for the agent or not (a renamed
    table comes back as a new, inactive one): rename hints for the Fix request."""
    diff = diff or {}
    names = [str(t) for t in (diff.get("added_tables") or []) + (diff.get("new_inactive_tables") or []) if t]
    return list(dict.fromkeys(names))


def renames(diff: dict | None) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """({old table: new table}, {table: {old column: new column}}) the diff
    thinks were renamed, keys lower-cased: a hint shown beside the break."""
    diff = diff or {}
    tables = {str(r["from"]).lower(): str(r["to"]) for r in diff.get("renamed_tables") or []
              if isinstance(r, dict) and r.get("from") and r.get("to")}
    columns: dict[str, dict[str, str]] = {}
    for change in diff.get("changed") or []:
        for r in change.get("renamed_cols") or []:
            if isinstance(r, dict) and r.get("from") and r.get("to"):
                columns.setdefault(str(change.get("table") or "").lower(), {})[str(r["from"]).lower()] = str(r["to"])
    return tables, columns


def removals(diff: dict | None) -> tuple[set[str], dict[str, set[str]], dict[str, list[str]]]:
    """(removed tables, {table: removed columns}, {table: added columns}) of a
    schema diff, table names lower-cased (usage rows store them so)."""
    diff = diff or {}
    tables = {str(t).lower() for t in diff.get("removed_tables") or [] if t}
    columns: dict[str, set[str]] = {}
    added: dict[str, list[str]] = {}
    for change in diff.get("changed") or []:
        name = str(change.get("table") or "").lower()
        if not name:
            continue
        gone = {str(c).lower() for c in change.get("removed_cols") or [] if c}
        if gone:
            columns[name] = gone
        new = [str(c.get("name")) for c in change.get("added_cols") or [] if isinstance(c, dict) and c.get("name")]
        if new:
            added[name] = new
    return tables, columns, added


async def affected_dashboards(db, organization_id: str, data_source_id: str, diff: dict | None) -> list[dict]:
    """The live published dashboards whose recorded dependencies the diff
    removed, each with what broke in which query:

    ``{"id", "title", "owner_id", "published_by", "link",
       "problems": [{"query", "table", "column", "kind", "columns", "renamed_to"?}],
       "added": {table: [col]}, "added_tables": [table]}``

    ``columns`` are the columns of that table the query read at Publish: what
    a replacement must still provide. ``renamed_to`` is the table or column
    that most likely replaced the removed one (``schema_diff``), if any;
    ``renamed_to_inactive`` when that table is not enabled for the agent yet.
    """
    tables, columns, added = removals(diff)
    names = tables | set(columns)
    if not names:
        return []
    rows = await _dependent_rows(db, organization_id, data_source_id, names)

    new_tables = added_tables(diff)
    renamed_tables, renamed_cols = renames(diff)
    inactive = {str(t).lower() for t in (diff or {}).get("new_inactive_tables") or [] if t}
    found: dict[str, dict] = {}
    for aid, title, owner_id, published_by, _step_id, query_title, table_fqn, used in rows:
        table = (table_fqn or "").lower()
        used_cols = sorted({str(c) for c in (used or [])})
        problems = []
        if table in tables:
            problems.append({"query": query_title, "table": table_fqn, "column": None, "kind": TABLE_REMOVED,
                             "columns": used_cols})
        else:
            for col in (c for c in used_cols if c.lower() in columns.get(table, set())):
                problems.append({"query": query_title, "table": table_fqn, "column": col, "kind": COLUMN_REMOVED,
                                 "columns": used_cols})
        for p in problems:
            to = (renamed_tables.get(table) if p["kind"] == TABLE_REMOVED
                  else renamed_cols.get(table, {}).get(str(p["column"]).lower()))
            if to:
                p["renamed_to"] = to
                if p["kind"] == TABLE_REMOVED and to.lower() in inactive:
                    # Came back turned off for the agent: queries on it are
                    # refused until someone who manages the agent enables it.
                    p["renamed_to_inactive"] = True
        if not problems:
            continue
        dash = found.setdefault(str(aid), {**_base(aid, title, owner_id, published_by),
                                           "added_tables": new_tables})
        for p in problems:
            if p not in dash["problems"]:
                dash["problems"].append(p)
            if added.get(table):
                dash["added"][table_fqn] = added[table]
    return sorted(found.values(), key=lambda d: (d["title"] or "").lower())


async def type_change_candidates(db, organization_id: str, data_source_id: str, diff: dict | None) -> list[dict]:
    """The live dashboards with a step that reads a column the diff retyped:
    what dashboard_type_check runs. Each: the dashboard's fields plus
    ``step_ids``, ``queries`` {step id: query title} and ``retyped``."""
    moves = retyped(diff)
    if not moves:
        return []
    found: dict[str, dict] = {}
    for aid, title, owner_id, published_by, step_id, query_title, table_fqn, used in await _dependent_rows(
            db, organization_id, data_source_id, set(moves)):
        table = (table_fqn or "").lower()
        used_cols = {str(c).lower() for c in (used or [])}
        hits = [dict(m, table=table_fqn) for m in moves.get(table, []) if m["column"].lower() in used_cols]
        if not hits:
            continue
        dash = found.setdefault(str(aid), {**_base(aid, title, owner_id, published_by),
                                           "step_ids": [], "queries": {}, "retyped": []})
        if str(step_id) not in dash["step_ids"]:
            dash["step_ids"].append(str(step_id))
            dash["queries"][str(step_id)] = query_title
        for h in hits:
            if h not in dash["retyped"]:
                dash["retyped"].append(h)
    return list(found.values())


async def access_level(db, artifact: Artifact, user: User) -> str | None:
    """``edit`` when the user may open the dashboard's edit conversation (the
    Fix button: the edit route needs ``publish_reports`` too), ``view`` when
    they may only read it, else None."""
    from app.core.permission_resolver import resolve_permissions
    from app.services import dashboard_access

    if await dashboard_access.can_edit(db, artifact, user):
        resolved = await resolve_permissions(db, str(user.id), str(artifact.organization_id))
        if resolved.has_org_permission("publish_reports"):
            return ACCESS_EDIT
    try:
        caps = await dashboard_access.capabilities(db, artifact, user)
    except Exception:
        caps = set()
    return ACCESS_VIEW if dashboard_access.CAP_VIEW in caps else None


def _entry(dash: dict, level: str) -> dict:
    """What one reader's notification carries about a dashboard."""
    return {"id": dash["id"], "title": dash["title"], "link": dash["link"], "can_fix": level == ACCESS_EDIT,
            "status": dash.get("status", STATUS_WILL_FAIL), "problems": dash["problems"], "added": dash["added"],
            "added_tables": dash.get("added_tables") or [], "agent": dash.get("agent"),
            "detected_at": dash.get("detected_at"), "change_id": dash.get("change_id")}


def _merge(existing: list[dict] | None, new: list[dict]) -> list[dict]:
    """Entries already on a notification plus new ones, one per dashboard.
    Two reports of the same schema change (its removals, then the background
    type check) are merged; a later change replaces what an earlier one said
    about that dashboard, so a problem already fixed is not repeated. "Later"
    is the change's detection time, not the order reports arrive in: the type
    check of an older change can finish after a newer change was delivered,
    and is then dropped rather than wiping the newer report."""
    out = {d["id"]: dict(d) for d in existing or [] if isinstance(d, dict) and d.get("id")}
    for d in new:
        cur = out.get(d["id"])
        if cur is None or not d.get("change_id") or not cur.get("change_id"):
            out[d["id"]] = d
            continue
        if cur.get("change_id") != d.get("change_id"):
            if (d.get("detected_at") or "") >= (cur.get("detected_at") or ""):
                out[d["id"]] = d
            continue
        problems = list(cur.get("problems") or [])
        cur["problems"] = problems + [p for p in d["problems"] if p not in problems]
        if d.get("status") == STATUS_WILL_FAIL:
            cur["status"] = STATUS_WILL_FAIL
        cur["added"] = {**(cur.get("added") or {}), **(d.get("added") or {})}
        cur["added_tables"] = list(dict.fromkeys((cur.get("added_tables") or []) + (d.get("added_tables") or [])))
        cur["detected_at"] = d.get("detected_at") or cur.get("detected_at")
        cur["can_fix"] = d.get("can_fix", cur.get("can_fix"))
    return sorted(out.values(), key=lambda e: (e.get("title") or "").lower())


async def visible_to(db, dashboards: list[dict], artifacts: dict, user: User) -> tuple[list[dict], dict[str, str]]:
    """The dashboards ``user`` may see (with ``can_fix``), and the others as
    {dashboard id: when the change was seen}: counted by id, so a dashboard
    reported twice is counted once and a later one is never dropped."""
    shown, hidden = [], {}
    for dash in dashboards:
        level = await access_level(db, artifacts[dash["id"]], user)
        if level is None:
            hidden[dash["id"]] = dash.get("detected_at") or ""
        else:
            shown.append(_entry(dash, level))
    return shown, hidden


def _hidden_ids(subject: dict) -> dict[str, str]:
    ids = subject.get("dashboards_hidden_ids")
    return dict(ids) if isinstance(ids, dict) else {}


def _naive_utc(value: str | None):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


async def _still_open(db, seen: dict[str, str]) -> set[str]:
    """Of {dashboard id: when a change to it was seen}, the dashboards still
    broken as far as we know: live, and not published again since (a new
    Publish means someone fixed it, or chose to keep it as is)."""
    if not seen:
        return set()
    rows = (await db.execute(
        select(Artifact.id, ArtifactRelease.published_at)
        .join(ArtifactRelease, ArtifactRelease.id == Artifact.published_release_id)
        .where(Artifact.id.in_(list(seen)), Artifact.deleted_at.is_(None))
    )).all()
    open_ids = set()
    for aid, published_at in rows:
        seen_at = _naive_utc(seen.get(str(aid)))
        if published_at is None or seen_at is None or published_at <= seen_at:
            open_ids.add(str(aid))
    return open_ids


def _manager_rows_query(organization_id: str, data_source_id: str):
    return select(Notification).where(
        Notification.organization_id == str(organization_id),
        Notification.source == SOURCE_REVIEW,
        Notification.type == "schema_changed",
        Notification.group_key == f"schema_changed:{data_source_id}",
        Notification.deleted_at.is_(None),
        Notification.dismissed_at.is_(None),
    )


async def manager_dashboards(db, organization_id: str, data_source_id: str) -> dict[str, dict]:
    """What the agent managers' schema_changed rows say about dashboards now,
    per manager. Read before ``emit_schema_changed`` rebuilds those rows
    (their subject is replaced, ``dashboards`` and all), so
    ``notify_affected_dashboards`` can carry the still-broken ones forward:
    a later change, even one that only adds a column, must not make a broken
    dashboard disappear from a manager's view."""
    out: dict[str, dict] = {}
    try:
        for row in (await db.execute(_manager_rows_query(organization_id, data_source_id))).scalars().all():
            subject = row.subject_json or {}
            dashboards = [d for d in subject.get("dashboards") or [] if isinstance(d, dict) and d.get("id")]
            hidden = _hidden_ids(subject)
            if dashboards or hidden:
                out[str(row.user_id)] = {"dashboards": dashboards, "hidden": hidden}
    except Exception:
        logger.warning("dashboard alerts: reading the managers' rows failed", exc_info=True)
    return out


async def restore_manager_dashboards(db, organization_id: str, data_source_id: str,
                                     carried: dict[str, dict] | None) -> None:
    """Put back on each manager's refreshed row the dashboards an earlier
    change reported that are still broken (``_still_open``)."""
    if not carried:
        return
    seen: dict[str, str] = {}
    for entry in carried.values():
        for d in entry["dashboards"]:
            seen.setdefault(d["id"], d.get("detected_at") or "")
        for aid, at in entry["hidden"].items():
            seen.setdefault(aid, at or "")
    open_ids = await _still_open(db, seen)
    for row in (await db.execute(_manager_rows_query(organization_id, data_source_id))).scalars().all():
        entry = carried.get(str(row.user_id))
        if not entry:
            continue
        subject = row.subject_json or {}
        kept = [d for d in entry["dashboards"] if d["id"] in open_ids]
        hidden = {aid: at for aid, at in entry["hidden"].items() if aid in open_ids}
        hidden.update(_hidden_ids(subject))
        row.subject_json = {**subject, "dashboards": _merge(kept, subject.get("dashboards") or []),
                            "dashboards_hidden_ids": hidden, "dashboards_hidden": len(hidden)}
    await db.commit()


async def notify_affected_dashboards(db, organization_id: str, data_source_id: str, diff: dict | None, *,
                                     agent_name: str | None = None, connection_name: str | None = None,
                                     connection_id: str | None = None,
                                     carried: dict[str, dict] | None = None) -> list[dict]:
    """Tell the agent's managers and the dashboards' owners which published
    dashboards the diff breaks, and start the background check of those that
    read a retyped column. Runs after ``emit_schema_changed`` (whose rows it
    completes); ``carried`` is what those rows said before it
    (``manager_dashboards``). Returns the dashboards the removals break."""
    names = {"agent_name": agent_name, "connection_name": connection_name, "connection_id": connection_id}
    await restore_manager_dashboards(db, organization_id, data_source_id, carried)
    # One id and one detection time for this schema change: its two
    # deliveries (removals now, the type check later) merge on a
    # notification and both say when the change was seen; a later change
    # replaces them.
    change = {"change_id": uuid.uuid4().hex, "detected_at": datetime.now(timezone.utc).isoformat()}
    dashboards = await affected_dashboards(db, organization_id, data_source_id, diff)
    for dash in dashboards:
        dash.update(change)
    if dashboards:
        await deliver(db, organization_id, data_source_id, dashboards, **names)
    candidates = await type_change_candidates(db, organization_id, data_source_id, diff)
    for dash in candidates:
        dash.update(change)
    if candidates:
        from app.core.fire_and_forget import spawn
        from app.services.dashboard_type_check import check_type_changes

        spawn(check_type_changes(str(organization_id), str(data_source_id), candidates, **names))
    return dashboards


async def deliver(db, organization_id: str, data_source_id: str, dashboards: list[dict], *,
                  agent_name: str | None = None, connection_name: str | None = None,
                  connection_id: str | None = None) -> None:
    """Put ``dashboards`` on the managers' schema_changed rows (each as that
    manager may see them, merged with what is there) and send each
    dashboard's owner and last publisher who is not a manager their own."""
    # What the Fix request names: the agent, and when the change was seen.
    now = datetime.now(timezone.utc).isoformat()
    for dash in dashboards:
        dash.setdefault("agent", agent_name)
        dash.setdefault("detected_at", now)
    artifacts = {str(a.id): a for a in (await db.execute(
        select(Artifact).where(Artifact.id.in_([d["id"] for d in dashboards]))
    )).scalars().all()}
    users: dict[str, User | None] = {}

    async def user(uid: str) -> User | None:
        if uid not in users:
            users[uid] = await db.get(User, uid)
        return users[uid]

    # 1. The managers' schema_changed rows, just written or refreshed.
    manager_rows = (await db.execute(_manager_rows_query(organization_id, data_source_id))).scalars().all()
    managers: set[str] = set()
    told: dict[str, list[dict]] = {}  # who was notified, with what they may see: the email
    for row in manager_rows:
        person = await user(str(row.user_id))
        managers.add(str(row.user_id))
        if person is None:
            continue
        shown, hidden = await visible_to(db, dashboards, artifacts, person)
        subject = row.subject_json or {}
        if shown:
            told[str(row.user_id)] = shown
        hidden_ids = {**_hidden_ids(subject), **hidden}
        row.subject_json = {**subject, "dashboards": _merge(subject.get("dashboards"), shown),
                            "dashboards_hidden_ids": hidden_ids, "dashboards_hidden": len(hidden_ids)}
    await db.commit()

    # 2. Each dashboard's owner and last publisher, about that dashboard.
    from app.services.inbox_service import inbox_service

    for dash in dashboards:
        recipients = [uid for uid in dict.fromkeys([dash["owner_id"], dash["published_by"]])
                      if uid and uid not in managers]
        for uid in recipients:
            person = await user(uid)
            if person is None:
                continue
            level = await access_level(db, artifacts[dash["id"]], person)
            if level is None:
                continue
            title = dash["title"] or "Dashboard"
            # A notice the owner dismissed stays dismissed for that change,
            # but a later change is a new event: a new notice.
            latest = (await db.execute(select(Notification.dismissed_at, Notification.subject_json).where(
                Notification.organization_id == str(organization_id), Notification.user_id == uid,
                Notification.group_key == f"dashboard_schema:{dash['id']}", Notification.deleted_at.is_(None),
            ).order_by(Notification.created_at.desc()).limit(1))).first()
            dedup = True
            if latest is not None and latest.dismissed_at is not None:
                dismissed_changes = {d.get("change_id") for d in (latest.subject_json or {}).get("dashboards") or []
                                     if isinstance(d, dict)}
                if dash.get("change_id") and dash.get("change_id") in dismissed_changes:
                    continue
                dedup = False
            previous = (await db.execute(select(Notification.subject_json).where(
                Notification.organization_id == str(organization_id), Notification.user_id == uid,
                Notification.group_key == f"dashboard_schema:{dash['id']}", Notification.deleted_at.is_(None),
                Notification.dismissed_at.is_(None), Notification.resolved_at.is_(None),
            ).order_by(Notification.created_at.desc()).limit(1))).scalar_one_or_none() or {}
            entries = _merge(previous.get("dashboards"), [_entry(dash, level)])
            told[uid] = _merge(told.get(uid), [_entry(dash, level)])
            # Only a changed result (no removal, nothing failing): its own wording.
            changed_only = all(e.get("status") == STATUS_CHANGED for e in entries)
            variant = {"title_variant": "changed", "variant": "changed"} if changed_only else {}
            await inbox_service.notify_users(
                db, organization_id=str(organization_id), user_ids=[uid], source=SOURCE_DASHBOARD,
                type="dashboard_schema_broken",
                title=(f'"{title}" may show different results' if changed_only
                       else f'"{title}" uses something that was removed'),
                body=(f"A column this dashboard reads changed type in {agent_name or 'its agent'}, and its "
                      "result changed." if changed_only else
                      f"A schema change in {agent_name or 'its agent'} removed a table or column this "
                      "dashboard reads. Its next refresh will fail."),
                severity="warning", link=dash["link"],
                subject={
                    "kind": "dashboard_schema", "data_source_id": str(data_source_id),
                    "agent_name": agent_name, "connection": {"id": connection_id, "name": connection_name},
                    "dashboards": entries, "dashboards_hidden": 0,
                    "i18n": {"dashboard": title, "agent": agent_name or "", **variant},
                },
                group_key=f"dashboard_schema:{dash['id']}",
                dedup=dedup,
            )

    if told and await org_email_enabled(db, organization_id):
        # In the background: one SMTP send per person (up to 20 s each) must
        # not hold the schema refresh that found the change.
        from app.core.fire_and_forget import spawn

        spawn(_email(str(organization_id), dict(told), agent_name))


async def _email(organization_id: str, told: dict[str, list[dict]], agent_name: str | None) -> None:
    """One email per person notified, listing only the dashboards they may
    see. Its own session (the caller's is gone by now). Best-effort: a failed
    send is logged by the sender."""
    from app.dependencies import _locale_from_org, async_session_maker
    from app.models.organization import Organization
    from app.services.notification_service import notification_service
    from app.settings.config import settings

    try:
        async with async_session_maker() as db:
            emails = {str(uid): e for uid, e in (await db.execute(
                select(User.id, User.email).where(User.id.in_(list(told))))).all() if e}
            organization = await db.get(Organization, str(organization_id))
            locale = _locale_from_org(organization) if organization is not None else None
        base_url = getattr(settings.bow_config, "base_url", None) or "http://localhost:3000"
    except Exception:
        logger.warning("dashboard alerts: preparing the email failed", exc_info=True)
        return
    for uid, dashboards in told.items():
        if uid not in emails:
            continue
        await notification_service.send_dashboard_schema_change(
            [emails[uid]], agent_name=agent_name or "", dashboards=dashboards, base_url=base_url,
            organization_id=str(organization_id), locale=locale)
