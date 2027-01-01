"""ReviewService — the admin Review feed.

Items are scoped to an agent (``data_source_id``) or global (null). Visibility is
derived from manage-permission on the agent (full admins see everything). State
is shared: anyone with access reads/dismisses/resolves. Dedup is by
(org, agent, type, group_key) over ACTIVE items — repeats bump ``group_count``.

Resolution actions: ``train_in_chat`` (the frontend opens a training-mode
conversation on the agent, prefilled from ``training_context``), ``run_eval``
(the agent's eval suite, in the background), plus ``dismiss``. Instruction suggestions are reviewed inline in the explorer (the
feed just deep-links), and auto-resolve when the pending change clears.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import select, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.review_item import (
    ReviewItem,
    ACTIVE_STATUSES, SEVERITY_RANK,
    STATUS_OPEN, STATUS_IN_PROGRESS, STATUS_RESOLVED, STATUS_DISMISSED, STATUS_SNOOZED,
    SEVERITY_INFO, DISPOSITION_NOTIFY,
    TYPE_INSTRUCTION_SUGGESTION, TYPE_SCHEMA_CHANGED, TYPE_SLOW_QUERY,
    TYPE_ANSWER_PROBLEM, TYPE_LOW_CONFIDENCE, TYPE_QUERY_ERROR,
)
from app.models.notification import (
    RESOLUTION_RESOLVED, RESOLUTION_DISMISSED,
    HANDLED_MARKED, HANDLED_SUGGESTION_REVIEWED, HANDLED_TRAINING_PASSED,
    HANDLED_EVAL_PASSED, HANDLED_CONDITION_CLEARED,
)
from app.core.permission_resolver import get_ds_ids_with_permission

logger = logging.getLogger(__name__)

# Examples fetched for a training-mode prompt, and the max length of each text.
TRAINING_CONTEXT_EXAMPLES = 5
TRAINING_CONTEXT_CHARS = 300


# Per-type action menu. Each action: id, label, kind, primary?, optional capability.
# `kind` drives the backend dispatch; `nav` actions are handled by the frontend.
def actions_for(item: ReviewItem) -> List[Dict[str, Any]]:
    t = item.type
    menu: List[Dict[str, Any]] = []
    # Improving the agent happens in a training-mode conversation the admin
    # opens and sends themselves (``train_in_chat`` is frontend navigation with
    # a prefilled prompt built from ``training_context``); ``run_eval`` stays as
    # the eval-suite check for agents that have one.
    train = {"id": "train_in_chat", "label": "Improve in training mode", "kind": "nav"}
    if t == TYPE_INSTRUCTION_SUGGESTION:
        menu = [
            {"id": "review", "label": "Review", "kind": "nav", "primary": True},
            {"id": "run_eval", "label": "Run eval", "kind": "run_eval"},
        ]
    elif t in (TYPE_SCHEMA_CHANGED, TYPE_ANSWER_PROBLEM, TYPE_LOW_CONFIDENCE, TYPE_QUERY_ERROR):
        menu = [dict(train), {"id": "run_eval", "label": "Run eval", "kind": "run_eval"}]
    elif t == TYPE_SLOW_QUERY:
        menu = [dict(train)]
    # Dismiss is always available.
    menu.append({"id": "dismiss", "label": "Dismiss", "kind": "dismiss"})
    return menu


def review_feed_link(item) -> str:
    """The item itself, opened in the Review feed (agent-scoped or global)."""
    if item.data_source_id:
        return f"/agents/{item.data_source_id}/review/{item.id}"
    return f"/agents/review/{item.id}"


def review_link_for(item) -> str:
    """Where a review notification takes the admin: the place they act on it.

    The agent overview (``/agents/<id>``) is never the answer — it has nothing
    about the change. A type without a dedicated surface (or a global item that
    isn't tied to one) opens the item in the Review feed.
    """
    ds_id = str(item.data_source_id) if item.data_source_id else None
    subject = item.subject_json or {}
    t = item.type
    if t == TYPE_INSTRUCTION_SUGGESTION and subject.get("instruction_id"):
        return f"/agents/instructions/{subject['instruction_id']}"
    if ds_id:
        if t == TYPE_SCHEMA_CHANGED:
            return f"/agents/{ds_id}/tables"
        if t == TYPE_SLOW_QUERY:
            return f"/agents/{ds_id}/queries"
        if t == TYPE_LOW_CONFIDENCE:
            return f"/agents/{ds_id}/evals"
    return review_feed_link(item)


def handled_info(item, *, by_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """How a closed item was handled, for the "Handled · …" line. None while open."""
    if item.status not in (STATUS_RESOLVED, STATUS_DISMISSED):
        return None
    res = item.resolution_json if isinstance(item.resolution_json, dict) else {}
    how = res.get("how") or (HANDLED_MARKED if item.status == STATUS_DISMISSED else None)
    by = res.get("by") or (item.dismissed_by_user_id if item.status == STATUS_DISMISSED else item.resolved_by_user_id)
    at = res.get("at") or (item.updated_at.isoformat() if item.updated_at else None)
    return {"how": how, "by_user_id": str(by) if by else None, "by_name": by_name, "at": at}


def to_dict(item: ReviewItem, *, agent_has_evals: Optional[bool] = None, by_name: Optional[str] = None) -> Dict[str, Any]:
    return {
        "id": str(item.id),
        "type": item.type,
        "severity": item.severity,
        "status": item.status,
        "disposition": item.disposition,
        "title": item.title,
        "why": item.why,
        "subject": item.subject_json or {},
        "group_count": item.group_count,
        "agent_id": str(item.data_source_id) if item.data_source_id else None,
        # Whether the item's agent has any active eval to run/train against —
        # drives whether run_eval is offered. None = N/A (global).
        "agent_has_evals": agent_has_evals,
        "resolution": item.resolution_json,
        # Handled = resolved or dismissed: how, by whom, when (see handled_info).
        "handled": handled_info(item, by_name=by_name),
        "spawned": item.spawned_json or [],
        "source_run_id": item.source_run_id,
        "build_id": item.build_id,
        "read": item.read_at is not None,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "last_seen_at": (item.last_seen_at or item.created_at).isoformat() if (item.last_seen_at or item.created_at) else None,
        "actions": actions_for(item),
    }


async def _agents_with_active_evals(db: AsyncSession, organization_id: str) -> tuple[bool, set[str]]:
    """(any_auto_eval, {agent_id, …}) over active eval cases in the org. An
    Auto/empty-scope case applies to *every* agent (like a global instruction),
    so it's tracked separately."""
    from app.models.eval import TestCase, TestSuite, TEST_CASE_STATUS_ACTIVE
    rows = (await db.execute(
        select(TestCase.data_source_ids_json)
        .join(TestSuite, TestSuite.id == TestCase.suite_id)
        .where(and_(
            TestSuite.organization_id == str(organization_id),
            TestCase.deleted_at.is_(None),
            TestCase.status == TEST_CASE_STATUS_ACTIVE,
        ))
    )).all()
    any_auto = False
    agents: set[str] = set()
    for (ds_ids_json,) in rows:
        ds_list = ds_ids_json or []
        if isinstance(ds_list, list) and len(ds_list) > 0:
            for x in ds_list:
                agents.add(str(x))
        else:
            any_auto = True
    return any_auto, agents


class ReviewService:
    # ---- producer ----------------------------------------------------------
    async def emit(
        self,
        db: AsyncSession,
        *,
        organization_id: str,
        type: str,
        title: str,
        data_source_id: Optional[str] = None,
        severity: str = SEVERITY_INFO,
        why: Optional[str] = None,
        subject: Optional[dict] = None,
        group_key: Optional[str] = None,
        source_run_id: Optional[str] = None,
        build_id: Optional[str] = None,
        caused_by_id: Optional[str] = None,
        disposition: str = DISPOSITION_NOTIFY,
        occurrences: Optional[int] = None,
        respect_dismissal: bool = False,
        resurface_after_hours: Optional[int] = None,
    ) -> Optional[ReviewItem]:
        """Create or bump a review item. At most one ACTIVE item per
        (org, agent, type, group_key) — repeats bump group_count + last_seen.

        ``occurrences`` lets a sweep SET the absolute count (recomputed over a
        window) instead of incrementing by one.

        ``respect_dismissal`` makes a prior dismissal stick: if the dedup slot
        has no active item but a recent DISMISSED one, don't resurrect it (so a
        re-scan/cron doesn't immediately re-create what a human just cleared).
        ``resurface_after_hours`` lets it come back after that long (None =
        suppress until the condition's group_key changes). Returns ``None`` when
        emission is suppressed by a dismissal."""
        now = datetime.utcnow()
        if group_key:
            existing = (
                await db.execute(
                    select(ReviewItem).where(and_(
                        ReviewItem.organization_id == organization_id,
                        ReviewItem.data_source_id == data_source_id,
                        ReviewItem.type == type,
                        ReviewItem.group_key == group_key,
                        ReviewItem.status.in_(list(ACTIVE_STATUSES)),
                        ReviewItem.deleted_at.is_(None),
                    )).limit(1)
                )
            ).scalar_one_or_none()
            if existing is None and respect_dismissal:
                dismissed = (
                    await db.execute(
                        select(ReviewItem).where(and_(
                            ReviewItem.organization_id == organization_id,
                            ReviewItem.data_source_id == data_source_id,
                            ReviewItem.type == type,
                            ReviewItem.group_key == group_key,
                            ReviewItem.status == STATUS_DISMISSED,
                            ReviewItem.deleted_at.is_(None),
                        )).order_by(ReviewItem.updated_at.desc()).limit(1)
                    )
                ).scalar_one_or_none()
                if dismissed is not None:
                    if resurface_after_hours is None:
                        return None
                    last = dismissed.updated_at or dismissed.last_seen_at or dismissed.created_at
                    if last is not None and last >= now - timedelta(hours=resurface_after_hours):
                        return None
            if existing is not None:
                existing.group_count = occurrences if occurrences is not None else (existing.group_count or 1) + 1
                existing.last_seen_at = now
                existing.title = title         # keep title/why fresh
                existing.why = why
                if subject is not None:
                    # keep subject fresh too — it carries the i18n params the
                    # inbox re-renders from (e.g. the low-confidence count),
                    # which must track the refreshed title/why
                    existing.subject_json = subject
                if SEVERITY_RANK.get(severity, 9) < SEVERITY_RANK.get(existing.severity, 9):
                    existing.severity = severity   # escalate, never downgrade
                # a snoozed item that recurs stays snoozed until its timer; an
                # open/in_progress one just ticks up.
                await db.commit()
                await db.refresh(existing)
                await self._fanout_notification(db, existing)
                return existing

        item = ReviewItem(
            organization_id=organization_id,
            data_source_id=data_source_id,
            type=type,
            severity=severity,
            status=STATUS_OPEN,
            disposition=disposition,
            title=title,
            why=why,
            subject_json=subject or {},
            group_key=group_key,
            group_count=occurrences if occurrences is not None else 1,
            source_run_id=source_run_id,
            build_id=build_id,
            caused_by_id=caused_by_id,
            last_seen_at=now,
        )
        db.add(item)
        await db.commit()
        await db.refresh(item)
        await self._fanout_notification(db, item)
        return item

    async def _fanout_notification(self, db, item) -> None:
        """Deliver a per-user notification for a freshly created/bumped item.

        ``ReviewItem`` is the internal dedup/state ledger; the *surface* is the
        per-user inbox. Recipients are the item's agent managers (or full admins
        for a global item) — the same audience the review feed used. Non-fatal:
        a delivery failure must never break emission.
        """
        if item is None or item.disposition != DISPOSITION_NOTIFY:
            return
        try:
            from app.services.inbox_service import inbox_service
            ds_id = str(item.data_source_id) if item.data_source_id else None
            agent_name = None
            if ds_id:
                from app.models.data_source import DataSource
                ds = await db.get(DataSource, ds_id)
                agent_name = getattr(ds, "name", None)
            # The producer's detail (schema diff + history, instruction id,
            # thresholds, i18n params…) travels with the notification so the
            # inbox can show it and re-render the text in the viewer's locale.
            # The routing keys below always win over a producer key of the
            # same name.
            subject = {k: v for k, v in (item.subject_json or {}).items() if k != "kind"}
            subject.update({
                "kind": "review_item",
                "review_item_id": str(item.id),
                "review_type": item.type,
                "data_source_id": ds_id,
                "agent_name": agent_name,
                "review_link": review_feed_link(item),
            })
            await inbox_service.notify_agent_managers(
                db,
                organization_id=str(item.organization_id),
                data_source_id=ds_id,
                type=item.type,
                title=item.title,
                body=item.why,
                severity=item.severity,
                link=review_link_for(item),
                subject=subject,
                group_key=item.group_key,
                source_id=str(item.id),
                # A schema change is a new event each time (the item only bumps
                # while open), so a recipient's ✕ on the previous change must not
                # hide the next one; recurring conditions keep a week's quiet.
                resurface_after_hours=0 if item.type == TYPE_SCHEMA_CHANGED else 24 * 7,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("review: notification fan-out failed: %s", e)

    async def resolve_open_for(
        self, db: AsyncSession, *, organization_id: str, type: str,
        data_source_id: Optional[str], group_key: str, verified: bool = True,
    ) -> int:
        """Auto-resolve active items matching (type, agent, group_key) — used when
        a producer re-verifies the underlying condition has cleared."""
        rows = (await db.execute(
            select(ReviewItem).where(and_(
                ReviewItem.organization_id == organization_id,
                ReviewItem.data_source_id == data_source_id,
                ReviewItem.type == type,
                ReviewItem.group_key == group_key,
                ReviewItem.status.in_(list(ACTIVE_STATUSES)),
                ReviewItem.deleted_at.is_(None),
            ))
        )).scalars().all()
        now = datetime.utcnow()
        for it in rows:
            it.status = STATUS_RESOLVED
            it.resolution_json = {**(it.resolution_json or {}), "how": HANDLED_CONDITION_CLEARED, "by": None, "at": now.isoformat()}
            if verified:
                it.verified_at = now
        if rows:
            await self._sync_notifications(db, rows, RESOLUTION_RESOLVED, how=HANDLED_CONDITION_CLEARED)
            await db.commit()
        return len(rows)

    async def _sync_notifications(self, db, items, resolution: str, *,
                                  how: Optional[str] = None, by_user_id: Optional[str] = None) -> None:
        """Mirror a closed item onto every recipient's notification (matched by
        ``source_id``) so the bell stops counting what the team already handled.
        Joins the caller's transaction; never raises (a sync failure must not
        undo the resolution itself)."""
        try:
            from app.services.inbox_service import inbox_service
            # A savepoint: if the sync fails, only its own writes roll back and
            # the caller's session stays usable for the resolution's commit.
            async with db.begin_nested():
                await inbox_service.resolve_for_sources(db, [str(i.id) for i in items], resolution,
                                                        how=how, by_user_id=by_user_id)
        except Exception as e:  # noqa: BLE001
            logger.exception("review: notification resolution sync failed: %s", e)

    async def resolve_for_instruction(self, db: AsyncSession, *, organization_id: str, instruction_id: str,
                                      how: str = HANDLED_SUGGESTION_REVIEWED,
                                      by_user_id: Optional[str] = None) -> int:
        """Auto-resolve any active instruction_suggestion items for an instruction
        (across all agents) — called when the admin has handled the change
        (accepted/rejected) so the item doesn't linger."""
        from app.models.review_item import TYPE_INSTRUCTION_SUGGESTION
        rows = (await db.execute(
            select(ReviewItem).where(and_(
                ReviewItem.organization_id == organization_id,
                ReviewItem.type == TYPE_INSTRUCTION_SUGGESTION,
                ReviewItem.group_key == f"instr:{instruction_id}",
                ReviewItem.status.in_(list(ACTIVE_STATUSES)),
                ReviewItem.deleted_at.is_(None),
            ))
        )).scalars().all()
        now = datetime.utcnow()
        for it in rows:
            it.status = STATUS_RESOLVED
            it.verified_at = now
            it.resolved_by_user_id = str(by_user_id) if by_user_id else it.resolved_by_user_id
            it.resolution_json = {**(it.resolution_json or {}), "how": how, "by": str(by_user_id) if by_user_id else None, "at": now.isoformat()}
        if rows:
            await self._sync_notifications(db, rows, RESOLUTION_RESOLVED, how=how, by_user_id=by_user_id)
            await db.commit()
        return len(rows)

    # ---- visibility --------------------------------------------------------
    async def _visible(self, db, organization, user) -> tuple[bool, list[str]]:
        return await get_ds_ids_with_permission(
            db, str(user.id), str(organization.id), "manage"
        )

    async def list_items(
        self, db: AsyncSession, organization, user, *,
        agent_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        statuses: Optional[List[str]] = None,
        types: Optional[List[str]] = None,
        severities: Optional[List[str]] = None,
        search: Optional[str] = None,
        limit: int = 200,
    ) -> Dict[str, Any]:
        is_admin, ds_ids = await self._visible(db, organization, user)
        if not is_admin and not ds_ids:
            return {"items": [], "total": 0, "unread": 0}

        clauses = [
            ReviewItem.organization_id == str(organization.id),
            ReviewItem.deleted_at.is_(None),
        ]
        # Visibility: full admins see all (incl. global). Others see only agents
        # they manage (no global items).
        if not is_admin:
            clauses.append(ReviewItem.data_source_id.in_(ds_ids))
        if folder_id:
            from app.services.folder_service import visible_branch
            from app.models.data_source import DataSource
            branch = await visible_branch(db, organization.id, user.id, folder_id)
            clauses.append(ReviewItem.data_source_id.in_(select(DataSource.id).where(
                DataSource.organization_id == organization.id, DataSource.folder_id.in_(branch))))
        if agent_id:
            if not is_admin and agent_id not in ds_ids:
                return {"items": [], "total": 0, "unread": 0}
            clauses.append(ReviewItem.data_source_id == agent_id)
        clauses.append(ReviewItem.status.in_(statuses or [STATUS_OPEN, STATUS_IN_PROGRESS, STATUS_SNOOZED]))
        if types:
            clauses.append(ReviewItem.type.in_(types))
        if severities:
            clauses.append(ReviewItem.severity.in_(severities))
        if search:
            like = f"%{search}%"
            clauses.append(or_(ReviewItem.title.ilike(like), ReviewItem.why.ilike(like)))

        rows = (await db.execute(
            select(ReviewItem).where(and_(*clauses)).limit(limit)
        )).scalars().all()
        # Sort by severity then recency (in Python — small N). Guard a null
        # timestamp: datetime.min.timestamp() raises on Linux and would 500 the
        # feed, so treat a missing time as the epoch instead.
        def _ts(dt):
            return dt.timestamp() if dt else 0.0
        rows.sort(key=lambda r: (
            SEVERITY_RANK.get(r.severity, 9),
            -_ts(r.last_seen_at or r.created_at),
        ))
        unread = sum(1 for r in rows if r.read_at is None and r.status in (STATUS_OPEN, STATUS_IN_PROGRESS))
        # Gate run_eval on whether the agent actually has evals.
        any_auto, agents_with_evals = await _agents_with_active_evals(db, str(organization.id))

        def _has_evals(r: ReviewItem) -> Optional[bool]:
            if r.data_source_id is None:
                return None  # global item — eval actions don't apply
            return any_auto or str(r.data_source_id) in agents_with_evals

        # Names of whoever handled the closed items (one query for the page).
        closer_ids = {str(x) for r in rows for x in [(handled_info(r) or {}).get("by_user_id")] if x}
        names: Dict[str, str] = {}
        if closer_ids:
            from app.models.user import User
            for u in (await db.execute(select(User).where(User.id.in_(closer_ids)))).scalars():
                names[str(u.id)] = u.name or u.email
        def _by_name(r):
            uid = (handled_info(r) or {}).get("by_user_id")
            return names.get(uid) if uid else None

        return {
            "items": [to_dict(r, agent_has_evals=_has_evals(r), by_name=_by_name(r)) for r in rows],
            "total": len(rows), "unread": unread,
        }

    async def count_open(self, db, organization, user) -> Dict[str, int]:
        res = await self.list_items(db, organization, user)
        return {"open": res["total"], "unread": res["unread"]}

    async def _get_visible_item(self, db, organization, user, item_id) -> Optional[ReviewItem]:
        item = (await db.execute(
            select(ReviewItem).where(and_(
                ReviewItem.id == item_id,
                ReviewItem.organization_id == str(organization.id),
                ReviewItem.deleted_at.is_(None),
            ))
        )).scalar_one_or_none()
        if item is None:
            return None
        is_admin, ds_ids = await self._visible(db, organization, user)
        if is_admin:
            return item
        if item.data_source_id and str(item.data_source_id) in ds_ids:
            return item
        return None  # global items + unmanaged agents: hidden from non-admins

    # ---- triage ------------------------------------------------------------
    async def mark_read(self, db, organization, user, item_id, read: bool = True) -> Optional[ReviewItem]:
        item = await self._get_visible_item(db, organization, user, item_id)
        if item is None:
            return None
        item.read_at = datetime.utcnow() if read else None
        item.read_by_user_id = str(user.id) if read else None
        await db.commit(); await db.refresh(item)
        return item

    async def mark_all_read(self, db, organization, user, agent_id: Optional[str] = None, folder_id=None) -> int:
        res = await self.list_items(db, organization, user, agent_id=agent_id, folder_id=folder_id)
        ids = [i["id"] for i in res["items"] if not i["read"]]
        n = 0
        for iid in ids:
            if await self.mark_read(db, organization, user, iid, True):
                n += 1
        return n

    async def dismiss(self, db, organization, user, item_id) -> Optional[ReviewItem]:
        item = await self._get_visible_item(db, organization, user, item_id)
        if item is None:
            return None
        item.status = STATUS_DISMISSED
        item.dismissed_by_user_id = str(user.id)
        # Merged, so a prior run's record (action, ref, outcome) is kept.
        item.resolution_json = {**(item.resolution_json or {}), "how": HANDLED_MARKED, "by": str(user.id), "at": datetime.utcnow().isoformat()}
        # The Review feed is a shared team queue: once someone marks the item as
        # handled, the other managers' notifications show it as handled too.
        await self._sync_notifications(db, [item], RESOLUTION_DISMISSED, how=HANDLED_MARKED, by_user_id=str(user.id))
        await db.commit(); await db.refresh(item)
        return item

    async def training_context(self, db, organization, user, item_id) -> Optional[Dict[str, Any]]:
        """Concrete examples behind an item, for the training-mode prompt the
        frontend prefills: the low-scored questions, the slow queries, the
        failed queries. Read on demand (chat text is encrypted at rest, so it is
        never copied into the item), limited to the item's window and agent."""
        item = await self._get_visible_item(db, organization, user, item_id)
        if item is None:
            return None
        out: Dict[str, Any] = {"agent_id": str(item.data_source_id) if item.data_source_id else None,
                               "type": item.type, "examples": []}
        if not item.data_source_id or item.type not in (TYPE_ANSWER_PROBLEM, TYPE_LOW_CONFIDENCE, TYPE_SLOW_QUERY,
                                                         TYPE_QUERY_ERROR):
            return out
        from app.models.completion import Completion
        from app.models.agent_execution import AgentExecution
        from app.models.tool_execution import ToolExecution
        from app.models.report_data_source_association import report_data_source_association as assoc
        from app.services.review_producers import DEFAULT_WINDOW_HOURS, SLOW_QUERY_MS, QUERY_TOOLS
        ds_id = str(item.data_source_id)
        # The producer's window, ending at the item's latest occurrence (an item
        # opened last month still shows last month's examples).
        until = item.last_seen_at or item.updated_at or datetime.utcnow()
        since = until - timedelta(hours=DEFAULT_WINDOW_HOURS)
        limit = TRAINING_CONTEXT_EXAMPLES

        # Examples are other people's conversations. Show only the ones the
        # caller could already open in Monitoring: the same rule as a console
        # trace (every agent behind the report is one they manage, or a folder
        # they can read; org admins see all).
        from fastapi import HTTPException
        from app.core.console_access import resolve_console_scope
        try:
            scope = await resolve_console_scope(db, organization, user)
        except HTTPException:
            return out
        visible: Dict[str, bool] = {}

        from app.services import private_content

        async def _can_see(report_id) -> bool:
            rid = str(report_id)
            if rid not in visible:
                try:
                    await scope.assert_report_visible(db, rid)
                    # Examples quote the question and the error: not from a
                    # conversation that used someone else's private connection.
                    visible[rid] = not await private_content.report_has_hidden(db, rid, str(user.id))
                except HTTPException:
                    visible[rid] = False
            return visible[rid]

        def _text(v) -> str:
            if isinstance(v, dict):
                v = v.get("content") or v.get("text") or ""
            return " ".join(str(v or "").split())[:TRAINING_CONTEXT_CHARS]

        async def _questions(completions) -> Dict[str, str]:
            """The user's question behind each completion, in at most one extra
            query: a user (head) completion carries it in its own prompt, an
            assistant completion in its parent's."""
            out_q: Dict[str, str] = {}
            need_parent: Dict[str, str] = {}
            for c in completions:
                q = _text(c.prompt) if (c.role or "") == "user" else ""
                if q:
                    out_q[str(c.id)] = q
                elif c.parent_id:
                    need_parent[str(c.id)] = str(c.parent_id)
            if need_parent:
                parents = {str(p.id): p for p in (await db.execute(
                    select(Completion).where(Completion.id.in_(set(need_parent.values())))
                )).scalars().all()}
                for cid, pid in need_parent.items():
                    if pid in parents:
                        out_q[cid] = _text(parents[pid].prompt)
            return out_q

        examples: List[Dict[str, Any]] = []
        seen: set = set()
        if item.type == TYPE_ANSWER_PROBLEM:
            from app.core.decision_visibility import may_see_decision_detail
            from app.services.review_producers import confirmed_problem_runs
            subject = item.subject_json or {}
            key = str(subject.get("check_key") or "")
            pairs = [(c, run) for c, run in (await db.execute(
                confirmed_problem_runs(ds_id, key, since, until + timedelta(minutes=5))
                .order_by(AgentExecution.created_at.desc()).limit(limit * 4)
            )).all() if run.report_id and await _can_see(run.report_id)]
            # An organization's own question, and the explanations that give it
            # away, are for the people who write them.
            explained = True
            if key.startswith("custom:") and pairs:
                explained = await may_see_decision_detail(db, user, organization)
                if explained:
                    out["check"] = pairs[0][0].question
            replies = (await db.execute(select(Completion).where(
                Completion.id.in_({run.completion_id for _, run in pairs})))).scalars().all() if pairs else []
            asked = await _questions(replies)
            for c, run in pairs:
                q = asked.get(str(run.completion_id), "")
                if q and q not in seen:
                    seen.add(q)
                    examples.append({
                        "question": q,
                        **({"why": c.why, "quote": c.quote, "cause": c.cause, "fix": c.suggested_fix} if explained else {}),
                        "report_id": str(run.report_id), "completion_id": str(run.completion_id),
                    })
        elif item.type == TYPE_LOW_CONFIDENCE:
            rows = (await db.execute(
                select(Completion)
                .join(assoc, assoc.c.report_id == Completion.report_id)
                .where(and_(assoc.c.data_source_id == ds_id,
                            Completion.response_score.isnot(None), Completion.response_score < 3,
                            Completion.created_at >= since, Completion.created_at <= until + timedelta(minutes=5)))
                .order_by(Completion.created_at.desc()).limit(limit * 4)
            )).scalars().all()
            # The judge scores the head (user) completion, so the question is
            # its own prompt; a scored reply falls back to its parent.
            rows = [c for c in rows if await _can_see(c.report_id)]
            asked = await _questions(rows)
            for c in rows:
                q = asked.get(str(c.id), "")
                if q and q not in seen:
                    seen.add(q)
                    examples.append({"question": q, "score": c.response_score, "report_id": str(c.report_id)})
        else:
            conds = [assoc.c.data_source_id == ds_id, ToolExecution.tool_name.in_(QUERY_TOOLS),
                     ToolExecution.created_at >= since,
                     ToolExecution.created_at <= until + timedelta(minutes=5),
                     AgentExecution.is_eval_run.is_(False)]
            if item.type == TYPE_SLOW_QUERY:
                conds.append(ToolExecution.duration_ms > SLOW_QUERY_MS)
                order = ToolExecution.duration_ms.desc()
            else:
                # Finished with an error only: a run still in progress (or one
                # that never finished) has success=False too, but no failure.
                conds.append(ToolExecution.status == "error")
                order = ToolExecution.created_at.desc()
            rows = (await db.execute(
                select(ToolExecution, AgentExecution.report_id, AgentExecution.completion_id)
                .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
                .join(assoc, assoc.c.report_id == AgentExecution.report_id)
                .where(and_(*conds)).order_by(order).limit(limit * 4)
            )).all()
            rows = [r for r in rows if await _can_see(r[1])]
            # create_data carries the question in its arguments; run_query /
            # read_query only carry ids, so fall back to the turn's question.
            turn_ids = {str(r[2]) for r in rows if r[2]}
            turns = (await db.execute(select(Completion).where(Completion.id.in_(turn_ids)))).scalars().all() if turn_ids else []
            asked = await _questions(turns)
            for te, report_id, completion_id in rows:
                args = te.arguments_json or {}
                ex = {"question": _text(args.get("user_prompt") or args.get("title")) or asked.get(str(completion_id), ""),
                      "title": _text(args.get("title")), "report_id": str(report_id)}
                if item.type == TYPE_SLOW_QUERY:
                    ex["seconds"] = int((te.duration_ms or 0) // 1000)
                else:
                    ex["error"] = _text(te.error_message)
                key = (ex["question"], ex.get("error"))
                if (ex["question"] or ex.get("error")) and key not in seen:
                    seen.add(key)
                    examples.append(ex)
        # Repeats of one question say nothing new; keep distinct examples only.
        out["examples"] = examples[:limit]
        return out

    async def resolve(self, db, organization, user, item_id, action_id: str, params: Optional[dict] = None) -> Dict[str, Any]:
        item = await self._get_visible_item(db, organization, user, item_id)
        if item is None:
            return {"ok": False, "error": "not_found"}

        action = next((a for a in actions_for(item) if a["id"] == action_id), None)
        if action is None:
            return {"ok": False, "error": "unknown_action"}
        kind = action["kind"]

        if kind == "dismiss":
            await self.dismiss(db, organization, user, item_id)
            return {"ok": True, "status": STATUS_DISMISSED}

        if kind == "nav":
            # Frontend handles navigation (e.g. open the diff review). No-op here.
            return {"ok": True, "nav": True}

        if kind == "run_eval":
            if not item.data_source_id:
                return {"ok": False, "error": "no_agent"}
            # Pre-flight: with no active evals scoped to the agent the run is a
            # guaranteed no-op. Reject synchronously with a clear reason instead
            # of spinning up a run that resolves to "no_evals".
            from app.services.agent_reliability_service import AgentReliabilityService
            case_ids = await AgentReliabilityService().list_agent_eval_case_ids(
                db, str(organization.id), str(item.data_source_id)
            )
            if not case_ids:
                return {
                    "ok": False, "error": "no_evals",
                    "message": "No active evals are scoped to this agent. Add a test case before running an eval.",
                }
            # Fire the existing agent workflow (eval only, no training) in the
            # background, scoped to THIS agent only.
            spawned = list(item.spawned_json or [])
            spawned.append({"kind": kind, "status": "running", "started_at": datetime.utcnow().isoformat()})
            item.spawned_json = spawned
            item.status = STATUS_IN_PROGRESS
            item.read_at = item.read_at or datetime.utcnow()
            item.read_by_user_id = item.read_by_user_id or str(user.id)
            await db.commit()
            self._launch_workflow(
                organization_id=str(organization.id),
                data_source_id=str(item.data_source_id),
                item_id=str(item.id),
                kind=kind,
                train_override="off",
                user_id=str(user.id),
            )
            return {"ok": True, "status": STATUS_IN_PROGRESS, "spawned": kind}

        return {"ok": False, "error": "unsupported"}

    # ---- background workflow runner ---------------------------------------
    def _launch_workflow(self, *, organization_id, data_source_id, item_id, kind, train_override, user_id, brief=None):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("review: no running loop; cannot launch %s", kind)
            return
        asyncio.create_task(self._run_workflow(organization_id, data_source_id, item_id, kind, train_override, user_id, brief))

    async def _run_workflow(self, organization_id, data_source_id, item_id, kind, train_override, user_id, brief=None):
        from app.settings.database import create_async_session_factory
        from app.models.organization import Organization
        from app.models.data_source import DataSource
        from app.models.user import User
        from app.services.agent_reliability_service import AgentReliabilityService
        from app.models.agent_automation_run import TRIGGER_MANUAL
        factory = create_async_session_factory()
        outcome_status = "done"
        run_id = None
        try:
            async with factory() as db:
                org = await db.get(Organization, str(organization_id))
                ds = await db.get(DataSource, str(data_source_id))
                user = await db.get(User, str(user_id))
                if org and ds:
                    run = await AgentReliabilityService().run_automation(
                        db, org, ds, TRIGGER_MANUAL, user=user, train_override=train_override,
                        brief=brief, changed_hint=brief or f"manual {kind} from Review feed",
                    )
                    run_id = str(run.id) if run else None
                    outcome_status = getattr(run, "status", "done")
        except Exception as e:  # noqa: BLE001
            logger.exception("review workflow %s failed: %s", kind, e)
            outcome_status = "error"
        # Record the outcome back on the item (own fresh session).
        try:
            async with factory() as db:
                item = await db.get(ReviewItem, str(item_id))
                if item is not None:
                    # Rebuild with fresh dicts so the JSON column is marked dirty.
                    spawned = []
                    for s in (item.spawned_json or []):
                        s = dict(s)
                        if s.get("kind") == kind and s.get("status") == "running":
                            s["status"] = outcome_status
                            s["run_id"] = run_id
                            s["finished_at"] = datetime.utcnow().isoformat()
                        spawned.append(s)
                    item.spawned_json = spawned
                    item.source_run_id = run_id or item.source_run_id
                    how = HANDLED_TRAINING_PASSED if kind == "run_training" else HANDLED_EVAL_PASSED
                    item.resolution_json = {
                        "action": kind, "ref": run_id, "by": user_id,
                        "at": datetime.utcnow().isoformat(), "outcome": outcome_status,
                        "how": how if outcome_status in ("passed", "passed_pending") else None,
                    }
                    # Only a productive outcome resolves the item. A no-op or
                    # failure (no_evals / skipped / error / gave_up) reopens it so
                    # it stays actionable instead of showing a misleading green
                    # "Resolved". The loop's own outputs surface as their own items.
                    if outcome_status in ("passed", "passed_pending"):
                        item.status = STATUS_RESOLVED
                        item.resolved_by_user_id = user_id
                        await self._sync_notifications(db, [item], RESOLUTION_RESOLVED, how=how, by_user_id=user_id)
                    else:
                        item.status = STATUS_OPEN
                    await db.commit()
        except Exception as e:  # noqa: BLE001
            logger.exception("review workflow %s: failed to record outcome: %s", kind, e)


review_service = ReviewService()
