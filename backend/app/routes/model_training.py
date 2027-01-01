from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from app.models.data_source import DataSource
from app.models.folder import Folder
from app.models.llm_model import LLMModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.auth import current_user
from app.core.permission_resolver import resolve_permissions
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.models.llm_provider import LLMProvider
from app.models.model_training import ModelTrainingRun
from app.models.organization import Organization
from app.models.user import User
from app.schemas.query_params import PageOffset
from app.services.model_training import comparisons, scope, service, tinker
from app.services.model_training.schema import TinkerConnection, TrainingConnection

from app.services.dashboard_list import agent_details
from app.services.model_training import access, data


def require_training(organization: Organization = Depends(get_current_organization)):
    access.require(organization)


router = APIRouter(prefix="/model-training", tags=["model training"], dependencies=[Depends(require_training)])


@router.get("/connection")
@requires_permission("manage_llm")
async def connection(
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    provider = await db.scalar(
        select(LLMProvider).where(
            LLMProvider.organization_id == organization.id,
            LLMProvider.provider_type == "sagemaker",
            LLMProvider.deleted_at.is_(None),
        )
    )
    return {
        "configured": bool(provider and provider.api_key and provider.is_enabled),
        "config": provider.additional_config if provider else {},
    }


@router.put("/connection")
@requires_permission("manage_llm")
async def configure(
    body: TrainingConnection,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    provider = await db.scalar(
        select(LLMProvider).where(
            LLMProvider.organization_id == organization.id,
            LLMProvider.provider_type == "sagemaker",
            LLMProvider.deleted_at.is_(None),
        )
    )
    config = body.model_dump(exclude={"access_key_id", "secret_access_key", "session_token"})
    if provider is None:
        if not body.access_key_id:
            raise HTTPException(422, "Provide AWS credentials")
        provider = LLMProvider(
            organization_id=organization.id,
            name="AWS SageMaker",
            provider_type="sagemaker",
            is_enabled=True,
            use_preset_credentials=False,
        )
        db.add(provider)
    elif provider.additional_config != config:
        changed = {key for key, value in config.items() if provider.additional_config.get(key) != value}
        pinned = select(ModelTrainingRun.id).where(ModelTrainingRun.provider_id == provider.id)
        if changed & {"region", "bucket", "base_model", "revision"} and await db.scalar(pinned.limit(1)):
            raise HTTPException(409, "Training versions depend on this region, bucket and base checkpoint")
        if changed & {"endpoint", "base_component"} and await db.scalar(
            pinned.where(ModelTrainingRun.status.in_(["deploying", "ready", "retiring"])).limit(1)
        ):
            raise HTTPException(409, "Undeploy the active adapters before moving inference to another endpoint")
    if not provider.api_key and not body.access_key_id:
        raise HTTPException(422, "Provide AWS credentials")
    if body.access_key_id:
        provider.is_enabled = True
        secret = body.secret_access_key.get_secret_value()
        if body.session_token:
            secret = {"secret": secret, "token": body.session_token.get_secret_value()}
        provider.encrypt_credentials(body.access_key_id.get_secret_value(), secret)
    provider.additional_config = config
    await db.commit()
    return {"configured": True, "config": config}


@router.get("/runs")
async def runs(
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    from app.services.connected_application_service import agent_ceiling

    ceiling = await agent_ceiling(db, organization.id)
    perms = await resolve_permissions(db, current_user.id, organization.id)
    items = (
        await db.scalars(
            select(ModelTrainingRun)
            .options(defer(ModelTrainingRun.dataset), defer(ModelTrainingRun.decision_head))
            .where(ModelTrainingRun.organization_id == organization.id, ModelTrainingRun.deleted_at.is_(None))
            .order_by(ModelTrainingRun.created_at.desc())
        )
    ).all()
    agents = {
        a.id: a
        for a in await db.scalars(
            select(DataSource).where(DataSource.organization_id == organization.id, DataSource.deleted_at.is_(None))
        )
    }
    folders = await scope.tree(db, organization)
    parents = {
        a.id: [
            f.id
            for f in scope.ancestors(folders, a.folder_id)
            if any(perms.has_resource_permission("folder", f.id, key) for key in (scope.TRAIN, scope.MANAGE))
        ]
        for a in agents.values()
        if a.inherits_folder_access
    }
    general = set(
        await db.scalars(
            select(LLMModel.id).where(
                LLMModel.organization_id == organization.id,
                LLMModel.model_kind == "chat",
                LLMModel.deleted_at.is_(None),
            )
        )
    )
    details = await agent_details(db, agents)
    return [
        {
            **_describe(r, perms, current_user),
            "agents": [details[a] for a in r.agent_ids],
            "folder_ids": sorted({fid for a in r.agent_ids for fid in parents.get(a, [])}),
            "active_agents": [
                a for a in r.agent_ids if r.output_model_id and agents[a].active_llm_model_id == r.output_model_id
            ],
            "folders": [
                {
                    "id": fid,
                    "name": folders[fid].name,
                    "active": bool(r.output_model_id and folders[fid].active_llm_model_id == r.output_model_id),
                    "can_manage": perms.has_resource_permission("folder", fid, scope.MANAGE),
                }
                for fid in r.recipe.get("folder_ids", [])
                if fid in folders
                and any(
                    perms.has_resource_permission("folder", fid, key) for key in ("view", scope.TRAIN, scope.MANAGE)
                )
            ],
            "general": r.output_model_id in general,
        }
        for r in items
        if set(r.agent_ids) <= agents.keys()
        and (ceiling is None or set(r.agent_ids).issubset(ceiling))
        and any(scope.permits(perms, r.agent_ids, grant) for grant in (scope.TRAIN, scope.MANAGE))
    ]


def _describe(run, rights, user):
    return {
        **service.view(run),
        "is_author": run.created_by == user.id,
        "can_train": scope.permits(rights, run.agent_ids, scope.TRAIN),
        "can_manage": scope.permits(rights, run.agent_ids, scope.MANAGE),
    }


@router.get("/runs/{run_id}")
async def status(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id)
    rights = await resolve_permissions(db, current_user.id, organization.id)
    if run.status in ("deploying", "retiring") and not scope.permits(rights, run.agent_ids, scope.MANAGE):
        return _describe(run, rights, current_user)
    if run.status == "deploying":
        run = await service.deploy(db, organization, current_user, run)
    elif run.status == "retiring":
        run = await service.undeploy(db, run)
    else:
        run = await service.refresh(db, run)
    return _describe(run, rights, current_user)


@router.get("/runs/{run_id}/examples")
async def examples(
    run_id: str,
    q: str = Query("", max_length=200),
    split: Literal["", "train", "validation", "test"] = "",
    offset: PageOffset = 0,
    limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True, permission=scope.TRAIN)
    # Every row comes from the author's own conversations or results.
    if run.created_by != current_user.id:
        raise HTTPException(403, "Only the training author may review examples")
    return await data.page(db, run, q=q, split=split, offset=offset, limit=limit)


class TryInputs(BaseModel):
    inputs: dict[str, str] = Field(max_length=64)


@router.post("/runs/{run_id}/try")
async def try_decision(
    run_id: str,
    body: TryInputs,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Score one input with a trained classifier. It runs locally and stores nothing."""
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True)
    try:
        return await data.classify(run, body.inputs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/runs/{run_id}/comparison-models")
async def comparison_models(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True, permission=scope.TRAIN)
    if run.created_by != current_user.id or run.status not in ("trained", "ready", "retired"):
        return []
    try:
        _, models = await comparisons.catalog(db, organization, current_user, run)
    except ValueError:
        return []
    tokens = comparisons.estimated_tokens(run)
    return [{**comparisons.descriptor(model), "estimated_usd": comparisons.estimate(tokens, model)} for model in models]


@router.get("/runs/{run_id}/disagreements/{model_id}")
async def disagreements(
    run_id: str,
    model_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True, permission=scope.TRAIN)
    if run.created_by != current_user.id:
        return []
    preds = run.metrics.get("_predictions", {})
    if model_id not in run.metrics.get("comparisons", {}) or model_id not in preds:
        return []
    return [
        {"inputs": row["inputs"], "label": row["label"], "student": student, "other": other}
        for row, student, other in zip(comparisons.test_rows(run), preds["student"], preds[model_id], strict=True)
        if other is not None and other != student
    ][:20]


@router.get("/tinker")
@requires_permission("manage_llm")
async def tinker_status(
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    provider = await tinker.connection(db, organization)
    if not provider or not provider.api_key or not provider.is_enabled:
        return {"configured": False, "models": []}
    return {"configured": True, "models": (provider.additional_config or {}).get("models", [])}


@router.put("/tinker")
@requires_permission("manage_llm")
async def configure_tinker(
    body: TinkerConnection,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    provider = await tinker.connection(db, organization)
    key = body.api_key.get_secret_value().strip() if body.api_key else None
    if not key and provider and provider.api_key:
        key, _ = provider.decrypt_credentials()
    if not key:
        raise HTTPException(422, "Provide a Tinker key")
    models = await tinker.discover(key)
    if not models:
        raise HTTPException(422, "No compatible trainable chat models")
    if not provider:
        provider = LLMProvider(
            organization_id=organization.id, name="Tinker", provider_type="tinker", use_preset_credentials=False
        )
        db.add(provider)
    provider.encrypt_credentials(key, None)
    provider.is_enabled = True
    provider.additional_config = {"models": models}
    await db.commit()
    return {"configured": True, "models": models}


@router.get("/runs/{run_id}/adapter")
async def download_adapter(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    from fastapi.responses import FileResponse
    from app.services import storage

    run = await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    path = tinker.archive(organization.id, run.id)
    if not run.metrics.get("exported") or not await storage.aensure_local(path, fresh=False):
        raise HTTPException(404, "Adapter unavailable")
    return FileResponse(path, filename=f"adapter-{run.id}.zip", media_type="application/zip")


@router.get("/assignments")
async def assignments(
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    from app.services.connected_application_service import agent_ceiling

    rights = await resolve_permissions(db, current_user.id, organization.id)
    if not any(rights.has_any_resource_permission(key, "data_source") for key in (scope.TRAIN, scope.MANAGE)):
        return []
    ceiling = await agent_ceiling(db, organization.id)
    folders = await scope.tree(db, organization)
    agents = (
        await db.scalars(
            select(DataSource).where(DataSource.organization_id == organization.id, DataSource.deleted_at.is_(None))
        )
    ).all()
    live = {agent.id for agent in agents}
    if ceiling is not None:
        live.intersection_update(ceiling)
    assigned = {obj.active_llm_model_id for obj in [*agents, *folders.values()] if obj.active_llm_model_id}
    if not assigned:
        return []
    candidates = await db.scalars(
        select(ModelTrainingRun)
        .options(defer(ModelTrainingRun.dataset), defer(ModelTrainingRun.decision_head))
        .where(
            ModelTrainingRun.organization_id == organization.id,
            ModelTrainingRun.deleted_at.is_(None),
            ModelTrainingRun.output_model_id.in_(assigned),
            ModelTrainingRun.status.in_(("ready", "trained")),
        )
    )
    enabled = set(
        await db.scalars(
            select(LLMModel.id).where(
                LLMModel.organization_id == organization.id,
                LLMModel.id.in_(assigned),
                LLMModel.deleted_at.is_(None),
                LLMModel.is_enabled.is_(True),
            )
        )
    )
    visible = {
        run.output_model_id: run
        for run in candidates
        if set(run.agent_ids) <= live
        and any(scope.permits(rights, run.agent_ids, key) for key in (scope.TRAIN, scope.MANAGE))
    }
    result = []
    for agent in agents:
        mid, folder = scope.assignment(agent, folders)
        run = visible.get(mid)
        if not run or agent.id not in run.agent_ids:
            continue
        show_folder = folder and any(
            rights.has_resource_permission("folder", folder.id, key) for key in ("view", scope.TRAIN, scope.MANAGE)
        )
        scores = (run.metrics.get("benchmarks") or [None])[0]
        result.append(
            {
                "agent_id": agent.id,
                "agent_name": agent.name,
                "id": run.id,
                "name": run.name,
                "health": run.metrics.get("health") if mid in enabled and run.status == "ready" else "unavailable",
                "trained_at": run.trained_at,
                "base_model": run.recipe.get("base_model"),
                "inherited": bool(folder),
                "folder_id": folder.id if show_folder else None,
                "folder_name": folder.name if show_folder else None,
                "can_manage": scope.permits(rights, run.agent_ids, scope.MANAGE)
                and (not folder or rights.has_resource_permission("folder", folder.id, scope.MANAGE)),
                "benchmark": {k: scores[k] for k in ("passed", "total")}
                if scores and scores.get("verified") and "passed" in scores
                else None,
            }
        )
    return result


class Targets(BaseModel):
    agent_ids: list[str] = Field(default_factory=list)
    folder_ids: list[str] = Field(default_factory=list)


@router.post("/runs/{run_id}/assignments")
async def assign(
    run_id: str,
    body: Targets,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    return service.view(await service.enable(db, organization, current_user, run, body.agent_ids, body.folder_ids))


@router.delete("/folder-assignments/{folder_id}/{run_id}")
async def unassign_folder(
    folder_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    rights = await resolve_permissions(db, current_user.id, organization.id)
    if not rights.has_resource_permission("folder", folder_id, scope.MANAGE):
        raise HTTPException(403, "Folder unavailable")
    changed = await db.execute(
        update(Folder)
        .where(Folder.id == folder_id, Folder.organization_id == organization.id, Folder.active_llm_model_id == run_id)
        .values(active_llm_model_id=None)
    )
    if not changed.rowcount:
        raise HTTPException(409, "The folder assignment changed")
    await db.commit()
    return {"removed": True}


class Promotion(BaseModel):
    general: bool


@router.post("/runs/{run_id}/promotion")
@requires_permission("manage_llm")
async def promote(
    run_id: str,
    body: Promotion,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    model = await db.get(LLMModel, run.output_model_id) if run.output_model_id else None
    if (
        run.status != "ready"
        or run.recipe.get("provider") != "tinker"
        or not model
        or model.organization_id != organization.id
        or model.deleted_at
        or not model.is_enabled
        or set((model.config or {}).get("training_agent_ids", [])) != set(run.agent_ids)
        or (body.general and run.metrics.get("health") == "unavailable")
    ):
        raise HTTPException(409, "A deployed, available chat model is required")
    if not body.general:
        await service.check_defaults(db, model.id)
    model.model_kind = "chat" if body.general else "agent"
    # A scoped hint is only meaningful when the agent is in focus.
    model.config = {key: value for key, value in model.config.items() if key != "routing_hint"}
    await db.commit()
    return {"general": body.general}


@router.delete("/assignments/{agent_id}/{run_id}")
async def unassign(
    agent_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    await service.authorize(db, organization, current_user, [agent_id])
    changed = await db.execute(
        update(DataSource)
        .where(
            DataSource.organization_id == organization.id,
            DataSource.id == agent_id,
            DataSource.active_llm_model_id == run_id,
        )
        .values(active_llm_model_id=None)
    )
    if not changed.rowcount:
        raise HTTPException(409, "The agent assignment changed")
    await db.commit()
    return {"removed": True}


@router.post("/runs/{run_id}/deploy")
async def deploy(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    if run.recipe.get("provider") != "tinker" or run.status not in {"trained", "retired"}:
        raise HTTPException(409, "Choose a trained adapter")
    return service.view(await service.deploy(db, organization, current_user, run))


@router.post("/runs/{run_id}/undeploy")
async def undeploy(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, permission=scope.MANAGE)
    return service.view(await service.undeploy(db, run))
