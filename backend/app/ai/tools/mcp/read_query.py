"""MCP Tool: read_query - a saved query's code, parameters and rows.

One door over the in-app read_query (saved rows, paging) and run_query (the
saved code with other parameter values). Both internal tools keep their own
rules; this adapter adds what a conversation gives them for free:

- access: the same rule as the web's query routes. Whoever may read the
  query's report may read and run it; anything else reads as missing.
- rows: only the page asked for is returned, never the whole stored result,
  and none at all when the organization hides rows from AI models.
- code: only for a role that may view code, as in the web app.
"""

import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.ai.tools.implementations.read_query import (
    PAGE_DEFAULT_LIMIT, PAGE_MAX_LIMIT, ReadQueryTool, _snapshot_columns, build_page,
)
from app.ai.tools.implementations.run_query import RunQueryTool
from app.ai.tools.mcp.base import MCPTool
from app.models.organization import Organization
from app.models.query import Query
from app.models.report import Report
from app.models.user import User
from app.models.visualization import Visualization

logger = logging.getLogger(__name__)


class MCPReadQueryInput(BaseModel):
    query_id: Optional[str] = Field(default=None, description="The query's id, from create_data.")
    visualization_id: Optional[str] = Field(
        default=None, description="Or the id of a chart that shows it (create_data, run_completion, get_artifact).",
    )
    params: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Values for the query's declared parameters ({name: value}): runs the saved code with them. "
            "Omit to read the saved rows; the result lists the parameters it accepts."
        ),
    )
    refresh: bool = Field(default=False, description="Run the saved code again instead of reading saved rows.")
    offset: int = Field(default=0, ge=0, description="First row to return; continue from page.next_offset.")
    limit: int = Field(default=PAGE_DEFAULT_LIMIT, ge=1, le=PAGE_MAX_LIMIT, description="Rows per page.")

    @model_validator(mode="after")
    def _one_target(self):
        if bool(self.query_id) == bool(self.visualization_id):
            raise ValueError("Pass exactly one of query_id or visualization_id.")
        return self


class ReadQueryMCPTool(MCPTool):
    name = "read_query"
    # Runs saved read-only code; saves no new version and changes no dashboard.
    read_only_hint = True
    description = (
        "Read a query already saved in a report: its rows (page by page), code and parameters. Pass "
        "params to run the same query for other values (another region, customer or period); the saved "
        "query and its dashboards do not change. Only values the query declares as parameters can "
        "vary: create_data declares none, so for a reusable query ask run_completion for one with "
        "that value as a parameter."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return MCPReadQueryInput.model_json_schema()

    def result_is_error(self, result: Any) -> bool:
        return isinstance(result, dict) and result.get("success") is False

    async def _find(self, db: AsyncSession, data: MCPReadQueryInput, user: User, organization: Organization):
        """(query id, report) when the caller may read it, else None. A
        published dashboard's copy belongs to no conversation: not found."""
        from app.services.bow_source_access import can_read, report_access
        from app.services.file_access_service import CONVERSATION_OR_ARTIFACT, user_can_view_report
        from app.services.row_owner import query_report_id

        stmt = select(Query).options(lazyload("*")).where(
            Query.organization_id == str(organization.id),
            Query.artifact_release_id.is_(None),
            Query.deleted_at.is_(None),
        )
        if data.query_id:
            stmt = stmt.where(Query.id == data.query_id)
        else:
            stmt = stmt.join(Visualization, Visualization.query_id == Query.id).where(
                Visualization.id == data.visualization_id,
                Visualization.artifact_release_id.is_(None),
                Visualization.deleted_at.is_(None),
            )
        query = (await db.execute(stmt)).scalar_one_or_none()
        report_id = await query_report_id(db, query) if query is not None else None
        if not report_id:
            return None
        report = (await db.execute(
            select(Report).options(lazyload("*")).where(
                Report.id == str(report_id), Report.organization_id == str(organization.id),
                Report.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if report is None or not await user_can_view_report(
            db, user, organization, report, CONVERSATION_OR_ARTIFACT,
        ):
            return None
        if not await can_read(db, await report_access(db, report_id), user):
            return None
        if str(report.user_id) == str(user.id):
            from app.services.folder_service import can_read_folder_output
            if not await can_read_folder_output(db, report, user):
                return None
        return str(query.id), report

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        from app.ai.tools.mcp.app_tools import _reader_sees_code
        from app.core.permissions_decorator import require_org_permission
        from app.services.viewer_data_policy import org_has_company_policy

        data = MCPReadQueryInput(**args)
        await require_org_permission(db, str(user.id), str(organization.id), "view_reports")
        found = None
        if not await org_has_company_policy(db, organization.id):
            found = await self._find(db, data, user, organization)
        if found is None:
            return {"success": False,
                    "error_message": f"Query {data.query_id or data.visualization_id} not found."}
        query_id, report = found
        # Read before a run: its own commits expire the ORM rows.
        report_id, organization_id = str(report.id), str(organization.id)
        is_owner = str(report.user_id) == str(user.id)

        settings = await organization.get_settings(db)
        try:
            show_rows = settings.get_config("allow_llm_see_data").value is not False
        except Exception:
            show_rows = True
        show_code = show_rows and await _reader_sees_code(db, user, organization_id)
        runtime = {"db": db, "user": user, "organization": organization, "settings": settings}

        # The saved query: always read, so a run also returns its code and parameters.
        reads_saved_rows = not (data.params or data.refresh)
        saved = await self._run(ReadQueryTool(), {
            "query_ids": [query_id], "offset": data.offset, "limit": data.limit,
        } if reads_saved_rows else {"query_ids": [query_id]},
            # Rows past the saved ones are fetched by re-running: the owner's only.
            {**runtime, "report": report if is_owner else None})
        entry = (saved.get("results") or [{}])[0]

        from app.settings.config import settings as app_settings
        result: Dict[str, Any] = {
            "success": True,
            "query_id": query_id,
            "visualization_id": entry.get("visualization_id") or data.visualization_id,
            "report_id": report_id,
            "title": entry.get("title"),
            "code": entry.get("code") if show_code else None,
            "parameters": entry.get("parameters") or [],
            "applied_params": entry.get("applied_params"),
            "url": f"{app_settings.bow_config.base_url}/sessions/{report_id}",
        }
        if reads_saved_rows:
            if entry.get("error"):
                return {**result, "success": False, "error_message": entry["error"]}
            return {**result, "source": "saved", "page": entry.get("page")}

        run = await self._run(RunQueryTool(), {
            "query_id": query_id, "params": data.params, "force_refresh": data.refresh,
        }, {**runtime, "report": report})
        await self._audit(db, organization_id, user, query_id, run)
        result["applied_params"] = run.get("applied_params")
        if not run.get("success"):
            missing: List[Dict[str, Any]] = run.get("missing_params") or []
            message = run.get("error") or (
                "Values needed for: " + ", ".join(m["name"] for m in missing) + ". Ask the user."
                if missing else "The query could not be run."
            )
            return {**result, "success": False, "error_message": message, "missing_params": missing or None}

        grid = run.get("data") or {}
        rows = grid.get("rows") or []
        total = (grid.get("info") or {}).get("total_rows")
        # What this run returned can be paged; a total beyond it is reported, not paged.
        page = build_page(rows[data.offset: data.offset + data.limit], _snapshot_columns(grid),
                          offset=data.offset, limit=data.limit, total_rows=len(rows),
                          source="run", show_rows=show_rows)
        if isinstance(total, int) and total > len(rows):
            page["query_total_rows"] = total
        return {**result, "source": "cache" if run.get("cached") else "run", "page": page}

    @staticmethod
    async def _run(tool, tool_input: Dict[str, Any], runtime: Dict[str, Any]) -> Dict[str, Any]:
        async for event in tool.run_stream(tool_input, runtime):
            if event.type == "tool.end":
                return event.payload.get("output") or {}
            if event.type == "tool.error":
                return {"success": False, "error": event.payload.get("error")}
        return {}

    @staticmethod
    async def _audit(db: AsyncSession, organization_id: str, user: User, query_id: str, run: Dict[str, Any]) -> None:
        """The same evidence the web's run route leaves (query.executed)."""
        if run.get("missing_params"):
            return  # nothing ran
        try:
            from app.ee.audit.service import audit_service
            ok = bool(run.get("success"))
            await audit_service.log(
                db=db, organization_id=organization_id, action="query.executed", user_id=str(user.id),
                resource_type="query", resource_id=query_id,
                details={"mode": "viewer", "channel": "mcp", "observation": "executed",
                         "row_count": len((run.get("data") or {}).get("rows") or []) if ok else None},
                outcome="success" if ok else "failure", failure_reason=None if ok else run.get("error"), actor=user,
            )
        except Exception:
            logger.debug("query.executed audit failed", exc_info=True)
