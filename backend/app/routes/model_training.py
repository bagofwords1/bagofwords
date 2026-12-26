from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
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
from app.services.model_training import comparisons, service, tinker
from app.services.model_training.schema import TinkerConnection, TrainingConnection

router = APIRouter(prefix="/model-training", tags=["model training"])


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
    return [
        service.view(r)
        for r in items
        if (ceiling is None or set(r.agent_ids).issubset(ceiling))
        and all(perms.has_resource_permission("data_source", i, "manage") for i in r.agent_ids)
    ]


@router.get("/runs/{run_id}")
async def status(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id)
    if run.status == "deploying":
        run = await service.deploy(db, organization, current_user, run)
    elif run.status == "retiring":
        run = await service.undeploy(db, run)
    else:
        run = await service.refresh(db, run)
    return {**service.view(run), "is_author": run.created_by == current_user.id}


@router.get("/runs/{run_id}/examples")
async def examples(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True)
    if run.recipe.get("step_id") and run.created_by != current_user.id:
        raise HTTPException(403, "Only the training author may review Step examples")
    if run.recipe.get("model_type") == "decision":
        import json

        rows = run.dataset
        return [
            [
                {"role": "user", "content": json.dumps(row["inputs"], ensure_ascii=False)},
                {"role": "assistant", "content": row["label"]},
            ]
            for row in rows
            if row["split"] == "train"
        ][:5]
    return [row["messages"] for row in run.dataset if row["split"] == "train"][:5]


@router.get("/runs/{run_id}/comparison-models")
async def comparison_models(
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True)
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
    run = await service.get_run(db, organization, current_user, run_id, with_dataset=True)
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

    run = await service.get_run(db, organization, current_user, run_id)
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
    from app.models.data_source import DataSource
    from app.services.connected_application_service import agent_ceiling

    ceiling = await agent_ceiling(db, organization.id)
    perms = await resolve_permissions(db, current_user.id, organization.id)
    rows = await db.execute(
        select(DataSource.id, ModelTrainingRun.id, ModelTrainingRun.name, ModelTrainingRun.metrics)
        .join(ModelTrainingRun, DataSource.active_llm_model_id == ModelTrainingRun.output_model_id)
        .where(
            DataSource.organization_id == organization.id,
            DataSource.deleted_at.is_(None),
            ModelTrainingRun.organization_id == organization.id,
            ModelTrainingRun.deleted_at.is_(None),
        )
    )
    return [
        {"agent_id": agent, "id": rid, "name": name, "health": metrics.get("health")}
        for agent, rid, name, metrics in rows
        if (ceiling is None or agent in ceiling) and perms.has_resource_permission("data_source", agent, "manage")
    ]


@router.delete("/assignments/{agent_id}/{run_id}")
async def unassign(
    agent_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    from app.models.data_source import DataSource
    from sqlalchemy import update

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
