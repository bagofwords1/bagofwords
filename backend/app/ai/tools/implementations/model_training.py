from typing import Literal

from botocore.exceptions import ClientError
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolStartEvent
from app.services.model_training import benchmarks, comparisons, scope, service, tinker
from app.services.model_training.schema import PrepareDataset


class RunAction(BaseModel):
    run_id: str
    action: Literal["train", "cancel", "status", "deploy", "enable", "undeploy", "compare", "benchmark"]
    case_ids: list[str] = Field(default_factory=list, max_length=50)
    compare_models: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Benchmark takes chat model record IDs. Decision comparisons also accept unique names.",
    )

    folder_ids: list[str] = Field(default_factory=list, max_length=50)
    agent_ids: list[str] = Field(default_factory=list, description="Agents to enable the ready version on")

    @model_validator(mode="after")
    def comparison_names(self):
        if self.action == "benchmark" and self.case_ids and len(self.compare_models) <= 2:
            return self
        if self.action == "benchmark" or self.case_ids:
            raise ValueError("Provide case_ids for benchmark with up to two optional baseline model IDs")
        if (self.action == "compare") != bool(self.compare_models):
            raise ValueError("Specify compare_models only for the compare action")
        return self


class TrainingOptions(BaseModel):
    provider_ids: list[str] = Field(default_factory=list, max_length=10)
    agent_ids: list[str] = Field(default_factory=list, max_length=100)
    folder_ids: list[str] = Field(default_factory=list, max_length=50)


class TrainingModelsTool(Tool):
    @property
    def input_model(self):
        return TrainingOptions

    @property
    def metadata(self):
        return ToolMetadata(
            name="list_training_models",
            category="research",
            allowed_modes=["training"],
            description="Find recent training runs and draft run_ids for this report. List available Tinker base models, token rates, provider IDs and pickable harnesses before drafting generative SFT. Omit IDs to use the current agents and folders. Optional provider_ids filter.",
            input_schema=TrainingOptions.model_json_schema(),
            required_permissions=[],
            max_retries=0,
            idempotent=True,
        )

    async def run_stream(self, tool_input, runtime_ctx):
        from app.services.harness_service import harness_service

        ctx = runtime_ctx
        try:
            if ctx.get("mode") != "training" or ctx.get("is_eval_run"):
                raise HTTPException(403, "Requires a training conversation")
            args = TrainingOptions.model_validate(tool_input)
            db, org, user, report = (ctx[k] for k in ("db", "organization", "user", "report"))
            from app.services.model_training import access
            access.require(org)
            ids, folders = await scope.sources(db, org, user, report, args)
            yield ToolStartEvent(type="tool.start", payload={})
            provider = await tinker.connection(db, org)
            providers = []
            if provider and provider.is_enabled and (not args.provider_ids or provider.id in args.provider_ids):
                providers.append(
                    {"provider_id": provider.id, "name": "Tinker", "models": provider.additional_config["models"]}
                )
            from app.services.llm_service import LLMService

            options = await harness_service.available(db, org, user, ids)
            baselines = await LLMService().get_models(db, org, user, is_enabled=True)
            result = {
                "recent_runs": await scope.recent_runs(db, org, user, report),
                "providers": providers,
                "agent_ids": ids,
                "folder_ids": folders,
                "benchmark_models": [{"id": m.id, "name": m.name} for m in baselines if m.model_kind == "chat"],
                "harnesses": [{"id": i.id, "name": i.name} for i in options.items],
                "selected": await tinker.harness(db, org, user, ids, report.harness_id),
            }
            yield ToolEndEvent(type="tool.end", payload={"output": result, "observation": result})
        except (HTTPException, ValueError) as exc:
            yield ToolErrorEvent(
                type="tool.error", payload={"code": "TRAINING_ERROR", "error": getattr(exc, "detail", str(exc))}
            )


class DatasetTool(Tool):
    @property
    def input_model(self):
        return PrepareDataset

    @property
    def metadata(self):
        return ToolMetadata(
            name="prepare_training",
            description=(
                "Prepare a dataset and draft without starting training. Omit scope IDs to use the whole selected scope. "
                "For a folder use folder_ids, optionally alongside agent_ids. Nested inheriting agents are frozen at draft time. "
                "Use include_reviewed_traces=true without step_id for automatic collection of reviewed tool trajectories. "
                "For SFT call list_training_models first. Use provider_id and base_model from the result. "
                "Use one draft per requested base on the same Step. Inherit the selected harness unless the user asks to change it. "
                "For custom datasets supply step_id (the saved result of create_data or read_query) instead. "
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
                "Pass run_id from the selected draft or the recent_runs returned by list_training_models. "
                "Use action=benchmark on a ready generative candidate with case_ids of existing evals and optional compare_models (chat model record IDs). Runs all on the selected harness and instruction build. "
                "Use action=compare with compare_models on a completed decision run only when requested. "
                "Sends held-out inputs to selected providers. No retraining. Use status for comparison progress. "
                "Manage a focused decision model or LoRA run. Use cancel to stop a draft or GPU job. For decision models enable assigns a prompt classifier with model-ID labels as the agent router. train submits a reviewed draft and incurs compute charges; "
                "status reads progress, loss and measurements. The card updates automatically, so return after submission and avoid repeated status calls. Deploy tests adapter health and publishes it. Score decisions with create_data llm.decide on the input DataFrame and exact trained question using model=output_model_id; "
                "enable assigns a ready specialist to agent_ids or folder_ids for request-level routing; undeploy removes its assignments and releases its adapter component. Start or enable only when requested. Reuse the run_id on retries. "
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
        from app.services.model_training import access
        access.require(org)
        yield ToolStartEvent(type="tool.start", payload={})
        if prepare:
            run = await service.prepare(db, org, user, report, PrepareDataset.model_validate(args))
        else:
            action = RunAction.model_validate(args)
            grant = scope.MANAGE if action.action in ("enable", "deploy", "undeploy") else scope.TRAIN
            run = await service.get_run(
                db, org, user, action.run_id, permission=None if action.action == "status" else grant
            )
            if action.action == "status":
                from app.core.permission_resolver import resolve_permissions

                rights = await resolve_permissions(db, user.id, org.id)
                if scope.permits(rights, run.agent_ids, scope.MANAGE):
                    grant = scope.MANAGE
            if not await scope.includes(db, org, user, report, run.agent_ids, grant):
                raise HTTPException(403, "Focus the report on every training source")
            if action.action == "train":
                if run.recipe.get("compare_models") and run.created_by != user.id:
                    raise ValueError("Only the author can start a run with model comparisons")
                if run.recipe.get("provider") == "tinker":
                    if run.created_by != user.id:
                        raise HTTPException(403, "Only the author may send a dataset to Tinker")
                    await tinker.check_harness(db, org, user, run)
                run = await service.submit(db, run)
            elif action.action == "benchmark":
                run = await benchmarks.launch(db, org, user, run, action.case_ids, action.compare_models)
            elif action.action == "compare":
                run = await comparisons.request(db, org, user, run, action.compare_models)
            elif action.action == "cancel":
                run = await service.cancel(db, run)
            elif action.action == "deploy" or (
                action.action == "status" and grant == scope.MANAGE and run.status == "deploying"
            ):
                run = await service.deploy(db, org, user, run)
            elif action.action == "undeploy" or (
                action.action == "status" and grant == scope.MANAGE and run.status == "retiring"
            ):
                run = await service.undeploy(db, run)
            elif action.action == "enable":
                run = await service.enable(db, org, user, run, action.agent_ids, action.folder_ids)
            else:
                run = await service.refresh(db, run)
        output = {
            "id": run.id,
            "run_id": run.id,
            "name": run.name,
            "agent_ids": run.agent_ids,
            "folder_ids": run.recipe.get("folder_ids", []),
            "base_model": run.recipe.get("base_model"),
            "harness": run.recipe.get("harness_name"),
            "harness_id": run.recipe.get("harness_id"),
            "output_model_id": run.output_model_id,
            "failure": run.failure,
            "dataset_version": run.recipe.get("dataset_version"),
            "label_source": run.recipe.get("label_source"),
            "question": run.recipe.get("question"),
            "input_columns": run.recipe.get("input_columns"),
            "status": run.status,
            "model_type": run.recipe.get("model_type", "generative"),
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
