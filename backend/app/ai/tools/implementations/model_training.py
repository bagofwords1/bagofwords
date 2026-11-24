from typing import Literal

from botocore.exceptions import ClientError
from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolStartEvent
from app.services.model_training import service
from app.services.model_training.schema import PrepareDataset


class RunAction(BaseModel):
    run_id: str
    action: Literal["train", "status", "deploy", "enable", "undeploy"]
    agent_ids: list[str] = Field(default_factory=list, description="Agents to enable the ready version on")


class DatasetTool(Tool):
    @property
    def input_model(self):
        return PrepareDataset

    @property
    def metadata(self):
        return ToolMetadata(
            name="prepare_training_dataset",
            description=(
                "Build a draft supervised dataset for the explicitly focused agents you manage. "
                "Use reviewed private traces and/or user-approved question/answer examples. "
                "Select epochs, LoRA rank, learning rate and max runtime. Compare earlier run metrics to tune "
                "one parameter per experiment. Reserve held-out examples. Return split counts before training."
            ),
            category="action",
            allowed_modes=["training"],
            input_schema=PrepareDataset.model_json_schema(),
            required_permissions=[],
            max_retries=0,
            idempotent=False,
        )

    async def run_stream(self, tool_input, runtime_ctx):
        async for event in training_events(tool_input, runtime_ctx, True):
            yield event


class TrainingRunTool(Tool):
    @property
    def input_model(self):
        return RunAction

    @property
    def metadata(self):
        return ToolMetadata(
            name="model_training_run",
            description=(
                "Manage the focused agents' SageMaker LoRA job. train submits a reviewed draft and incurs compute charges; "
                "status reads live progress, loss and measurements; deploy attaches a trained adapter to shared inference; "
                "enable selects a ready adapter for Auto; undeploy removes its assignments and releases its adapter component. Start or enable only when requested. Reuse the run_id on retries. "
                "Report measured metrics separately from projections; never infer accuracy from loss."
            ),
            category="action",
            allowed_modes=["training"],
            input_schema=RunAction.model_json_schema(),
            required_permissions=[],
            max_retries=0,
            idempotent=True,
        )

    async def run_stream(self, tool_input, runtime_ctx):
        async for event in training_events(tool_input, runtime_ctx, False):
            yield event


async def training_events(args, ctx, prepare):
    if (
        ctx.get("mode") != "training"
        or ctx.get("is_eval_run")
        or not all(ctx.get(k) for k in ("organization", "user", "report", "db"))
    ):
        yield ToolErrorEvent(
            type="tool.error", payload={"code": "PERMISSION_DENIED", "error": "Requires an interactive training report"}
        )
        return
    db, org, user, report = (ctx[k] for k in ("db", "organization", "user", "report"))
    try:
        yield ToolStartEvent(type="tool.start", payload={})
        if prepare:
            run = await service.prepare(db, org, user, report, PrepareDataset.model_validate(args))
        else:
            action = RunAction.model_validate(args)
            run = await service.get_run(db, org, user, action.run_id)
            if not set(run.agent_ids).issubset(set(report.focused_data_source_ids or [])):
                raise HTTPException(403, "Focus the report on every training source")
            if action.action == "train":
                run = await service.submit(db, run)
            elif action.action == "deploy" or (action.action == "status" and run.status == "deploying"):
                run = await service.deploy(db, org, user, run)
            elif action.action == "undeploy" or (action.action == "status" and run.status == "retiring"):
                run = await service.undeploy(db, run)
            elif action.action == "enable":
                run = await service.enable(db, org, user, run, action.agent_ids)
            else:
                run = await service.refresh(db, run)
        output = {
            "id": run.id,
            "status": run.status,
            "metrics": {k: v for k, v in run.metrics.items() if k != "artifact"},
        }
        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": output,
                "observation": {
                    "summary": f"{run.name}: {run.status}",
                    "run_id": run.id,
                    "status": run.status,
                    "metrics": output["metrics"],
                },
            },
        )
    except (HTTPException, ValueError, ClientError) as exc:
        # Validation and AWS errors occur outside ORM writes. A rollback here
        # would expire the report and user used by the next planner step.
        msg = (
            exc.detail
            if isinstance(exc, HTTPException)
            else exc.response["Error"]["Code"]
            if isinstance(exc, ClientError)
            else str(exc)
        )
        yield ToolErrorEvent(type="tool.error", payload={"code": "TRAINING_ERROR", "error": msg})
