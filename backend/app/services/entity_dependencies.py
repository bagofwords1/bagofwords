"""Which published dashboards read a saved query.

A dashboard's live release holds its own copies of steps; their code reaches a
saved query with `load_entity("<id, slug or title>")`. When a saved query is
about to change (edited, unpublished, sent for approval, rejected or deleted),
this finds the dashboards whose live release reads it, so the people who
change it are warned and the dashboards' owners told.

Found at change time from the code itself, nothing recorded in advance: every
`load_entity` ref of the live releases' steps is resolved exactly as a run
resolves it (entity_former_names.resolve_entity_ref: id, slug, title, a former
name, then a partial match, the dashboard's own agents first), so a ref by an
old name or a partial one counts when the run would read this saved query
through it.

Only the dashboards that read it directly count. A saved query cannot load
another one when it runs (its run has no load_entity), so a saved query whose
code names this one keeps the rows it was saved with: a change here never
reaches the dashboards that read it.
"""
from __future__ import annotations

import logging

from sqlalchemy import and_, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactRelease
from app.models.entity import Entity
from app.models.query import Query
from app.models.step import Step

logger = logging.getLogger(__name__)

async def dashboards_reading(db, organization_id: str, entity_id: str) -> list[dict]:
    """The live published dashboards that read saved query ``entity_id``,
    each with the queries whose code does::

        {"id", "title", "owner_id", "published_by", "link",
         "queries": [{"step_id", "query", "ref"}]}

    ``ref`` is the name the code spells. Sorted by title. Best-effort: an
    error is logged and reads as no dashboards (a warning must never block
    the change)."""
    try:
        return await _dashboards_reading(db, str(organization_id), str(entity_id))
    except Exception:
        logger.warning("entity dependencies: dashboards reading %s not found", entity_id, exc_info=True)
        return []


async def _dashboards_reading(db, organization_id: str, entity_id: str) -> list[dict]:
    from app.ai.code_execution.loadables import extract_loadable_refs
    from app.models.artifact_release import artifact_release_data_source_association as on_release
    from app.services.entity_former_names import resolve_entity_ref

    rows = (await db.execute(
        select(Artifact.id, Artifact.title, Artifact.owner_id, ArtifactRelease.published_by,
               Step.id, Query.title, Step.code, ArtifactRelease.id)
        .select_from(Step)
        .join(Query, and_(Query.default_step_id == Step.id))
        .join(ArtifactRelease, ArtifactRelease.id == Query.artifact_release_id)
        .join(Artifact, and_(Artifact.published_release_id == ArtifactRelease.id,
                             Artifact.id == ArtifactRelease.artifact_id))
        .where(
            Artifact.organization_id == organization_id,
            Artifact.deleted_at.is_(None),
            ArtifactRelease.status == "ready",
            ArtifactRelease.deleted_at.is_(None),
            Query.deleted_at.is_(None),
            Step.code.ilike("%load_entity%"),
        )
    )).all()

    # The same name can be another saved query on another dashboard's agents.
    agents: dict[str, set[str]] = {}
    release_ids = {str(r[7]) for r in rows}
    if release_ids:
        for release_id, ds_id in (await db.execute(
            select(on_release.c.artifact_release_id, on_release.c.data_source_id)
            .where(on_release.c.artifact_release_id.in_(release_ids))
        )).all():
            agents.setdefault(str(release_id), set()).add(str(ds_id))
    resolved: dict[tuple, str | None] = {}
    found: dict[str, dict] = {}
    for aid, title, owner_id, published_by, step_id, query_title, code, release_id in rows:
        run_agents = frozenset(agents.get(str(release_id), ()))
        for ref in extract_loadable_refs(code or "")[1]:
            key = (run_agents, ref)
            if key not in resolved:
                hit = await resolve_entity_ref(db, organization_id, ref, agent_ids=run_agents)
                resolved[key] = str(hit.id) if hit is not None else None
            target = resolved[key]
            if target != entity_id:
                continue
            dash = found.setdefault(str(aid), {
                "id": str(aid), "title": title, "link": f"/d/{aid}",
                "owner_id": str(owner_id) if owner_id else None,
                "published_by": str(published_by) if published_by else None,
                "queries": [],
            })
            entry = {"step_id": str(step_id), "query": query_title, "ref": ref}
            if entry not in dash["queries"]:
                dash["queries"].append(entry)
    return sorted(found.values(), key=lambda d: (d["title"] or "").lower())


async def visible_to(db, dashboards: list[dict], user) -> dict:
    """The dashboards ``user`` may open (names, with whether they may edit
    it), and how many others: a dashboard's name can itself be confidential.
    ``{"dashboards": [{"id", "title", "link", "can_edit", "queries"}],
    "hidden": int, "total": int}``."""
    from app.services.dashboard_dependencies import ACCESS_EDIT, access_level

    if not dashboards:
        return {"dashboards": [], "hidden": 0, "total": 0}
    artifacts = {str(a.id): a for a in (await db.execute(
        select(Artifact).where(Artifact.id.in_([d["id"] for d in dashboards]))
    )).scalars().all()}
    shown, hidden = [], 0
    for dash in dashboards:
        artifact = artifacts.get(dash["id"])
        level = await access_level(db, artifact, user) if artifact is not None else None
        if level is None:
            hidden += 1
            continue
        shown.append({"id": dash["id"], "title": dash["title"], "link": dash["link"],
                      "can_edit": level == ACCESS_EDIT,
                      "queries": [q["query"] for q in dash["queries"] if q.get("query")]})
    return {"dashboards": shown, "hidden": hidden, "total": len(dashboards)}


async def agent_scoped_entity_ids(db, organization_id: str, data_source_id: str) -> list[str]:
    """The saved queries attached to this agent and to no other: deleting the
    agent deletes them (DataSourceService._delete_agent_scoped_entities)."""
    from app.models.entity import entity_data_source_association as assoc

    attached_elsewhere = select(assoc.c.entity_id).where(assoc.c.data_source_id != str(data_source_id))
    rows = (await db.execute(
        select(Entity.id)
        .join(assoc, assoc.c.entity_id == Entity.id)
        .where(
            assoc.c.data_source_id == str(data_source_id),
            Entity.organization_id == str(organization_id),
            Entity.deleted_at.is_(None),
            ~Entity.id.in_(attached_elsewhere),
        )
    )).all()
    return [str(r[0]) for r in rows]


async def dashboards_reading_any(db, organization_id: str, entity_ids: list[str]) -> list[dict]:
    """``dashboards_reading`` for several saved queries at once, one entry per
    dashboard (its queries merged)."""
    merged: dict[str, dict] = {}
    for eid in entity_ids:
        for dash in await dashboards_reading(db, organization_id, eid):
            cur = merged.setdefault(dash["id"], {**dash, "queries": []})
            for q in dash["queries"]:
                if q not in cur["queries"]:
                    cur["queries"].append(q)
    return sorted(merged.values(), key=lambda d: (d["title"] or "").lower())


# What happened to the saved query, as the notification and the Fix request say.
CHANGED = "entity_changed"          # its code changed and its result's shape did too
FAILS = "entity_fails"              # its code changed and it no longer runs (reason: live | stale)
UNAVAILABLE = "entity_unavailable"  # out of "published" (unpublished, sent for approval)
DELETED = "entity_deleted"          # deleted (its definition is kept on the notice)

# In the stored result (data["info"]): which definition produced it, so a run
# can tell it follows an edit (another fingerprint) and compare what changed.
FINGERPRINT_KEY = "definition_fingerprint"


def definition_fingerprint(entity, code: str | None = None) -> str:
    """A hash of what a saved query's result depends on: its code, its
    parameters and the agents it reads. A rename or a new description leaves
    it as is."""
    import hashlib
    import json

    parts = {
        "code": code if code is not None else (getattr(entity, "code", "") or ""),
        "parameters": getattr(entity, "parameters", None) or [],
        "agents": sorted(str(ds.id) for ds in (getattr(entity, "data_sources", None) or [])),
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def stored_fingerprint(data) -> str | None:
    info = (data or {}).get("info") if isinstance(data, dict) else None
    return info.get(FINGERPRINT_KEY) if isinstance(info, dict) else None


def stamp_fingerprint(data, fingerprint: str):
    """The result with the fingerprint of the definition that produced it."""
    if not isinstance(data, dict):
        return data
    info = dict(data.get("info") or {})
    info[FINGERPRINT_KEY] = fingerprint
    return {**data, "info": info}


async def tell_owners(db, organization_id: str, entity, dashboards: list[dict], *, kind: str,
                      reason: str | None = None, issues: list | None = None, failure: str | None = None,
                      actor_id: str | None = None) -> int:
    """Notify each dashboard's owner and last publisher (who may open it)
    that the saved query it reads changed: in-app only, with the Fix button.
    One notice per person per dashboard; a later change replaces what an
    earlier one said (dashboard_dependencies._merge). Returns how many people
    were told. Best-effort: never raises."""
    try:
        return await _tell_owners(db, str(organization_id), entity, dashboards, kind=kind, reason=reason,
                                  issues=issues, failure=failure, actor_id=actor_id)
    except Exception:
        logger.warning("entity dependencies: owners of dashboards reading %s not told",
                       getattr(entity, "id", None), exc_info=True)
        return 0


def _status(kind: str, reason: str | None) -> str:
    return "changed" if kind == CHANGED or (kind == FAILS and reason == "stale") else "will_fail"


def _variant(kind: str | None, reason: str | None) -> str | None:
    return "entity_stale" if kind == FAILS and reason == "stale" else kind


def _entry_of(previous: list | None, dashboard_id: str) -> dict | None:
    return next((d for d in previous or [] if isinstance(d, dict) and d.get("id") == dashboard_id), None)


def _own_problems(entry: dict | None, entity_id: str) -> list[dict]:
    return [p for p in (entry or {}).get("problems") or []
            if isinstance(p, dict) and p.get("entity_id") == entity_id]


def _keep_other_queries(entry: dict, previous: list | None, entity_id: str,
                        still_open: set[str] | None = None) -> dict:
    """A dashboard has one notice, but each saved query it reads is its own
    problem: a newer report about this saved query replaces only what was
    said about it, and what the notice said about the others stays (two
    saved queries deleted with their agent are both listed), unless that one
    is fixed by now (``still_open``: the saved queries whose problem still
    holds; None keeps all). The dashboard takes the worst status of what is
    left, and the notice is worded after it."""
    others = [p for p in (_entry_of(previous, entry["id"]) or {}).get("problems") or []
              if isinstance(p, dict) and p.get("entity_id") and p.get("entity_id") != entity_id
              and (still_open is None or p.get("entity_id") in still_open)]
    if not others:
        return entry
    problems = others + [p for p in entry["problems"] if p not in others]
    failing = [p for p in problems if _status(p.get("kind"), p.get("reason")) == "will_fail"]
    worst = failing[0] if failing else entry["problems"][0] if entry["problems"] else problems[0]
    return {**entry, "problems": problems, "status": "will_fail" if failing else "changed",
            "variant": _variant(worst.get("kind"), worst.get("reason"))}


def _last_success(entity) -> str | None:
    """When the saved query last ran successfully (a failed run stores
    nothing): a problem "no longer runs" holds until this moves."""
    at = getattr(entity, "last_refreshed_at", None)
    return at.isoformat() if at is not None else None


async def _still_open(db, problems: list[dict]) -> set[str]:
    """Of the saved queries these problems are about, those whose problem
    still holds: still deleted, still out of "published", or still not
    running its current definition. A changed result stays until the
    dashboard is fixed, which the notice cannot see."""
    ids = list({str(p["entity_id"]) for p in problems if isinstance(p, dict) and p.get("entity_id")})
    if not ids:
        return set()
    from sqlalchemy.orm import selectinload

    current = {str(e.id): e for e in (await db.execute(
        select(Entity).options(selectinload(Entity.data_sources)).where(Entity.id.in_(ids))
    )).scalars().all()}
    open_ids = set()
    for p in problems:
        eid = str(p.get("entity_id") or "")
        e = current.get(eid)  # None: deleted (deleted ones are hidden from reads)
        kind = p.get("kind")
        if kind == DELETED:
            holds = e is None
        elif kind == UNAVAILABLE:
            holds = e is None or e.status != "published"
        elif kind == FAILS:
            # Fixed once it ran successfully after the problem was seen.
            holds = e is None or e.status != "published" or (
                _last_success(e) == p.get("since") if "since" in p
                else stored_fingerprint(e.data) != definition_fingerprint(e))
        else:
            holds = True
        if holds:
            open_ids.add(eid)
    return open_ids


async def _tell_owners(db, organization_id, entity, dashboards, *, kind, reason, issues, failure, actor_id) -> int:
    import uuid
    from datetime import datetime, timezone

    from app.models.notification import SOURCE_DASHBOARD, Notification
    from app.models.user import User
    from app.services.dashboard_dependencies import ACCESS_EDIT, _merge, access_level
    from app.services.inbox_service import inbox_service

    if not dashboards:
        return 0
    change = {"change_id": uuid.uuid4().hex, "detected_at": datetime.now(timezone.utc).isoformat()}
    columns = []
    data = getattr(entity, "data", None)
    if isinstance(data, dict):
        columns = [c.get("field") for c in data.get("columns") or [] if isinstance(c, dict) and c.get("field")]
    deleted = kind == DELETED
    # A saved query that no longer runs breaks the dashboard only when it is
    # live (run on every read); otherwise the dashboard keeps its last stored
    # result and only stops updating ("stale").
    status = _status(kind, reason)
    variant = "entity_stale" if kind == FAILS and reason == "stale" else kind
    artifacts = {str(a.id): a for a in (await db.execute(
        select(Artifact).where(Artifact.id.in_([d["id"] for d in dashboards])))).scalars().all()}
    # What each query of the dashboard shows readers today (its last stored
    # result): the Fix request says what the next refresh will lose, which
    # the agent cannot see once the saved query changed.
    shown_by_step: dict[str, list[str]] = {}
    if kind == CHANGED:
        from app.services.dashboard_type_check import _columns
        step_ids = list({q["step_id"] for d in dashboards for q in d["queries"]})
        for sid, data in (await db.execute(select(Step.id, Step.data).where(Step.id.in_(step_ids)))).all():
            shown_by_step[str(sid)] = _columns(data) if isinstance(data, dict) else []
    told = 0
    for dash in dashboards:
        problems = []
        for q in dash["queries"]:
            problem = {"kind": kind, "entity": entity.title, "entity_id": str(entity.id), "query": q["query"],
                       "ref": q["ref"]}
            if shown_by_step.get(q["step_id"]):
                problem["shown"] = shown_by_step[q["step_id"]]
            if reason:
                problem["reason"] = reason
            if issues:
                problem["issues"] = issues
            if failure:
                problem["failure"] = failure[:300]
            if kind == FAILS:
                # Its last success: a later one means it was fixed (and a
                # break after that is a new one, not this one again).
                problem["since"] = _last_success(entity)
            if deleted:
                # Gone for good: its definition travels with the notice, so
                # the Fix request can rebuild it or find an equivalent.
                problem["sql"] = getattr(entity, "code", "") or ""
                problem["columns"] = columns
            elif kind in (FAILS, UNAVAILABLE):
                # Its code as it is now. Broken: the error alone can mislead
                # (a table misspelled reads as "not enabled"). Unpublished or
                # sent for approval: the agent cannot read a saved query that
                # is not published, so it could only guess it from its rows.
                problem["sql"] = getattr(entity, "code", "") or ""
                if kind == UNAVAILABLE:
                    problem["columns"] = columns
            if problem not in problems:
                problems.append(problem)
        artifact = artifacts.get(dash["id"])
        if artifact is None:
            continue
        for uid in dict.fromkeys([dash["owner_id"], dash["published_by"]]):
            if not uid or uid == actor_id:
                continue
            person = await db.get(User, uid)
            level = await access_level(db, artifact, person) if person is not None else None
            if level is None:
                continue
            entry = {"id": dash["id"], "title": dash["title"], "link": dash["link"],
                     "can_fix": level == ACCESS_EDIT, "status": status, "problems": problems,
                     "added": {}, "added_tables": [], "agent": None, **change}
            group_key = f"dashboard_entity:{dash['id']}"
            latest = (await db.execute(select(Notification.dismissed_at, Notification.subject_json).where(
                Notification.organization_id == organization_id, Notification.user_id == uid,
                Notification.group_key == group_key, Notification.deleted_at.is_(None),
            ).order_by(Notification.created_at.desc()).limit(1))).first()
            last = (latest.subject_json or {}) if latest is not None else {}
            # A broken query run again as is fails the same way: the person
            # was told already, read or dismissed.
            said = _own_problems(_entry_of(last.get("dashboards"), dash["id"]), str(entity.id))
            if kind == FAILS and said and sorted(map(repr, said)) == sorted(map(repr, problems)):
                continue
            previous = {}
            dedup = True
            if latest is not None:
                if latest.dismissed_at is not None:
                    dedup = False  # a later change is a new notice
                else:
                    previous = last
            old = _entry_of(previous.get("dashboards"), dash["id"])
            still_open = await _still_open(db, (old or {}).get("problems") or []) if old else None
            entry = _keep_other_queries(entry, previous.get("dashboards"), str(entity.id), still_open)
            # Worded after the worst problem left on it, naming every saved query.
            this_variant = entry.pop("variant", None) or variant
            entities = list(dict.fromkeys(p.get("entity") or "" for p in entry["problems"] if p.get("entity")))
            if len(entities) > 1:
                # Several saved queries: one sentence cannot say what happened
                # to each (the details do), only whether the refresh will fail.
                this_variant = "entity_several_fail" if entry["status"] == "will_fail" else "entity_several"
            entries = _merge(previous.get("dashboards"), [entry])
            name = dash["title"] or "Dashboard"
            await inbox_service.notify_users(
                db, organization_id=organization_id, user_ids=[uid], source=SOURCE_DASHBOARD,
                type="dashboard_entity_changed",
                title=f'"{name}" reads a saved query that changed',
                body=f'The saved query "{", ".join(entities) or entity.title}" that this dashboard reads changed.',
                severity="warning", link=dash["link"], actor_user_id=actor_id,
                subject={"kind": "dashboard_entity", "dashboards": entries, "dashboards_hidden": 0,
                         "i18n": {"dashboard": name, "entity": ", ".join(entities) or entity.title or "",
                                  "title_variant": this_variant, "variant": this_variant}},
                group_key=group_key, dedup=dedup,
            )
            told += 1
    return told


def _names_column(code: str, column: str) -> bool:
    """Whether ``code`` names ``column``: as a quoted name (df["x"], "x" in a
    list, a SQL string) or as an attribute or bare word (df.x, SELECT x).
    Case-insensitive, whole words only, so `n` does not match inside `return`."""
    import re

    return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(column) + r"(?![A-Za-z0-9_])", code or "",
                          flags=re.IGNORECASE))


def _issue_columns(issues: list | None) -> set[str]:
    return {str(i["column"]) for i in issues or [] if isinstance(i, dict) and i.get("column")}


async def dashboards_using_columns(db, dashboards: list[dict], issues: list | None) -> list[dict]:
    """Of the dashboards that read a saved query whose result changed shape,
    those a reader would see it in, without running anything: a query of the
    dashboard uses a column the change touched when that column is in the
    query's last stored result (the reader sees it), or its code names it (it
    filters, sorts or computes by it). A dashboard that uses none of the
    touched columns is left out, with the queries that do not; a change that
    names no column (it should not happen) leaves every dashboard in."""
    from app.services.dashboard_type_check import _columns

    columns = _issue_columns(issues)
    if not columns or not dashboards:
        return dashboards
    step_ids = list({q["step_id"] for d in dashboards for q in d["queries"]})
    steps = {str(sid): (code or "", data) for sid, code, data in (await db.execute(
        select(Step.id, Step.code, Step.data).where(Step.id.in_(step_ids)))).all()}
    kept = []
    for dash in dashboards:
        queries = []
        for q in dash["queries"]:
            code, data = steps.get(q["step_id"], ("", None))
            shown = {c.lower() for c in _columns(data if isinstance(data, dict) else {})}
            if any(c.lower() in shown or _names_column(code, c) for c in columns):
                queries.append(q)
        if queries:
            kept.append({**dash, "queries": queries})
    return kept
