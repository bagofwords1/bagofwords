"""Custom decisions: who may define them and which ones a run asks.

The organization's decisions (``harness_id`` NULL) are edited with
``manage_settings`` and apply to every conversation. A harness's own are
edited by whoever may edit that harness. A harness may also change what an
organization decision does for its conversations (off, or another action),
unless the organization locked that decision. The rules a run follows are in
app/ai/custom_decisions.py.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.ai import custom_decisions as rules
from app.errors import AppError, ErrorCode
from app.models.harness import Harness, HarnessDecision
from app.schemas.harness_schema import (
    HarnessDecisionCreate, HarnessDecisionOverride, HarnessDecisions, HarnessDecisionSchema, HarnessDecisionUpdate,
)

logger = logging.getLogger(__name__)

ORG = "default"   # the id the routes use for the organization's own decisions


def _text(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value or None


class HarnessDecisionService:

    # ── reading ──────────────────────────────────────────────────────────

    async def _rows(self, db: AsyncSession, organization, harness_id: Optional[str]) -> List[HarnessDecision]:
        stmt = select(HarnessDecision).where(
            HarnessDecision.organization_id == str(organization.id), HarnessDecision.deleted_at.is_(None))
        stmt = stmt.where(HarnessDecision.harness_id.is_(None) if harness_id is None
                          else HarnessDecision.harness_id == str(harness_id))
        rows = (await db.execute(stmt.order_by(HarnessDecision.position, HarnessDecision.created_at))).scalars().all()
        return list(rows)

    async def _names(self, db: AsyncSession, organization, rows: List[HarnessDecision]) -> Dict[str, str]:
        """Display names of the models and agents these decisions name."""
        from app.models.data_source import DataSource
        from app.models.llm_model import LLMModel
        ids = {i for r in rows for i in (r.action_target_id, r.answered_by_model_id) if i}
        if not ids:
            return {}
        out: Dict[str, str] = {}
        for model, label in ((LLMModel, "name"), (DataSource, "name")):
            found = (await db.execute(select(model.id, getattr(model, label)).where(
                model.id.in_(ids), model.organization_id == str(organization.id)))).all()
            out.update({str(i): str(n or "") for i, n in found})
        return out

    async def _check_refs(self, db: AsyncSession, organization, action: str,
                          target_id: Optional[str], answered_by: Optional[str]) -> Optional[str]:
        """The target this action may store (None when it takes none). Raises
        when a named model or agent is not this organization's."""
        from app.models.data_source import DataSource
        from app.models.llm_model import LLMModel

        def bad(what: str):
            return AppError(ErrorCode.HARNESS_DECISION_TARGET_INVALID, f"Choose {what} from this organization.",
                            status_code=422, params={"what": what})

        async def exists(model, ident, *extra) -> bool:
            return (await db.execute(select(model.id).where(
                model.id == str(ident), model.organization_id == str(organization.id),
                model.deleted_at.is_(None), *extra))).first() is not None

        if answered_by and not await exists(LLMModel, answered_by, LLMModel.is_enabled.is_(True)):
            raise bad("a model")
        kind = rules.TARGET_KIND.get(action)
        if kind is None:
            return None
        if not target_id:
            raise bad("a model" if kind == "model" else "an agent")
        if kind == "model":
            # The run switches to it, so it has to be a chat model.
            if not await exists(LLMModel, target_id, LLMModel.is_enabled.is_(True), LLMModel.model_kind != "decision"):
                raise bad("a model")
        elif not await exists(DataSource, target_id):
            raise bad("an agent")
        return str(target_id)

    @staticmethod
    def _schema(row: HarnessDecision, overrides: Optional[Dict[str, str]] = None,
                names: Optional[Dict[str, str]] = None) -> HarnessDecisionSchema:
        names = names or {}
        org = row.harness_id is None
        override = None
        if org and overrides is not None and not row.is_locked:
            override = overrides.get(str(row.id)) if overrides.get(str(row.id)) in rules.OVERRIDES else None
        return HarnessDecisionSchema(
            id=str(row.id), source="organization" if org else "harness",
            question=row.question, yes_when=row.yes_when, when=row.when, sensitivity=row.sensitivity,
            action=row.action, note=row.note, reads_result=bool(row.reads_result),
            reads_instructions=bool(row.reads_instructions), is_locked=bool(row.is_locked and org),
            override=override, effective_action=override or row.action,
            target_id=row.action_target_id, target_name=names.get(str(row.action_target_id or "")),
            answered_by=row.answered_by_model_id, answered_by_name=names.get(str(row.answered_by_model_id or "")),
            show_in_conversation=(rules.default_show(row.action) if row.show_in_conversation is None
                                  else bool(row.show_in_conversation)),
            clean_kinds=rules.stored_kinds(row.action, row.clean_kinds),
        )

    async def _can_edit_org(self, db: AsyncSession, organization, user) -> bool:
        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
        return resolved.has_org_permission("manage_settings")

    async def _require_edit(self, db: AsyncSession, organization, user, harness: Optional[Harness]) -> None:
        """Organization decisions: organization admins. A harness's: whoever
        may edit the harness."""
        from app.services.harness_service import harness_service
        if harness is None:
            if not await self._can_edit_org(db, organization, user):
                raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN,
                                         "Only an organization admin can change the organization's decisions.")
            return
        await harness_service.require_manage(db, organization, user, harness)

    async def _harness(self, db: AsyncSession, organization, harness_id: str) -> Optional[Harness]:
        """None for the organization, else the harness (404 when unknown)."""
        from app.services.harness_service import harness_service
        if harness_id == ORG:
            return None
        return await harness_service.require(db, organization, harness_id)

    async def list(self, db: AsyncSession, organization, user, harness_id: str) -> HarnessDecisions:
        from app.services.harness_service import harness_service
        harness = await self._harness(db, organization, harness_id)
        if harness is None:
            own = await self._rows(db, organization, None)
            names = await self._names(db, organization, own)
            return HarnessDecisions(own=[self._schema(r, names=names) for r in own], limit=rules.MAX_DECISIONS,
                                    can_edit=await self._can_edit_org(db, organization, user))
        can_edit = await harness_service.can_manage(db, organization, user, harness)
        if not can_edit and not await harness_service.can_pick(db, organization, user, harness):
            raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN, "You cannot see this harness.")
        overrides = dict(harness.decision_overrides or {})
        own_rows = await self._rows(db, organization, str(harness.id))
        org_rows = await self._rows(db, organization, None)
        names = await self._names(db, organization, own_rows + org_rows)
        return HarnessDecisions(
            own=[self._schema(r, names=names) for r in own_rows],
            inherited=[self._schema(r, overrides, names) for r in org_rows],
            can_edit=can_edit, limit=rules.MAX_DECISIONS,
        )

    # ── writing ──────────────────────────────────────────────────────────

    async def build(self, db: AsyncSession, organization, harness: Optional[Harness],
                    data: HarnessDecisionCreate, position: int) -> HarnessDecision:
        """The checked row for a new decision. The caller has checked who may
        add it, and commits."""
        target = await self._check_refs(db, organization, data.action, data.target_id, data.answered_by)
        return HarnessDecision(
            action_target_id=target, answered_by_model_id=data.answered_by or None,
            show_in_conversation=data.show_in_conversation,
            clean_kinds=rules.stored_kinds(data.action, data.clean_kinds),
            organization_id=str(organization.id), harness_id=str(harness.id) if harness else None,
            question=data.question.strip(), yes_when=_text(data.yes_when), when=data.when,
            sensitivity=data.sensitivity, action=data.action, note=_text(data.note),
            reads_result=bool(data.reads_result and data.when == "step"),
            reads_instructions=bool(data.reads_instructions),
            is_locked=bool(data.is_locked and harness is None),
            position=position,
        )

    async def create(self, db: AsyncSession, organization, user, harness_id: str,
                     data: HarnessDecisionCreate) -> HarnessDecisionSchema:
        harness = await self._harness(db, organization, harness_id)
        await self._require_edit(db, organization, user, harness)
        existing = await self._rows(db, organization, str(harness.id) if harness else None)
        if len(existing) >= rules.MAX_DECISIONS:
            raise AppError(ErrorCode.HARNESS_DECISION_LIMIT,
                           f"At most {rules.MAX_DECISIONS} decisions can be set here.", status_code=422,
                           params={"limit": rules.MAX_DECISIONS})
        row = await self.build(db, organization, harness, data,
                               (max((r.position or 0) for r in existing) + 1) if existing else 0)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return self._schema(row, names=await self._names(db, organization, [row]))

    async def _require_row(self, db: AsyncSession, organization, decision_id: str) -> HarnessDecision:
        row = (await db.execute(select(HarnessDecision).where(
            HarnessDecision.id == str(decision_id), HarnessDecision.organization_id == str(organization.id),
            HarnessDecision.deleted_at.is_(None)))).scalar_one_or_none()
        if row is None:
            raise AppError.not_found(ErrorCode.HARNESS_DECISION_NOT_FOUND, "Decision not found.")
        return row

    async def _owner(self, db: AsyncSession, organization, row: HarnessDecision) -> Optional[Harness]:
        from app.services.harness_service import harness_service
        return None if row.harness_id is None else await harness_service.require(db, organization, row.harness_id)

    async def update(self, db: AsyncSession, organization, user, decision_id: str,
                     data: HarnessDecisionUpdate) -> HarnessDecisionSchema:
        row = await self._require_row(db, organization, decision_id)
        await self._require_edit(db, organization, user, await self._owner(db, organization, row))
        sent = data.model_dump(exclude_unset=True)
        for key in ("when", "sensitivity", "action", "reads_instructions", "reads_result"):
            if sent.get(key) is not None:
                setattr(row, key, sent[key])
        if sent.get("question"):
            row.question = sent["question"].strip()
        if "yes_when" in sent:
            row.yes_when = _text(sent["yes_when"])
        if "note" in sent:
            row.note = _text(sent["note"])
        if sent.get("is_locked") is not None:
            row.is_locked = bool(sent["is_locked"] and row.harness_id is None)
        if row.when != "step":
            row.reads_result = False   # there is no result to read before a turn
        if "answered_by" in sent:
            row.answered_by_model_id = sent["answered_by"] or None
        if "show_in_conversation" in sent:
            row.show_in_conversation = sent["show_in_conversation"]
        row.clean_kinds = rules.stored_kinds(row.action, sent.get("clean_kinds", row.clean_kinds))
        row.action_target_id = await self._check_refs(
            db, organization, row.action, sent.get("target_id", row.action_target_id), row.answered_by_model_id)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return self._schema(row, names=await self._names(db, organization, [row]))

    async def delete(self, db: AsyncSession, organization, user, decision_id: str) -> HarnessDecision:
        from datetime import datetime
        row = await self._require_row(db, organization, decision_id)
        await self._require_edit(db, organization, user, await self._owner(db, organization, row))
        row.deleted_at = datetime.utcnow()
        db.add(row)
        await db.commit()
        return row

    async def set_override(self, db: AsyncSession, organization, user, harness_id: str, decision_id: str,
                           data: HarnessDecisionOverride) -> HarnessDecisionSchema:
        """What one harness does with an organization decision. A locked
        decision cannot be changed by any harness."""
        from app.services.harness_service import harness_service
        harness = await harness_service.require(db, organization, harness_id)
        await harness_service.require_manage(db, organization, user, harness)
        row = await self._require_row(db, organization, decision_id)
        if row.harness_id is not None:
            raise AppError.not_found(ErrorCode.HARNESS_DECISION_NOT_FOUND, "Decision not found.")
        if row.is_locked:
            raise AppError(ErrorCode.HARNESS_DECISION_LOCKED,
                           "Your organization locked this decision; a harness cannot change it.", status_code=403)
        overrides = dict(harness.decision_overrides or {})
        if data.action is None or data.action == row.action:
            overrides.pop(str(row.id), None)
        else:
            overrides[str(row.id)] = data.action
        harness.decision_overrides = overrides
        flag_modified(harness, "decision_overrides")
        db.add(harness)
        await db.commit()
        return self._schema(row, overrides, await self._names(db, organization, [row]))

    async def delete_for_harness(self, db: AsyncSession, organization, harness: Harness) -> None:
        """A deleted harness takes its own decisions with it. No commit."""
        from datetime import datetime
        for row in await self._rows(db, organization, str(harness.id)):
            row.deleted_at = datetime.utcnow()
            db.add(row)

    # ── for a run ────────────────────────────────────────────────────────

    @staticmethod
    def _rule(row: HarnessDecision) -> rules.CustomDecision:
        return rules.CustomDecision(
            id=str(row.id), question=row.question or "", yes_when=row.yes_when or "",
            when=row.when if row.when in rules.WHENS else rules.WHENS[0],
            sensitivity=row.sensitivity, action=row.action if row.action in rules.ACTIONS else rules.ACTION_RECORD,
            note=row.note or "", reads_result=bool(row.reads_result),
            reads_instructions=bool(row.reads_instructions),
            source="organization" if row.harness_id is None else "harness",
            target_id=str(row.action_target_id or ""), answered_by=str(row.answered_by_model_id or ""),
            show=(rules.default_show(row.action) if row.show_in_conversation is None
                  else bool(row.show_in_conversation)),
            clean_kinds=tuple(rules.stored_kinds(row.action, row.clean_kinds) or ()),
        )

    async def for_run(self, db: AsyncSession, organization, harness_id: Optional[str]) -> List[rules.CustomDecision]:
        """The decisions a run with this harness asks. Never raises: a run
        whose decisions cannot be read asks none."""
        try:
            org_rows = await self._rows(db, organization, None)
            own_rows: List[HarnessDecision] = []
            overrides: Dict[str, str] = {}
            if harness_id:
                from app.services.harness_service import harness_service
                harness = await harness_service.get(db, organization, harness_id)
                if harness is not None:
                    own_rows = await self._rows(db, organization, str(harness.id))
                    overrides = dict(harness.decision_overrides or {})
            return rules.resolve(
                [self._rule(r) for r in org_rows], [self._rule(r) for r in own_rows],
                overrides, locked=[str(r.id) for r in org_rows if r.is_locked])
        except Exception:
            logger.warning("custom decisions: could not load; the run asks none", exc_info=True)
            return []


harness_decision_service = HarnessDecisionService()
