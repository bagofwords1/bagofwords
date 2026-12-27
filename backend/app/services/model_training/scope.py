"""Resolve explicit training sources once and runtime assignments against the live hierarchy."""

from fastapi import HTTPException
from sqlalchemy import select

from app.core.permission_resolver import resolve_permissions
from app.models.data_source import DataSource
from app.models.folder import Folder
from app.models.report import report_folder_ids
from app.services.connected_application_service import agent_ceiling

TRAIN = "train_models"
MANAGE = "manage_models"


def permits(rights, ids, permission):
    return bool(ids) and all(rights.has_resource_permission("data_source", agent, permission) for agent in ids)


async def tree(db, org):
    return {
        f.id: f
        for f in (
            await db.scalars(select(Folder).where(Folder.organization_id == org.id, Folder.deleted_at.is_(None)))
        ).all()
    }


def ancestors(folders, fid):
    seen = set()
    while fid in folders and fid not in seen:
        seen.add(fid)
        folder = folders[fid]
        yield folder
        fid = folder.parent_id if folder.inherits_access else None


async def expand(db, org, user, folder_ids, permission):
    """Stop at private boundaries. Reject a partially authorized branch instead of silently narrowing it."""
    if not folder_ids:
        return set()
    rights = await resolve_permissions(db, user.id, org.id)
    folders = await tree(db, org)
    roots = set(folder_ids)
    if not roots <= folders.keys() or not all(
        rights.has_resource_permission("folder", fid, permission) for fid in roots
    ):
        raise HTTPException(403, "Folder unavailable")
    branch = [fid for fid in folders if any(f.id in roots for f in ancestors(folders, fid))]
    agents = set(
        await db.scalars(
            select(DataSource.id).where(
                DataSource.organization_id == org.id,
                DataSource.folder_id.in_(branch),
                DataSource.inherits_folder_access.is_(True),
                DataSource.deleted_at.is_(None),
            )
        )
    )
    ceiling = await agent_ceiling(db, org.id)
    if not permits(rights, agents, permission) or (ceiling is not None and not agents <= set(ceiling)):
        raise HTTPException(403, "Select a nonempty folder with access to every included agent")
    return agents


async def selected_agents(db, report):
    """Only use the persisted roster when there is no focus and no live folder.
    Never substitute an auto-discovered roster for the user's selection.
    """
    from app.models.report_data_source_association import report_data_source_association as attached

    focus = report.focused_data_source_ids
    if focus is not None or report_folder_ids(report):
        return set(focus or [])
    return set(await db.scalars(select(attached.c.data_source_id).where(attached.c.report_id == report.id)))


async def includes(db, org, user, report, ids, permission):
    focused = await selected_agents(db, report)
    if set(ids) <= focused:
        return True
    return set(ids) <= focused | await expand(db, org, user, report_folder_ids(report), permission)


async def sources(db, org, user, report, spec):
    from app.services.model_training.service import authorize

    selected = set(spec.agent_ids)
    folders = sorted(set(spec.folder_ids))
    focused = await selected_agents(db, report)
    roots = report_folder_ids(report)
    if not folders and not selected:
        folders = sorted(set(roots))
        selected = focused
    members = await expand(db, org, user, folders, TRAIN)
    agents = selected | members
    await authorize(db, org, user, agents, TRAIN)
    # A folder selected in the composer is explicit consent for its full scope.
    allowed = focused | (members if set(roots) == set(folders) else await expand(db, org, user, roots, TRAIN))
    if not agents <= allowed:
        raise HTTPException(422, "Focus the training conversation on the selected agents first")
    return sorted(agents), folders


def assignment(agent, folders):
    if agent.active_llm_model_id:
        return agent.active_llm_model_id, None
    if agent.inherits_folder_access:
        for folder in ancestors(folders, agent.folder_id):
            if folder.active_llm_model_id:
                return folder.active_llm_model_id, folder
    return None, None


async def can_use_sources(db, org_id, user_id, model, *, cache=None):
    """A model grant never gives access to agents whose data contributed to the weights."""
    from app.ai.tools.implementations.agent_focus_common import accessible_agents
    from app.models.organization import Organization
    from app.models.user import User

    config = getattr(model, "config", None) or {}
    if not isinstance(config, dict) or "training_agent_ids" not in config:
        return True
    if not user_id or model.organization_id != org_id:
        return False
    ids = set(config["training_agent_ids"])
    if cache is not None and (org_id, user_id) in cache:
        return bool(ids) and ids <= cache[org_id, user_id]
    org = await db.get(Organization, org_id)
    user = await db.get(User, user_id)
    from app.services.model_training import access
    if not user or not org or not access.enabled(org.settings):
        return False
    visible = {a.id for a in await accessible_agents(db, org, user)}
    if cache is not None:
        cache[org_id, user_id] = visible
    return bool(ids) and ids <= visible


async def may_test(db, org, user, model, agents):
    """People who train or manage a scoped model may pin it in a chat that uses only its training agents.
    Everyone else reaches it through its assignment.
    """
    ids = set((getattr(model, "config", None) or {}).get("training_agent_ids") or [])
    agents = set(map(str, agents))
    if not user or model.organization_id != org.id or not agents or not agents <= ids:
        return False
    rights = await resolve_permissions(db, user.id, org.id)
    return any(permits(rights, ids, grant) for grant in (TRAIN, MANAGE)) and await can_use_sources(
        db, org.id, user.id, model
    )


async def report_agents(db, report):
    """Every agent a chat can reach, whatever its current focus."""
    from app.models.report_data_source_association import report_data_source_association as attached

    rows = await db.scalars(select(attached.c.data_source_id).where(attached.c.report_id == report.id))
    return set(rows) | set(report.focused_data_source_ids or [])


async def recent_runs(db, org, user, report):
    """Rediscover the user's drafts after a turn, even after tool summaries have been compressed."""
    from app.models.model_training import ModelTrainingRun as Run

    if not user or not report or not org:
        return []
    rows = (
        await db.execute(
            select(Run.id, Run.status, Run.name, Run.agent_ids, Run.recipe)
            .where(
                Run.organization_id == org.id,
                Run.report_id == report.id,
                Run.created_by == user.id,
                Run.deleted_at.is_(None),
            )
            .order_by(Run.created_at.desc())
            .limit(8)
        )
    ).all()
    if not rows:
        return []
    rights = await resolve_permissions(db, user.id, org.id)
    ceiling = await agent_ceiling(db, org.id)
    return [
        dict(run_id=r.id, status=r.status, name=r.name, base_model=r.recipe.get("base_model"))
        for r in rows
        if (ceiling is None or set(r.agent_ids) <= set(ceiling))
        and any(permits(rights, r.agent_ids, perm) for perm in (TRAIN, MANAGE))
    ]
