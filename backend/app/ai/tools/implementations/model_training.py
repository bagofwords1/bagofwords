from typing import Literal

from botocore.exceptions import ClientError
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolStartEvent
from app.services.model_training import comparisons, evaluation, service
from app.services.model_training.schema import PrepareDataset


class RunAction(BaseModel):
    run_id: str
    action: Literal["train", "cancel", "status", "deploy", "enable", "undeploy", "compare", "evaluate"]
    override_reason: str | None = Field(
        default=None,
        min_length=10,
        max_length=500,
        description="Only for deploy or enable, and only after that action was refused for failing the baseline check "
        "and the user, shown the comparison, gave a reason to proceed. Use their words. Recorded on the run.",
    )
    compare_models: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="For compare only. Use record IDs, provider model IDs or unique names.",
    )

    agent_ids: list[str] = Field(default_factory=list, description="Agents to enable the ready version on")

    @model_validator(mode="after")
    def comparison_names(self):
        if (self.action == "compare") != bool(self.compare_models):
            raise ValueError("Specify compare_models only for the compare action")
        if self.override_reason and self.action not in ("deploy", "enable"):
            raise ValueError("override_reason applies to deploy and enable only")
        return self


class DatasetTool(Tool):
    @property
    def input_model(self):
        return PrepareDataset

    @property
    def metadata(self):
        return ToolMetadata(
            name="train_model",
            description=(
                "Create a versioned training draft from step_id (the saved result of create_data or read_query). "
                "The draft returns metrics.baselines (majority class and a hashed-words regression scored on the frozen "
                "split) and primary_metric. Show them with the question, labels, inputs and split counts, and get a yes "
                "before training. If the words baseline is already good enough, or metrics.engine_ready is false, use engine=words: it needs no transformer. "
                "Only on request, compare_models schedules baselines on frozen test inputs after decision training. "
                "For decision classification set model_type=decision, input_columns, target_column and question (exact llm.decide q). "
                "Set label_source=teacher for model-generated targets, reviewed for human-reviewed targets, outcome for objective ground truth. "
                "Optional teacher_column and baseline_column are comparison predictions against reviewed labels. "
                "Pass confidence_column, group_column=report_id and compute_hourly_usd if available. "
                "Correct or exclude rows by refining create_data and drafting another version. "
                "For generative LoRA choose input_columns and target_column, messages_column for JSON chat, "
                "or run_id_column for verified BOW tool histories. Use group_column to keep related rows together. "
                "Then call model_training_run action=train with this run_id when training was requested. "
                "Use reviewed private traces and/or user-approved question/answer examples. "
                "Select epochs, LoRA rank, learning rate and max runtime. Compare earlier run metrics to tune "
                "one parameter per experiment. Reserve held-out examples. Return split counts before training."
            ),
            digest_keys=["run_id", "output_model_id", "status", "dataset_version"],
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
                "deploy and enable are refused when gate.passed is false: the model did not beat the majority class "
                "or lost to the simple words baseline on held-out cases. Report gate to the user. Never invent an override_reason. "
                "After deploying a LoRA run, action=evaluate scores its held-out replies through the serving client. "
                "Use action=compare with compare_models on a completed decision run only when requested. "
                "Sends held-out inputs to selected providers. No retraining. Use status for comparison progress. "
                "Manage a focused decision model or LoRA run. Use cancel to stop a draft or GPU job. For decision models enable assigns a prompt classifier with model-ID labels as the agent router. train submits a reviewed draft and incurs compute charges; "
                "status reads live progress, loss and measurements; deploy publishes a trained model. Score decisions with create_data llm.decide on the input DataFrame and exact trained question using model=output_model_id; "
                "enable selects a ready adapter for Auto; undeploy removes its assignments and releases its adapter component. Start or enable only when requested. Reuse the run_id on retries. "
                "Report measured metrics separately from projections; never infer accuracy from loss."
            ),
            digest_keys=["run_id", "output_model_id", "status", "dataset_version"],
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
                if run.recipe.get("compare_models") and run.created_by != user.id:
                    raise ValueError("Only the author can start a run with model comparisons")
                run = await service.submit(db, run)
            elif action.action == "compare":
                run = await comparisons.request(db, org, user, run, action.compare_models)
            elif action.action == "cancel":
                run = await service.cancel(db, run)
            elif action.action == "deploy" or (action.action == "status" and run.status == "deploying"):
                run = await service.deploy(db, org, user, run, action.override_reason)
            elif action.action == "undeploy" or (action.action == "status" and run.status == "retiring"):
                run = await service.undeploy(db, run)
            elif action.action == "enable":
                run = await service.enable(db, org, user, run, action.agent_ids, action.override_reason)
            elif action.action == "evaluate":
                run = await evaluation.score(db, org, user, run)
            else:
                run = await service.refresh(db, run)
        output = {
            "id": run.id,
            "output_model_id": run.output_model_id,
            "failure": run.failure,
            "dataset_version": run.recipe.get("dataset_version"),
            "label_source": run.recipe.get("label_source"),
            "question": run.recipe.get("question"),
            "input_columns": run.recipe.get("input_columns"),
            "status": run.status,
            "model_type": run.recipe.get("model_type", "generative"),
            "engine": run.recipe.get("engine"),
            "primary_metric": run.recipe.get("primary_metric"),
            "gate": service.gate(run),
            "metrics": {
                k: v for k, v in comparisons.public_metrics(comparisons.expire(run.metrics)).items() if k != "artifact"
            },
        }
        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": output,
                "observation": {
                    "summary": f"{run.name}: {run.status}",
                    **output,
                    "run_id": run.id,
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
