"""MCP Tool: create_file_upload - put a file from the client into a report.

MCP has no way to carry a file's bytes, and pasting them into a tool call
would push them through the model. This hands out a link the client PUTs the
file to instead (routes/file.py, upload_with_link). The link is good for one
file in one report, for a few minutes, and only while its owner could still
upload that file in the web app.
"""

import mimetypes
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp.base import MCPTool
from app.core.file_tokens import UPLOAD_MAX_BYTES, UPLOAD_TTL_SECONDS, mint_upload_token
from app.models.organization import Organization
from app.models.user import User


class CreateFileUploadInput(BaseModel):
    report_id: str = Field(..., description="Your report to add the file to (create_report makes one).")
    filename: str = Field(
        ..., min_length=1, max_length=200, description="The file's name with its extension, e.g. 'q3-sales.xlsx'.",
    )


class CreateFileUploadMCPTool(MCPTool):
    name = "create_file_upload"
    read_only_hint = False
    destructive_hint = False
    description = (
        "Get a link to upload one file (spreadsheet, CSV, PDF, image...) from the user's side into a "
        "report. Send the file's bytes to upload_url with an HTTP PUT, then pass file_id in "
        "run_completion's file_ids with the same report_id. Needs a client that can make HTTP requests; "
        "without one, ask the user to attach the file in Bag of Words. The link works once and expires "
        "in minutes: do not show it to anyone else."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return CreateFileUploadInput.model_json_schema()

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        from app.core.permissions_decorator import require_org_permission
        from app.settings.config import settings

        data = CreateFileUploadInput(**args)
        await require_org_permission(db, str(user.id), str(organization.id), "manage_files")
        report = await self._load_report(db, data.report_id, user, organization)

        file_id = str(uuid.uuid4())
        token = mint_upload_token(
            file_id, organization_id=str(organization.id), user_id=str(user.id),
            report_id=str(report.id), filename=data.filename,
        )
        url = f"{settings.bow_config.base_url.rstrip('/')}/api/files/uploads/{file_id}?token={token}"
        return {
            "success": True,
            "file_id": file_id,
            "report_id": str(report.id),
            "upload_url": url,
            "method": "PUT",
            "content_type": mimetypes.guess_type(data.filename)[0] or "application/octet-stream",
            "max_bytes": UPLOAD_MAX_BYTES,
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=UPLOAD_TTL_SECONDS)).isoformat(),
            "example": f"curl -fsS -T <path to the file> '{url}'",
        }
