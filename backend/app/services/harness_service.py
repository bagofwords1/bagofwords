"""Harnesses: who may create, edit and pick one, and which one a run uses.

A harness (app/models/harness.py) is either global or attached to agents.

Permissions:
  create_harnesses   organization permission: make a harness. The creator gets
                     ``manage`` on it.
  manage_harnesses   organization permission: edit every harness and choose
                     the organization's default (implies create).
  manage / use       per-harness grants to a user or group (``harness`` in
                     core/permissions_registry). ``manage`` implies ``use``.

Attaching a harness to an agent changes how that agent runs for everyone, so
it needs ``manage`` on the agent as well.

Which harness a run uses, first match:
  0. in an app's chat, the harness the app's owner chose: nothing the viewer
     sends or stores changes it, and it needs no ``use`` from them;
  1. the one named on the message, then the one picked for the conversation,
     when this person may pick it and it fits the conversation's agents;
  2. the harness attached to the conversation's agents;
  3. the organization's default harness;
  4. none: the organization's AI settings as they are.

Steps 2 and 3 are not gated by ``use``: an agent's harness and the default are
how an admin configured the agent or the organization, and apply to whoever
runs there.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import harness as harness_rules
from app.errors import AppError, ErrorCode
from app.models.harness import Harness
from app.models.report_data_source_association import report_data_source_association
from app.schemas.harness_schema import (
    HarnessAccess, HarnessAgentRef, HarnessAvailable, HarnessCreate, HarnessGrant,
    HarnessOption, HarnessOrgDefault, HarnessOrgDefaultUpdate, HarnessPrincipal, HarnessSchema, HarnessUpdate,
)

logger = logging.getLogger(__name__)

RESOURCE = "harness"
USE = "use"
PRINCIPALS = ("user", "group", "role")
MANAGE = "manage"
CREATE_HARNESSES = "create_harnesses"
MANAGE_HARNESSES = "manage_harnesses"


def _scope(harness: Harness) -> str:
    return "agents" if list(harness.data_sources or []) else "global"


def _agent_ids(harness: Harness) -> List[str]:
    return [str(d.id) for d in (harness.data_sources or [])]


class HarnessService:

    # ── permissions ──────────────────────────────────────────────────────

    async def _resolved(self, db: AsyncSession, organization, user):
        from app.core.permission_resolver import resolve_permissions
        return await resolve_permissions(db, str(user.id), str(organization.id))

    async def can_create(self, db: AsyncSession, organization, user) -> bool:
        return (await self._resolved(db, organization, user)).has_org_permission(CREATE_HARNESSES)

    async def can_manage(self, db: AsyncSession, organization, user, harness: Harness) -> bool:
        resolved = await self._resolved(db, organization, user)
        return resolved.has_resource_permission(RESOURCE, str(harness.id), MANAGE)

    async def require_manage(self, db: AsyncSession, organization, user, harness: Harness) -> None:
        if not await self.can_manage(db, organization, user, harness):
            raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN, "You cannot edit this harness.")

    async def _accessible_agent_ids(self, db: AsyncSession, organization, user, agents: Iterable[Any]) -> set:
        from app.core.permission_resolver import user_can_access_data_source
        out = set()
        for ds in agents:
            try:
                if await user_can_access_data_source(db, str(user.id), str(organization.id), ds):
                    out.add(str(ds.id))
            except Exception:
                logger.debug("harness: agent access check failed for %s", getattr(ds, "id", None), exc_info=True)
        return out

    async def can_pick(self, db: AsyncSession, organization, user, harness: Harness) -> bool:
        """May this person choose the harness in the prompt box?"""
        if _scope(harness) == "global" and (harness.is_default or harness.is_public):
            return True
        resolved = await self._resolved(db, organization, user)
        if resolved.has_resource_permission(RESOURCE, str(harness.id), USE):
            return True
        # An agent's harness comes with the agent.
        if _scope(harness) == "agents":
            return bool(await self._accessible_agent_ids(db, organization, user, harness.data_sources))
        return False

    # ── reads ────────────────────────────────────────────────────────────

    async def _all(self, db: AsyncSession, organization) -> List[Harness]:
        rows = await db.execute(
            select(Harness)
            .where(Harness.organization_id == str(organization.id), Harness.deleted_at.is_(None))
            .order_by(Harness.is_default.desc(), func.lower(Harness.name), Harness.created_at)
        )
        return list(rows.scalars().unique().all())

    async def get(self, db: AsyncSession, organization, harness_id: Optional[str]) -> Optional[Harness]:
        if not harness_id:
            return None
        rows = await db.execute(
            select(Harness).where(
                Harness.id == str(harness_id),
                Harness.organization_id == str(organization.id),
                Harness.deleted_at.is_(None),
            )
        )
        return rows.scalars().unique().one_or_none()

    async def require(self, db: AsyncSession, organization, harness_id: str) -> Harness:
        harness = await self.get(db, organization, harness_id)
        if harness is None:
            raise AppError.not_found(ErrorCode.HARNESS_NOT_FOUND, "Harness not found.")
        return harness

    def to_schema(self, harness: Harness, *, can_manage: bool) -> HarnessSchema:
        return HarnessSchema(
            id=str(harness.id),
            name=harness.name,
            description=harness.description,
            config=harness_rules.effective_overrides(harness.config),
            scope=_scope(harness),
            agents=[HarnessAgentRef(id=str(d.id), name=str(d.name)) for d in (harness.data_sources or [])],
            is_default=bool(harness.is_default),
            is_public=bool(harness.is_public),
            owner_user_id=harness.owner_user_id,
            can_manage=can_manage,
            created_at=harness.created_at,
            updated_at=harness.updated_at,
        )

    async def list_manageable(self, db: AsyncSession, organization, user) -> List[HarnessSchema]:
        """The harnesses this person can edit: the Harnesses page."""
        resolved = await self._resolved(db, organization, user)
        return [
            self.to_schema(h, can_manage=True)
            for h in await self._all(db, organization)
            if resolved.has_resource_permission(RESOURCE, str(h.id), MANAGE)
        ]

    async def catalog(self, db: AsyncSession, organization) -> dict:
        settings = await organization.get_settings(db)
        return {"groups": list(harness_rules.GROUPS), "settings": harness_rules.describe_catalog(settings)}

    # ── writes ───────────────────────────────────────────────────────────

    async def _name_taken(self, db: AsyncSession, organization, name: str, except_id: Optional[str] = None) -> bool:
        stmt = select(Harness.id).where(
            Harness.organization_id == str(organization.id),
            Harness.deleted_at.is_(None),
            func.lower(Harness.name) == name.strip().lower(),
        )
        if except_id:
            stmt = stmt.where(Harness.id != str(except_id))
        return (await db.execute(stmt)).first() is not None

    def _clean_config(self, config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        try:
            return harness_rules.clean_config(config)
        except harness_rules.HarnessConfigError as exc:
            raise AppError(
                ErrorCode.HARNESS_CONFIG_INVALID, str(exc), status_code=422,
                params={"key": exc.key, "reason": exc.message},
            )

    async def _check_policy(self, db: AsyncSession, organization, resolved,
                            new: Dict[str, Any], old: Optional[Dict[str, Any]] = None) -> None:
        """What a harness may set, checked for the values this save changes:

        - a setting the organization locked cannot be changed by anyone;
        - a safety or limit setting may be tightened by whoever edits the
          harness, and loosened only by an organization admin.

        Values the harness already held are left alone, so someone can still
        save other edits to a harness an admin loosened earlier."""
        old = old or {}
        changed = {k: v for k, v in new.items() if k not in old or old[k] != v}
        if not changed:
            return
        base = await organization.get_settings(db)
        locked = harness_rules.locked_keys(base)
        admin = resolved.has_org_permission("manage_settings")
        for key, value in changed.items():
            setting = harness_rules.CATALOG[key]
            if key in locked:
                raise AppError(ErrorCode.HARNESS_SETTING_LOCKED,
                               f"{key}: is locked by your organization", status_code=422, params={"key": key})
            if setting.strict and not admin:
                feature = base.get_config(key) if base is not None else None
                if harness_rules.is_looser(setting, getattr(feature, "value", feature), value):
                    raise AppError(ErrorCode.HARNESS_SETTING_LOOSER,
                                   f"{key}: only an organization admin can make this less strict than the organization",
                                   status_code=422, params={"key": key})

    @staticmethod
    def _require_publish(resolved) -> None:
        """A public harness is offered to the whole organization: the same
        decision as the default, so the same permission."""
        if not resolved.has_org_permission(MANAGE_HARNESSES):
            raise AppError.forbidden(ErrorCode.HARNESS_PUBLISH_FORBIDDEN,
                                     "Only someone who manages all harnesses can offer one to everyone.")

    async def _load_agents(self, db: AsyncSession, organization, ids: Sequence[str]) -> list:
        from app.models.data_source import DataSource
        wanted = list(dict.fromkeys(str(i) for i in ids if i))
        if not wanted:
            return []
        rows = await db.execute(
            select(DataSource).where(
                DataSource.id.in_(wanted),
                DataSource.organization_id == str(organization.id),
                DataSource.deleted_at.is_(None),
            )
        )
        found = {str(d.id): d for d in rows.scalars().unique().all()}
        if len(found) != len(wanted):
            raise AppError(ErrorCode.HARNESS_AGENT_FORBIDDEN, "One of the agents does not exist.", status_code=404)
        return [found[i] for i in wanted]

    async def _require_agent_manage(self, db: AsyncSession, organization, user, agent_ids: Iterable[str]) -> None:
        """Attaching (or detaching) a harness changes how the agent runs for
        everyone who uses it: only someone who manages the agent may."""
        resolved = await self._resolved(db, organization, user)
        for agent_id in agent_ids:
            if not resolved.has_resource_permission("data_source", str(agent_id), "manage"):
                raise AppError.forbidden(
                    ErrorCode.HARNESS_AGENT_FORBIDDEN,
                    "You need to manage an agent to change its harness.",
                )

    async def _clear_other_defaults(self, db: AsyncSession, organization, keep_id: str) -> None:
        rows = await db.execute(
            select(Harness).where(
                Harness.organization_id == str(organization.id),
                Harness.deleted_at.is_(None),
                Harness.is_default.is_(True),
                Harness.id != str(keep_id),
            )
        )
        for other in rows.scalars().unique().all():
            other.is_default = False
            db.add(other)

    async def _grant_owner(self, db: AsyncSession, organization, harness: Harness, user) -> None:
        from app.core.permission_resolver import invalidate_rbac_memo
        from app.models.resource_grant import ResourceGrant
        db.add(ResourceGrant(
            organization_id=str(organization.id), resource_type=RESOURCE, resource_id=str(harness.id),
            principal_type="user", principal_id=str(user.id), permissions=[MANAGE],
        ))
        await db.flush()
        invalidate_rbac_memo(db, str(user.id), str(organization.id))

    async def create(self, db: AsyncSession, organization, user, data: HarnessCreate) -> Harness:
        resolved = await self._resolved(db, organization, user)
        if not resolved.has_org_permission(CREATE_HARNESSES):
            raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN, "You cannot create harnesses.")
        if await self._name_taken(db, organization, data.name):
            raise AppError(ErrorCode.HARNESS_NAME_TAKEN, "A harness with this name already exists.",
                           status_code=409, params={"name": data.name})
        agents = await self._load_agents(db, organization, data.data_source_ids)
        await self._require_agent_manage(db, organization, user, [str(a.id) for a in agents])
        if data.is_default:
            if agents:
                raise AppError(ErrorCode.HARNESS_DEFAULT_MUST_BE_GLOBAL,
                               "Only a global harness can be the default.", status_code=422)
            if not resolved.has_org_permission(MANAGE_HARNESSES):
                raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN,
                                         "Only someone who manages all harnesses can set the default.")
        config = self._clean_config(data.config)
        await self._check_policy(db, organization, resolved, config)
        if data.is_public and not agents:
            self._require_publish(resolved)
        harness = Harness(
            organization_id=str(organization.id),
            owner_user_id=str(user.id),
            name=data.name,
            description=(data.description or None),
            config=config,
            is_default=bool(data.is_default),
            # Public and default describe a global harness only.
            is_public=bool(data.is_public) and not agents,
        )
        harness.data_sources = agents
        db.add(harness)
        await db.flush()
        from app.services.harness_decision_service import harness_decision_service
        for position, decision in enumerate(data.decisions):
            db.add(await harness_decision_service.build(db, organization, harness, decision, position))
        if harness.is_default:
            await self._clear_other_defaults(db, organization, harness.id)
        await self._grant_owner(db, organization, harness, user)
        await db.commit()
        return await self.require(db, organization, harness.id)

    async def update(self, db: AsyncSession, organization, user, harness: Harness, data: HarnessUpdate) -> Harness:
        await self.require_manage(db, organization, user, harness)
        resolved = await self._resolved(db, organization, user)
        fields = data.model_dump(exclude_unset=True)

        if "name" in fields and fields["name"] is not None:
            name = fields["name"].strip()
            if not name:
                raise AppError(ErrorCode.HARNESS_CONFIG_INVALID, "name: is required", status_code=422,
                               params={"key": "name", "reason": "is required"})
            if await self._name_taken(db, organization, name, except_id=harness.id):
                raise AppError(ErrorCode.HARNESS_NAME_TAKEN, "A harness with this name already exists.",
                               status_code=409, params={"name": name})
            harness.name = name
        if "description" in fields:
            harness.description = (fields["description"] or None)
        if "config" in fields and fields["config"] is not None:
            config = self._clean_config(fields["config"])
            await self._check_policy(db, organization, resolved, config, dict(harness.config or {}))
            harness.config = config

        if "data_source_ids" in fields and fields["data_source_ids"] is not None:
            before = set(_agent_ids(harness))
            agents = await self._load_agents(db, organization, fields["data_source_ids"])
            after = {str(a.id) for a in agents}
            # Both directions change an agent's behaviour.
            await self._require_agent_manage(db, organization, user, before ^ after)
            harness.data_sources = agents

        scoped_to_agents = bool(harness.data_sources)
        if "is_public" in fields and fields["is_public"] is not None:
            want_public = bool(fields["is_public"]) and not scoped_to_agents
            if want_public and not harness.is_public:
                self._require_publish(resolved)
            harness.is_public = want_public
        if "is_default" in fields and fields["is_default"] is not None:
            want_default = bool(fields["is_default"])
            if want_default != bool(harness.is_default):
                if not resolved.has_org_permission(MANAGE_HARNESSES):
                    raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN,
                                             "Only someone who manages all harnesses can set the default.")
                harness.is_default = want_default
        if scoped_to_agents:
            if harness.is_default:
                raise AppError(ErrorCode.HARNESS_DEFAULT_MUST_BE_GLOBAL,
                               "Only a global harness can be the default.", status_code=422)
            harness.is_public = False

        db.add(harness)
        await db.flush()
        if harness.is_default:
            await self._clear_other_defaults(db, organization, harness.id)
        await db.commit()
        return await self.require(db, organization, harness.id)

    async def delete(self, db: AsyncSession, organization, user, harness: Harness) -> None:
        from datetime import datetime
        from sqlalchemy import delete as sa_delete
        from app.models.resource_grant import ResourceGrant
        await self.require_manage(db, organization, user, harness)
        if harness.data_sources:
            await self._require_agent_manage(db, organization, user, _agent_ids(harness))
        harness.data_sources = []
        harness.is_default = False
        harness.deleted_at = datetime.utcnow()
        db.add(harness)
        from app.services.harness_decision_service import harness_decision_service
        await harness_decision_service.delete_for_harness(db, organization, harness)
        from app.services.judge_question_service import judge_question_service
        await judge_question_service.delete_for_harness(db, organization, harness)
        # The unique constraint on grants covers deleted rows, so remove them.
        await db.execute(sa_delete(ResourceGrant).where(
            ResourceGrant.resource_type == RESOURCE, ResourceGrant.resource_id == str(harness.id)))
        # Conversations that picked it go back to Automatic.
        from sqlalchemy import update as sa_update
        from app.models.report import Report
        await db.execute(sa_update(Report).where(
            Report.organization_id == str(organization.id), Report.harness_id == str(harness.id),
        ).values(harness_id=None).execution_options(synchronize_session=False))
        await db.commit()

    # ── access (who may pick or edit one harness) ────────────────────────

    async def get_access(self, db: AsyncSession, organization, harness: Harness) -> HarnessAccess:
        from app.models.group import Group
        from app.models.resource_grant import ResourceGrant
        from app.models.user import User
        rows = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.organization_id == str(organization.id),
                ResourceGrant.resource_type == RESOURCE,
                ResourceGrant.resource_id == str(harness.id),
                ResourceGrant.deleted_at.is_(None),
                ResourceGrant.principal_type.in_(PRINCIPALS),
            )
        )
        grants = list(rows.scalars().all())
        user_ids = [g.principal_id for g in grants if g.principal_type == "user"]
        group_ids = [g.principal_id for g in grants if g.principal_type == "group"]
        names: Dict[tuple, str] = {}
        if user_ids:
            for uid, name, email in (await db.execute(
                    select(User.id, User.name, User.email).where(User.id.in_(user_ids)))).all():
                names[("user", str(uid))] = name or email
        if group_ids:
            for gid, name in (await db.execute(
                    select(Group.id, Group.name).where(Group.id.in_(group_ids)))).all():
                names[("group", str(gid))] = name
        role_ids = [g.principal_id for g in grants if g.principal_type == "role"]
        if role_ids:
            from app.models.role import Role
            for rid, name in (await db.execute(select(Role.id, Role.name).where(Role.id.in_(role_ids)))).all():
                names[("role", str(rid))] = name
        out = [
            HarnessGrant(
                principal_type=g.principal_type, principal_id=str(g.principal_id),
                permission=MANAGE if MANAGE in (g.permissions or []) else USE,
                name=names.get((g.principal_type, str(g.principal_id))),
            )
            for g in grants if (g.permissions or [])
        ]
        out.sort(key=lambda g: (g.permission != MANAGE, g.principal_type, (g.name or "").lower()))
        return HarnessAccess(is_public=bool(harness.is_public), grants=out)

    async def access_candidates(self, db: AsyncSession, organization) -> List[HarnessPrincipal]:
        """The organization's people and groups, for the share picker. Only a
        harness's managers read this (the route checks), so a harness owner
        can share it without holding ``view_members``."""
        from app.models.group import Group
        from app.models.membership import Membership
        from app.models.user import User
        org_id = str(organization.id)
        out: List[HarnessPrincipal] = []
        users = await db.execute(
            select(User.id, User.name, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.organization_id == org_id, Membership.deleted_at.is_(None))
        )
        for uid, name, email in users.all():
            out.append(HarnessPrincipal(principal_type="user", principal_id=str(uid), name=name or email or str(uid)))
        groups = await db.execute(
            select(Group.id, Group.name).where(Group.organization_id == org_id, Group.deleted_at.is_(None)))
        for gid, name in groups.all():
            out.append(HarnessPrincipal(principal_type="group", principal_id=str(gid), name=name or str(gid)))
        from sqlalchemy import or_
        from app.models.role import Role
        roles = await db.execute(
            select(Role.id, Role.name).where(
                or_(Role.organization_id == org_id, Role.organization_id.is_(None)), Role.deleted_at.is_(None)))
        for rid, name in roles.all():
            out.append(HarnessPrincipal(principal_type="role", principal_id=str(rid), name=name or str(rid)))
        order = {"role": 0, "group": 1, "user": 2}
        out.sort(key=lambda p: (order[p.principal_type], p.name.lower()))
        return out

    async def set_access(self, db: AsyncSession, organization, user, harness: Harness,
                         grants: Sequence[HarnessGrant]) -> HarnessAccess:
        """Replace who may pick or edit the harness. The owner keeps ``manage``:
        a harness nobody can edit could not be fixed or deleted."""
        from app.core.permission_resolver import invalidate_rbac_memo
        from app.models.resource_grant import ResourceGrant
        from app.services.rbac_service import principals_in_org
        await self.require_manage(db, organization, user, harness)

        wanted: Dict[tuple, str] = {}
        for g in grants:
            wanted[(g.principal_type, str(g.principal_id))] = g.permission
        for principal_type in PRINCIPALS:
            ids = [pid for (ptype, pid) in wanted if ptype == principal_type]
            if ids and set(ids) - await principals_in_org(db, str(organization.id), principal_type, ids):
                raise AppError(ErrorCode.HARNESS_CONFIG_INVALID,
                               "A person or group is not in this organization.", status_code=404,
                               params={"key": "grants", "reason": "unknown person or group"})
        if harness.owner_user_id:
            wanted[("user", str(harness.owner_user_id))] = MANAGE

        rows = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.resource_type == RESOURCE,
                ResourceGrant.resource_id == str(harness.id),
                ResourceGrant.principal_type.in_(PRINCIPALS),
            )
        )
        existing = {(g.principal_type, str(g.principal_id)): g for g in rows.scalars().all()}
        touched_users = set()
        for key, grant in existing.items():
            if key not in wanted:
                await db.delete(grant)
                if key[0] == "user":
                    touched_users.add(key[1])
        for key, permission in wanted.items():
            grant = existing.get(key)
            if grant is None:
                db.add(ResourceGrant(
                    organization_id=str(organization.id), resource_type=RESOURCE, resource_id=str(harness.id),
                    principal_type=key[0], principal_id=key[1], permissions=[permission],
                ))
            elif grant.deleted_at is not None or list(grant.permissions or []) != [permission]:
                grant.deleted_at = None
                grant.permissions = [permission]
                db.add(grant)
            else:
                continue
            if key[0] == "user":
                touched_users.add(key[1])
        await db.commit()
        for uid in touched_users:
            invalidate_rbac_memo(db, uid, str(organization.id))
        return await self.get_access(db, organization, harness)

    # ── which harness a conversation uses ────────────────────────────────

    @staticmethod
    async def _report_agent_ids(db: AsyncSession, report) -> List[str]:
        """The ids of the agents selected on this conversation. A streamed
        turn loads its report without relationships, and an async session
        cannot load one on access, so the ids are then read directly. An
        error is the caller's to log: "no agents" would silently drop the
        agents' harness and its checks."""
        if report is None:
            return []
        if "data_sources" not in inspect(report).unloaded:
            return [str(d.id) for d in report.data_sources]
        link = report_data_source_association
        rows = await db.execute(select(link.c.data_source_id).where(link.c.report_id == str(report.id)))
        return [str(i) for i in rows.scalars().all()]

    @staticmethod
    def _fits(harness: Harness, agent_ids: Sequence[str]) -> bool:
        """A global harness fits any conversation. An agent harness fits a
        conversation that uses one of its agents, or one with no agents
        selected (every agent the person can use is then in scope)."""
        attached = set(_agent_ids(harness))
        if not attached:
            return True
        return not agent_ids or bool(attached & set(agent_ids))

    @staticmethod
    def _agent_harness(harnesses: Sequence[Harness], agent_ids: Sequence[str]) -> Optional[Harness]:
        """The harness attached to the conversation's selected agents: the one
        covering the most of them, the oldest on a tie. None when no agent is
        selected: there is then no single agent to speak for the run."""
        wanted = set(agent_ids)
        if not wanted:
            return None
        best, best_key = None, None
        for h in harnesses:
            overlap = len(wanted & set(_agent_ids(h)))
            if not overlap:
                continue
            key = (-overlap, h.created_at or 0, str(h.id))
            if best_key is None or key < best_key:
                best, best_key = h, key
        return best

    async def automatic(self, db: AsyncSession, organization, agent_ids: Sequence[str]) -> Optional[Harness]:
        """What runs when nobody picked a harness: the agents' harness, else
        the organization's default."""
        harnesses = await self._all(db, organization)
        agent_harness = self._agent_harness([h for h in harnesses if _agent_ids(h)], agent_ids)
        if agent_harness is not None:
            return agent_harness
        return next((h for h in harnesses if h.is_default and not _agent_ids(h)), None)

    async def _app_harness(self, db: AsyncSession, organization, thread) -> Optional[Harness]:
        """The harness of the app a viewer's chat thread belongs to; None for
        Automatic, or when the chosen one was deleted. Read on every turn, so
        an owner's change applies to the next message."""
        from app.models.artifact import Artifact
        from app.models.report import Report
        app = None
        if thread.source_artifact_id:
            app = await db.get(Artifact, str(thread.source_artifact_id))
        elif thread.forked_from_id:   # the bubble on a conversation's old /r link
            from app.services.conversation_dashboard import dashboard_of
            source = await db.get(Report, str(thread.forked_from_id))
            app = await dashboard_of(db, source) if source is not None else None
        harness_id = getattr(app, "chat_harness_id", None)
        harness = await self.get(db, organization, harness_id)
        if harness_id and harness is None:
            logger.warning("harness: app %s names a deleted harness; its chat runs with Automatic", app.id)
        return harness

    async def app_count(self, db: AsyncSession, organization, harness_id: str) -> int:
        """How many apps' chats run with this harness."""
        from app.models.artifact import Artifact
        return int((await db.execute(select(func.count()).select_from(Artifact).where(
            Artifact.organization_id == str(organization.id), Artifact.chat_harness_id == str(harness_id),
            Artifact.deleted_at.is_(None)))).scalar() or 0)

    async def resolve_for_run(self, db: AsyncSession, organization, user, report,
                              requested_id: Optional[str] = None) -> Optional[Harness]:
        """The harness one turn runs with. Never raises: a harness that was
        deleted, lost its access or no longer fits is skipped, as a stale
        model id is."""
        try:
            agent_ids = await self._report_agent_ids(db, report)
            if getattr(report, "report_type", None) == "artifact_chat":
                # The app's owner decides. The thread belongs to the viewer, so
                # neither the message nor the thread's own choice is read.
                return (await self._app_harness(db, organization, report)
                        or await self.automatic(db, organization, agent_ids))
            for candidate_id in (requested_id, getattr(report, "harness_id", None)):
                harness = await self.get(db, organization, candidate_id)
                if harness is None or not self._fits(harness, agent_ids):
                    continue
                if user is None or await self.can_pick(db, organization, user, harness):
                    return harness
            return await self.automatic(db, organization, agent_ids)
        except Exception:
            logger.warning("harness: resolution failed; running without a harness", exc_info=True)
            return None

    async def require_pickable(self, db: AsyncSession, organization, user, harness_id: str,
                               agent_ids: Sequence[str]) -> Harness:
        """For an explicit choice (saving it on a conversation): refuse what
        this person could not run with, instead of silently ignoring it."""
        harness = await self.get(db, organization, harness_id)
        if harness is None:
            raise AppError.not_found(ErrorCode.HARNESS_NOT_FOUND, "Harness not found.")
        if not self._fits(harness, agent_ids) or not await self.can_pick(db, organization, user, harness):
            raise AppError.forbidden(ErrorCode.HARNESS_NOT_AVAILABLE,
                                     "This harness is not available for this conversation.")
        return harness

    @staticmethod
    def _option(harness: Harness, can_manage: bool = False) -> HarnessOption:
        return HarnessOption(id=str(harness.id), name=harness.name, description=harness.description,
                             scope=_scope(harness), is_default=bool(harness.is_default), can_manage=can_manage)

    async def available(self, db: AsyncSession, organization, user,
                        agent_ids: Sequence[str]) -> HarnessAvailable:
        """The prompt box's list for a conversation with these agents."""
        harnesses = await self._all(db, organization)
        items = []
        resolved = await self._resolved(db, organization, user)
        for h in harnesses:
            if self._fits(h, agent_ids) and await self.can_pick(db, organization, user, h):
                items.append(self._option(h, resolved.has_resource_permission(RESOURCE, str(h.id), MANAGE)))
        automatic = await self.automatic(db, organization, agent_ids)
        # Named only to someone who could run with it: the harness of an agent
        # the caller cannot use is not theirs to learn about.
        if automatic is not None and not await self.can_pick(db, organization, user, automatic):
            automatic = None
        return HarnessAvailable(items=items, automatic=self._option(automatic) if automatic else None,
                                can_create=resolved.has_org_permission(CREATE_HARNESSES))

    # ── at run time ──────────────────────────────────────────────────────

    async def _floors(self, db: AsyncSession, organization, report, winner: Optional[Harness]) -> Dict[str, Any]:
        """The strictest safety and limit values of the *other* harnesses that
        apply to this conversation: those attached to its agents. One harness
        decides a run's behaviour, but an agent's guardrails hold whichever
        harness that is. Never raises."""
        try:
            agent_ids = set(await self._report_agent_ids(db, report))
            if not agent_ids:
                return {}
            others = [h for h in await self._all(db, organization)
                      if (winner is None or str(h.id) != str(winner.id)) and agent_ids & set(_agent_ids(h))]
            return harness_rules.strictest(h.config for h in others)
        except Exception:
            logger.warning("harness: could not read the agents' harnesses", exc_info=True)
            return {}

    async def settings_for(self, db: AsyncSession, organization, base_settings, harness_id: Optional[str],
                           report=None):
        """The settings object an agent run is given: the organization's, seen
        through the harness when there is one. Never raises."""
        if not harness_id:
            return base_settings
        try:
            harness = await self.get(db, organization, harness_id)
        except Exception:
            logger.warning("harness: could not load %s; using the organization's settings", harness_id, exc_info=True)
            return base_settings
        if harness is None:
            return base_settings
        return harness_rules.HarnessSettings(
            base_settings, harness_id=str(harness.id), harness_name=harness.name, config=harness.config,
            floors=await self._floors(db, organization, report, harness))

    async def rate_limits_for(self, db: AsyncSession, organization, harness: Optional[Harness],
                              report=None) -> Optional[Dict[str, int]]:
        """``{window: limit}`` for the prompt this harness is about to run:
        its own limits, never under the conversation's agents' harnesses, and
        none for a window the organization locked. None when it sets none."""
        if harness is None:
            return None
        try:
            base = await organization.get_settings(db)
            view = harness_rules.HarnessSettings(
                base, harness_id=str(harness.id), harness_name=harness.name, config=harness.config,
                floors=await self._floors(db, organization, report, harness))
            return harness_rules.rate_limit_overrides(view.overrides) or None
        except Exception:
            logger.warning("harness: could not read rate limits; using the organization's", exc_info=True)
            return None

    # ── the organization default ─────────────────────────────────────────

    async def org_default(self, db: AsyncSession, organization, user) -> HarnessOrgDefault:
        """The base every harness starts from: the organization's AI settings
        for the settings a harness governs, and which of them are locked."""
        base = await organization.get_settings(db)
        resolved = await self._resolved(db, organization, user)
        return HarnessOrgDefault(
            groups=list(harness_rules.GROUPS), settings=harness_rules.describe_catalog(base),
            locked=sorted(harness_rules.locked_keys(base)),
            can_edit=resolved.has_org_permission("manage_settings"),
        )

    async def update_org_default(self, db: AsyncSession, organization, user,
                                 data: HarnessOrgDefaultUpdate) -> HarnessOrgDefault:
        """Change the organization's values and locks. Organization admins
        only (the route checks ``manage_settings``): these are the
        organization's AI settings, stored where they always were."""
        from app.schemas.organization_settings_schema import OrganizationSettingsUpdate
        from app.services.organization_settings_service import OrganizationSettingsService
        config = self._clean_config(data.config)
        update: Dict[str, Any] = {key: {"value": value} for key, value in config.items()}
        if data.locked is not None:
            unknown = [k for k in data.locked if k not in harness_rules.CATALOG]
            if unknown:
                raise AppError(ErrorCode.HARNESS_CONFIG_INVALID,
                               f"{unknown[0]}: is not a setting a harness can change", status_code=422,
                               params={"key": unknown[0], "reason": "is not a setting a harness can change"})
            update[harness_rules.LOCKS_KEY] = {"value": sorted(set(data.locked))}
        if update:
            await OrganizationSettingsService().update_settings(
                db, organization, user, OrganizationSettingsUpdate(config=update))
        return await self.org_default(db, organization, user)


harness_service = HarnessService()
