"""MCP Tools: list_artifacts and artifact_settings.

list_artifacts is the web's dashboards page: the same query and the same
per-card access check decide what is listed. artifact_settings is the in-app
tool of that name, so publishing, sharing and scheduling pass the same gates
as the Publish and Share panels, with one narrowing: nothing done over MCP
reaches people outside the organization. Making a public link, and putting a
new version behind one, stay in the web app.
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.implementations.artifact_settings import ArtifactSettingsTool
from app.ai.tools.mcp.base import MCPTool
from app.ai.tools.schemas.artifact_settings import ArtifactSettingsInput
from app.models.organization import Organization
from app.models.user import User


def _iso(value) -> Optional[str]:
    return value.isoformat() if value else None


class ListArtifactsInput(BaseModel):
    scope: Literal["mine", "shared"] = Field(
        default="mine", description="'mine': the ones you own. 'shared': other people's that you can open.",
    )
    report_id: Optional[str] = Field(
        default=None, description="Only the artifacts edited in this report of yours (scope is ignored).",
    )
    search: Optional[str] = Field(
        default=None, max_length=200, description="Words in the title (for 'shared', also the owner's name).",
    )
    kind: Optional[Literal["page", "slides", "doc"]] = Field(
        default=None, description="'page' (dashboards), 'slides' (decks) or 'doc' (documents). Omit for all.",
    )
    limit: int = Field(default=20, ge=1, le=100, description="Maximum artifacts per page.")
    page: int = Field(default=1, ge=1, description="Page of results, from 1.")


class ListArtifactsMCPTool(MCPTool):
    name = "list_artifacts"
    read_only_hint = True
    description = (
        "List dashboards, slide decks and documents: yours, the ones shared with you, or those of one "
        "report. can_edit says whether edit_artifact works for you; pass it the report_id shown with it. "
        "An artifact without can_edit is view-only: give the user its url."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return ListArtifactsInput.model_json_schema()

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        from app.core.permissions_decorator import require_org_permission
        from app.services.dashboard_list import ListQuery, list_dashboards
        from app.services.viewer_data_policy import org_has_company_policy

        data = ListArtifactsInput(**args)
        await require_org_permission(db, str(user.id), str(organization.id), "view_reports")
        if data.report_id:
            report = await self._load_report(db, data.report_id, user, organization)
            if await org_has_company_policy(db, organization.id):
                return {"artifacts": [], "page": data.page, "total": 0, "has_next": False}
            return await self._of_report(db, report, data)

        listed = await list_dashboards(db, user, organization, ListQuery(
            filter="my" if data.scope == "mine" else "shared", search=data.search, mode=data.kind,
            page=data.page, limit=data.limit,
        ))
        meta = listed["meta"]
        return {
            "artifacts": [self._item(card) for card in listed["dashboards"]],
            "page": data.page, "total": meta["total"], "has_next": meta["has_next"],
        }

    @staticmethod
    def _url(artifact_id: str, slug: Optional[str], published: bool, report_id: Optional[str]) -> Optional[str]:
        from app.settings.config import settings
        base = (settings.bow_config.base_url or "").rstrip("/")
        if published:
            return f"{base}/d/{slug or artifact_id}"
        return f"{base}/sessions/{report_id}" if report_id else None

    def _item(self, card: Dict[str, Any]) -> Dict[str, Any]:
        # The caller's own conversation editing it: what edit_artifact needs.
        report_id = card["report_id"]
        return {
            "artifact_id": card["id"],
            "title": card["title"],
            "description": card["description"],
            "kind": card["mode"],
            "owner": (card["owner"] or {}).get("name"),
            "is_owner": card["is_owner"],
            "can_edit": report_id is not None,
            "report_id": report_id,
            "published": card["published"],
            "visibility": card["visibility"],
            "edited_at": _iso(card["edited_at"]),
            "data_as_of": _iso(card["last_run_at"]),
            "url": self._url(card["id"], card["slug"], card["published"], report_id),
        }

    async def _of_report(self, db: AsyncSession, report, data: ListArtifactsInput) -> Dict[str, Any]:
        """The artifacts with a version saved in this conversation, which the
        caller owns: the set edit_artifact accepts for it."""
        from app.models.artifact import Artifact, ArtifactVersion
        from app.services.dashboard_access import published_release

        report_id = str(report.id)
        stmt = select(ArtifactVersion).where(
            ArtifactVersion.report_id == report_id, ArtifactVersion.deleted_at.is_(None),
            ArtifactVersion.status == "completed",
        ).order_by(ArtifactVersion.version.desc())
        latest: Dict[str, Any] = {}
        for v in (await db.execute(stmt)).scalars().all():
            latest.setdefault(str(v.artifact_id), v)
        artifacts = (await db.execute(
            select(Artifact).where(Artifact.id.in_(list(latest)), Artifact.deleted_at.is_(None))
        )).scalars().all() if latest else []

        words = (data.search or "").strip().lower()
        items: List[Dict[str, Any]] = []
        for artifact in sorted(artifacts, key=lambda a: (_iso(latest[str(a.id)].created_at) or "", str(a.id)), reverse=True):
            version = latest[str(artifact.id)]
            title = version.title or artifact.title
            if (data.kind and artifact.mode != data.kind) or (words and words not in (title or "").lower()):
                continue
            published = await published_release(db, artifact) is not None
            items.append({
                "artifact_id": str(artifact.id),
                "title": title,
                "description": artifact.description,
                "kind": artifact.mode,
                "is_owner": str(artifact.owner_id or "") == str(report.user_id),
                "can_edit": True,
                "report_id": report_id,
                "version": version.version,
                "published": published,
                "visibility": artifact.visibility or "none",
                "edited_at": _iso(version.created_at),
                "data_as_of": _iso(artifact.last_run_at),
                "url": self._url(str(artifact.id), artifact.slug, published, report_id),
            })
        start = (data.page - 1) * data.limit
        return {"artifacts": items[start: start + data.limit], "page": data.page, "total": len(items),
                "has_next": start + data.limit < len(items)}


class MCPArtifactSettingsInput(ArtifactSettingsInput):
    """Publish, share or schedule one artifact. Only the fields passed change."""

    report_id: str = Field(..., description="Your report the artifact was made or edited in.")
    artifact_id: str = Field(..., description="The artifact_id from create_artifact, edit_artifact or list_artifacts.")
    visibility: Optional[Literal["none", "shared", "internal"]] = Field(
        default=None,
        description=(
            "Who can open the published link: 'none' (you and its editors), 'shared' (the people in "
            "share_with and anyone it is already shared with) or 'internal' (every signed-in member of "
            "the organization). Public links are made in the web app only."
        ),
    )


class ArtifactSettingsMCPTool(MCPTool):
    name = "artifact_settings"
    read_only_hint = False
    # Can take a dashboard away from its readers, and emails cannot be unsent.
    destructive_hint = True
    description = (
        "Publish a dashboard, deck or document, share its link inside the organization, or refresh its "
        "data on a schedule. Pass only report_id and artifact_id to read its current link and settings. "
        "A link serves the published version: pass publish: true the first time and again after each "
        "edit (this can take a few minutes). Share or publish only when the user asked for it, then "
        "tell them the url and who can open it."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return MCPArtifactSettingsInput.model_json_schema()

    def result_is_error(self, result: Any) -> bool:
        return isinstance(result, dict) and result.get("success") is False

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        def refuse(message: str) -> Dict[str, Any]:
            return {"success": False, "error_message": message}

        if (args or {}).get("visibility") == "public":
            return refuse("Public links can't be made over MCP. The owner can make one in the artifact's "
                          "Share panel in Bag of Words. Nothing was changed.")
        data = MCPArtifactSettingsInput(**args)
        report = await self._load_report(db, data.report_id, user, organization)
        tool = ArtifactSettingsTool()
        if data.publish:
            artifact = await tool._resolve(db, data.artifact_id, report, organization)
            if artifact is not None and artifact.visibility == "public":
                return refuse("This artifact has a public link, so a new version can't be published over "
                              "MCP: anyone with the link would see it. Publish it in Bag of Words. "
                              "Nothing was changed.")

        output: Dict[str, Any] = {}
        async for event in tool.run_stream(
            data.model_dump(exclude={"report_id"}, exclude_none=True),
            {"db": db, "user": user, "organization": organization, "report": report},
        ):
            if event.type == "tool.error":
                return refuse(str(event.payload.get("error")))
            if event.type == "tool.end":
                output = dict(event.payload.get("output") or {})
        error = output.pop("error", None)
        return {**output, **({"error_message": error} if error else {})}
