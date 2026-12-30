"""Read Report Tool — read a single report owned by the current user.

Returns the report's metadata, attached data sources, artifact summary, and
(optionally) the conversation. Use ``search_reports`` first to obtain a
``report_id``.

Scoping: the report MUST be owned by the calling user
(``Report.user_id == user.id``) within the current organization. Any other
report — including ones merely shared with the user — returns a not-found
error. For deep artifact/query content the agent should use ``read_artifact``
/ ``read_query`` within that report's own session.
"""

from typing import AsyncIterator, Dict, Any, Type, Optional
import logging

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import lazyload, load_only, selectinload

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import (
    ToolEvent,
    ToolStartEvent,
    ToolEndEvent,
    ToolErrorEvent,
)
from app.ai.tools.schemas.read_report import (
    ReadReportInput,
    ReadReportOutput,
    ReadReportMessage,
    ReadReportArtifact,
    ReadReportPage,
)
from app.models.artifact import ArtifactVersion
from app.models.report import Report

logger = logging.getLogger(__name__)



def _extract_content(value: Any) -> str:
    """Pull human-readable text out of a completion's prompt/completion JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get("content") or value.get("text") or ""
    return str(value)


class ReadReportTool(Tool):
    """Read a single report (metadata, conversation, artifacts) owned by the user."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="read_report",
            description=(
                "RESEARCH: Read one of the current user's OWN reports by id — its "
                "metadata, attached data sources, artifact summary, and conversation "
                "(prompts and AI answers). Use search_reports first to find the "
                "report_id. The conversation is paginated: with no offset you get the "
                "most recent page; pass offset/limit (and follow page.next_offset / "
                "page.prev_offset) to read a long report progressively, and "
                "max_content_chars / content_offset to read a truncated message whole. Only the user's own reports can be read; any other report "
                "returns not found. Use this to recall what was asked or built in a "
                "previous report before continuing related work."
            ),
            category="research",
            version="1.0.0",
            input_schema=ReadReportInput.model_json_schema(),
            output_schema=ReadReportOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=20,
            idempotent=True,
            is_active=True,
            required_permissions=[],
            tags=["report", "read"],
            observation_policy="on_trigger",
            allowed_modes=["chat"],
            examples=[
                {
                    "input": {"report_id": "<report-uuid>"},
                    "description": "Read a prior report's conversation and artifacts",
                },
                {
                    "input": {"report_id": "<report-uuid>", "offset": 0, "limit": 20},
                    "description": "Read a long report from the beginning, one page at a time",
                },
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ReadReportInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ReadReportOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = ReadReportInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"},
            )
            return

        yield ToolStartEvent(type="tool.start", payload={"report_id": data.report_id})

        context_hub = runtime_ctx.get("context_hub")
        db = context_hub.db if context_hub else runtime_ctx.get("db")
        organization = context_hub.organization if context_hub else runtime_ctx.get("organization")
        user = runtime_ctx.get("user")

        if not all([db, organization, user]):
            yield ToolErrorEvent(
                type="tool.error",
                payload={
                    "error": "Missing required runtime context (db, organization, user)",
                    "code": "MISSING_CONTEXT",
                },
            )
            return

        from app.services.viewer_data_policy import org_has_company_policy
        if await org_has_company_policy(db, organization.id):
            yield ToolErrorEvent(type="tool.error", payload={"error": "Stored report unavailable"})
            return

        try:
            # Access: own reports OR reports in a project the caller can view
            # (mirrors the UI's read-only collaborator access exactly).
            from sqlalchemy import or_
            from app.services.project_service import project_service
            visible_project_ids = await project_service.get_visible_project_ids(
                db, user, organization
            )
            scope = Report.user_id == str(user.id)
            if visible_project_ids:
                scope = or_(scope, Report.project_id.in_(visible_project_ids))
            stmt = (
                select(Report)
                .where(Report.id == str(data.report_id))
                .where(Report.organization_id == str(organization.id))
                .where(scope)
                .options(
                    # Version rows, loaded bounded: the summary needs ids +
                    # version numbers, never the ~100kB content JSON. The
                    # load_only MUST keep title/mode/artifact_id — they are
                    # parent read-throughs (see the ArtifactVersion docstring).
                    selectinload(Report.artifact_versions).options(
                        lazyload("*"),
                        load_only(
                            ArtifactVersion.id,
                            ArtifactVersion.artifact_id,
                            ArtifactVersion.version,
                            ArtifactVersion.title,
                            ArtifactVersion.mode,
                            ArtifactVersion.created_at,
                        ),
                    ),
                    selectinload(Report.data_sources),
                    selectinload(Report.completions),
                )
            )
            report: Optional[Report] = (await db.execute(stmt)).scalars().first()
        except Exception as e:
            logger.exception(f"read_report query failed: {e}")
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": f"Read failed: {e}", "code": "READ_FAILED"},
            )
            return

        from app.services.bow_source_access import can_read, protect_report
        if report and not await can_read(db, report.bow_source_access, user, owner_id=report.user_id):
            report = None
        if not report:
            # Indistinguishable from "not yours" — by design, no leak.
            output = ReadReportOutput(
                success=False,
                report_id=str(data.report_id),
                error="not_found",
                message=f"No report owned by you with id {data.report_id}",
            )
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": output.model_dump(),
                    "observation": {
                        "summary": f"Report not found or not owned by you: {data.report_id}",
                        "error": {"type": "not_found", "message": output.message},
                    },
                },
            )
            return

        if report.bow_source_access:
            await protect_report(db, getattr(context_hub.report, "id", None), report.bow_source_access)

        # Artifacts summary (most recent first)
        artifacts = sorted(
            report.artifact_versions or [],
            key=lambda a: a.created_at.timestamp() if a.created_at else 0,
            reverse=True,
        )
        artifact_items = [
            ReadReportArtifact(
                id=str(a.id),
                title=a.title,
                mode=a.mode,
                version=a.version,
            )
            for a in artifacts
        ]

        data_source_names = [ds.name for ds in (report.data_sources or []) if ds.name]

        # Conversation (oldest first), paginated.
        conversation = []
        page: Optional[ReadReportPage] = None
        if data.include_conversation:
            completions = sorted(
                report.completions or [],
                key=lambda c: (c.turn_index or 0, c.created_at.timestamp() if c.created_at else 0),
            )
            messages = []  # (role, full text, created_at)
            for c in completions:
                # Hide internal webhook trigger rows.
                if getattr(c, "webhook_id", None) and c.role == "user":
                    continue
                raw = c.prompt if c.role == "user" else c.completion
                content = str(_extract_content(raw) or "")
                if not content.strip():
                    continue
                messages.append((c.role, content, c.created_at))

            total = len(messages)
            limit = data.limit
            if data.offset is None:
                start = max(0, total - limit)  # most recent page
            else:
                start = min(data.offset, total)
            end = min(start + limit, total)
            cap = data.max_content_chars
            for i in range(start, end):
                role, text, created_at = messages[i]
                c_start = min(data.content_offset, len(text))
                c_end = min(c_start + cap, len(text))
                truncated = c_end < len(text)
                conversation.append(
                    ReadReportMessage(
                        index=i,
                        role=role,
                        content=text[c_start:c_end],
                        created_at=str(created_at) if created_at else None,
                        content_chars=len(text),
                        truncated=truncated,
                        next_content_offset=c_end if truncated else None,
                    )
                )
            page = ReadReportPage(
                offset=start,
                limit=limit,
                returned=len(conversation),
                total_messages=total,
                has_more=end < total,
                next_offset=end if end < total else None,
                has_earlier=start > 0,
                prev_offset=max(0, start - limit) if start > 0 else None,
            )

        # Shared = a shared dashboard, as the list and search_reports read it (phase 9).
        from app.services import dashboard_legacy
        status = report.status if report.status == "archived" else (
            "published" if str(report.id) in await dashboard_legacy.shared_ids(db, [report.id]) else "draft")
        output = ReadReportOutput(
            success=True,
            report_id=str(report.id),
            title=report.title,
            slug=report.slug,
            status=status,
            mode=report.mode,
            created_at=str(report.created_at) if report.created_at else None,
            updated_at=str(report.updated_at) if report.updated_at else None,
            data_sources=data_source_names,
            artifacts=artifact_items,
            conversation=conversation,
            page=page,
            message=None,
        )

        if page and page.total_messages:
            msg_part = (
                f"messages {page.offset}-{page.offset + page.returned - 1} "
                f"of {page.total_messages}"
                if page.returned else f"no messages at offset {page.offset} of {page.total_messages}"
            )
            if page.has_more:
                msg_part += f"; more after — next_offset={page.next_offset}"
            if page.has_earlier:
                msg_part += f"; earlier ones — prev_offset={page.prev_offset}"
        else:
            msg_part = f"{len(conversation)} message(s)"
        output.message = (
            f"Read report '{report.title or 'Untitled'}' "
            f"({len(artifact_items)} artifact(s), {msg_part})"
        )
        summary = (
            f"Read report '{report.title or 'Untitled'}' ({report.mode}) — "
            f"{len(artifact_items)} artifact(s), {msg_part}"
        )
        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": output.model_dump(),
                "observation": {
                    "summary": summary,
                    "report_id": str(report.id),
                    "title": report.title,
                    "status": status,
                    "mode": report.mode,
                    "data_sources": data_source_names,
                    "artifacts": [a.model_dump() for a in artifact_items],
                    "conversation": [m.model_dump() for m in conversation],
                    "page": page.model_dump() if page else None,
                },
            },
        )
