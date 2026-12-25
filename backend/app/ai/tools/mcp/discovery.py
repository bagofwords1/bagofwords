"""MCP Tools: list_models, list_reports, get_report.

The lookups run_completion's optional parameters need: which models the
caller may run on (model_id, reasoning_effort), which reports they can
continue (report_id), and what a report holds (its scope, recent turns,
files for file_ids, and dashboards for edit_artifact). Each returns only what
a model needs to pick a value, never provider configuration or credentials.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp.base import MCPTool
from app.ai.tools.mcp import completion_runs as runs
from app.models.organization import Organization
from app.models.user import User


class ListModelsTool(MCPTool):
    name = "list_models"
    read_only_hint = True
    description = (
        "List the AI models you can run Bag of Words' agent on, with their ids, names, provider, "
        "the reasoning levels each supports, and which one is your default. Use it when the user "
        "asks for a specific model, then pass its id or model_id to run_completion."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        from app.schemas.llm_schema import LLMModelSchemaWithProvider
        from app.services.llm_service import LLMService

        service = LLMService()
        # The per-user list: restricted models the caller can't use are hidden.
        models = await service.get_models(db, organization, user, is_enabled=True, kind="chat")
        default = await service.get_default_model(db, organization, user)
        default_id = str(default.id) if default is not None else None
        out: List[Dict[str, Any]] = []
        for m in models:
            schema = LLMModelSchemaWithProvider.model_validate(m)
            if getattr(schema, "supports_image_generation", False) and getattr(schema, "model_kind", "chat") != "chat":
                continue
            reasoning = schema.reasoning or {}
            out.append({
                "id": str(schema.id),
                "model_id": schema.model_id,
                "name": schema.name or schema.model_id,
                "provider": getattr(schema.provider, "name", None),
                "provider_type": getattr(schema.provider, "provider_type", None),
                "is_default": str(schema.id) == default_id,
                "supports_vision": bool(schema.supports_vision),
                "context_window_tokens": schema.context_window_tokens,
                # The efforts the model accepts (run_completion's reasoning_effort).
                "reasoning_levels": list(reasoning.get("efforts") or []) if reasoning.get("supported") else [],
                "default_reasoning": reasoning.get("default") if reasoning.get("supported") else None,
            })
        out.sort(key=lambda m: (not m["is_default"], (m["name"] or "").lower()))
        return {"models": out, "default_model_id": default_id}


class ListReportsInput(BaseModel):
    search: Optional[str] = Field(default=None, description="Words to find in report titles.")
    limit: int = Field(default=20, ge=1, le=100, description="Maximum reports to return (newest first).")
    page: int = Field(default=1, ge=1, description="Page of results, from 1.")


class ListReportsTool(MCPTool):
    name = "list_reports"
    read_only_hint = True
    description = (
        "List your Bag of Words reports (analysis conversations), newest first, optionally by "
        "title search. Use it to find a report_id to continue with run_completion or to inspect "
        "with get_report."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return ListReportsInput.model_json_schema()

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        from app.core.permissions_decorator import require_org_permission
        from app.services.report_service import ReportService

        data = ListReportsInput(**args)
        await require_org_permission(db, str(user.id), str(organization.id), "view_reports")
        service = ReportService()
        page = await service.get_reports(
            db, user, organization, data.page, data.limit, "my", data.search,
            None, None, None, None, None, "minimal", None, None,
        )
        reports = list(getattr(page, "reports", None) or [])
        ids = [str(r.id) for r in reports]
        activity: Dict[str, Any] = {}
        if ids:
            try:
                act = await service.get_reports_activity(db, ids, user, organization)
                for item in getattr(act, "activity", None) or []:
                    activity[str(item.id)] = item
            except Exception:
                activity = {}
        out = []
        for r in reports:
            act = activity.get(str(r.id))
            entry = {
                "report_id": str(r.id),
                "title": r.title,
                "mode": getattr(r, "mode", None),
                "updated_at": r.updated_at.isoformat() if getattr(r, "updated_at", None) else None,
                "url": runs.report_url(str(r.id)),
            }
            if act is not None:
                # running | queued | awaiting_user (paused on an approval) | idle
                entry["state"] = act.state
            out.append(entry)
        meta = getattr(page, "meta", None)
        return {"reports": out, "page": data.page,
                "total": getattr(meta, "total", None), "has_next": getattr(meta, "has_next", False)}


class GetReportInput(BaseModel):
    report_id: str = Field(..., description="The report to describe (from list_reports or a previous run).")
    turns: int = Field(default=10, ge=0, le=50, description="How many recent prompts to include.")


class GetReportTool(MCPTool):
    name = "get_report"
    read_only_hint = True
    description = (
        "Describe one of your reports: its agents (scope), model, recent prompts with their run "
        "status and completion_id, attached files (ids for run_completion's file_ids), and the "
        "dashboards, decks and documents in it (artifact_id and latest version, for get_artifact / "
        "edit_artifact)."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return GetReportInput.model_json_schema()

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        from app.ai.tools.mcp._artifact_refs import artifact_ref
        from app.models.artifact import ArtifactVersion
        from app.models.completion import Completion

        data = GetReportInput(**args)
        try:
            report = await self._load_report(db, data.report_id, user, organization)
        except Exception:
            return {"error": f"Report {data.report_id} not found."}

        result: Dict[str, Any] = {
            "report_id": str(report.id),
            "title": report.title,
            "mode": report.mode,
            "model_id": report.model_id,
            "permission_mode": report.permission_mode,
            "agent_folder_id": report.agent_folder_id,
            "url": runs.report_url(str(report.id)),
            "agents": [
                {"id": str(ds.id), "name": ds.name, "type": getattr(ds, "type", None)}
                for ds in (report.data_sources or [])
            ],
            "files": [
                {"id": str(f.id), "filename": f.filename, "content_type": f.content_type}
                for f in (report.files or [])
            ],
        }

        # Recent turns: each user prompt with the run that answered it.
        if data.turns:
            heads = (await db.execute(
                select(Completion)
                .where(Completion.report_id == str(report.id), Completion.role == "user")
                .order_by(Completion.created_at.desc())
                .limit(data.turns)
            )).scalars().all()
            head_ids = [str(h.id) for h in heads]
            answers = {}
            if head_ids:
                for row in (await db.execute(
                    select(Completion).where(
                        Completion.parent_id.in_(head_ids), Completion.role == "system",
                    )
                )).scalars().all():
                    answers[str(row.parent_id)] = row
            turns = []
            for h in reversed(heads):
                prompt = h.prompt if isinstance(h.prompt, dict) else {}
                answer = answers.get(str(h.id))
                turns.append({
                    "prompt": (prompt.get("content") or "")[:500],
                    "created_at": h.created_at.isoformat() if h.created_at else None,
                    "status": h.status if h.status == "queued" else (runs.effective_status(answer) if answer else None),
                    "completion_id": str(answer.id) if answer is not None and answer.model != "mcp" else None,
                })
            result["recent_turns"] = turns
            result["running_completion_id"] = next(
                (t["completion_id"] for t in reversed(turns) if t["status"] == "in_progress"), None,
            )

        # Dashboards: the latest version of each artifact in this conversation.
        versions = (await db.execute(
            select(ArtifactVersion)
            .where(ArtifactVersion.report_id == str(report.id), ArtifactVersion.deleted_at.is_(None),
                   ArtifactVersion.status == "completed")
            .order_by(ArtifactVersion.version.desc())
        )).scalars().all()
        latest: Dict[str, Any] = {}
        for v in versions:
            latest.setdefault(str(v.artifact_id), v)
        result["artifacts"] = [
            {**artifact_ref(v), "title": v.title, "mode": v.mode} for v in latest.values()
        ]
        return result
