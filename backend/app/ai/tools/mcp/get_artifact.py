"""MCP Tool: get_artifact - read an artifact's code and versions.

The model-visible counterpart of the app-only get_artifact_data: it returns
what an edit needs (the latest code, its version number, the visualizations it
shows and the version history), not the chart rows a renderer needs. It also
names the artifact viewer, so MCP Apps hosts render the dashboard beside it.
"""

from typing import Any, Dict, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp._artifact_refs import artifact_ref, resolve_artifact
from app.ai.tools.mcp.base import MCPTool
from app.models.artifact import ArtifactVersion
from app.models.organization import Organization
from app.models.user import User


class GetArtifactInput(BaseModel):
    artifact_id: str = Field(
        description="The artifact's id from create_artifact, edit_artifact or run_completion (a version id works too).",
    )
    version: Optional[int] = Field(
        default=None, ge=1,
        description="A specific version number to read. Omit for the latest.",
    )
    include_code: bool = Field(
        default=True,
        description="Return the artifact's code or markdown (needed to write exact find/replace edits).",
    )


class GetArtifactMCPTool(MCPTool):
    name = "get_artifact"
    read_only_hint = True
    description = (
        "Read a dashboard, deck or document artifact: its latest version number, code "
        "(a document's markdown), title, the visualizations it shows and its version history. Call it before edit_artifact when "
        "you want to write exact find/replace edits, and pass its version as "
        "expected_latest_version to make sure nobody edited it in between."
    )

    @property
    def meta(self) -> Optional[Dict[str, Any]]:
        return {"ui": {"resourceUri": "ui://bagofwords/artifact"}}

    @property
    def input_schema(self) -> Dict[str, Any]:
        return GetArtifactInput.model_json_schema()

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        data = GetArtifactInput(**args)
        resolved = await resolve_artifact(
            db, data.artifact_id, organization_id=str(organization.id), version=data.version,
        )
        if resolved is None or not await self._assert_can_view_report(
            db, resolved.requested.report_id, user, organization
        ):
            return {"success": False, "error_message": f"Artifact {data.artifact_id} not found."}

        version = resolved.requested
        content = version.content or {}
        history = (await db.execute(
            select(ArtifactVersion.id, ArtifactVersion.version, ArtifactVersion.created_at, ArtifactVersion.status)
            .where(
                ArtifactVersion.artifact_id == version.artifact_id,
                ArtifactVersion.report_id == version.report_id,
                ArtifactVersion.deleted_at.is_(None),
            )
            .order_by(ArtifactVersion.version.desc())
            .limit(50)
        )).all()

        from app.settings.config import settings
        result: Dict[str, Any] = {
            "success": True,
            **artifact_ref(version),
            "latest_version": resolved.latest.version,
            "is_latest": str(version.id) == str(resolved.latest.id),
            "report_id": str(version.report_id),
            "title": version.title,
            "mode": version.mode or "page",
            "status": version.status,
            "visualization_ids": [str(v) for v in content.get("visualization_ids") or []],
            "versions": [
                {"version": v, "version_id": str(i), "status": st,
                 "created_at": c.isoformat() if c else None}
                for i, v, c, st in history
            ],
            "url": f"{settings.bow_config.base_url}/sessions/{version.report_id}?artifact={version.id}",
        }
        if data.include_code:
            if result["mode"] == "doc":
                result["markdown"] = content.get("markdown", "")
            elif result["mode"] == "slides" and content.get("slides") and not content.get("code"):
                result["slides"] = content.get("slides")
            else:
                result["code"] = content.get("code", "")
        return result
