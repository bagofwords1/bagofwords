"""MCP Tool: get_server_info — which Bag of Words release this server runs.

The initialize handshake already carries the version in ``serverInfo``, but a
client keeps that to itself: the model never sees it. This tool lets the model
answer "which version are we on?" and say what changed in that release.
"""

from typing import Any, Dict

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp.base import MCPTool
from app.models.organization import Organization
from app.models.user import User
from app.schemas.mcp import MCPGetServerInfoInput, MCPGetServerInfoOutput
from app.settings.config import settings


class GetServerInfoMCPTool(MCPTool):
    """Return the running Bag of Words version and its release notes."""

    name = "get_server_info"
    read_only_hint = True
    destructive_hint = False
    description = (
        "Get the version of the Bag of Words server you are connected to, with the "
        "release notes of that version when they are available. Use it when the user "
        "asks which version is running or what is new in it."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return MCPGetServerInfoInput.model_json_schema()

    async def execute(
        self,
        args: Dict[str, Any],
        db: AsyncSession,
        user: User,
        organization: Organization,
    ) -> Dict[str, Any]:
        # Imported here: routes.changelog pulls in FastAPI routing, which the
        # tool registry should not load at import time.
        from app.routes.changelog import _load_changelog

        version = settings.PROJECT_VERSION
        release = next(
            (v for v in _load_changelog()["versions"] if v["version"] == version),
            None,
        )
        return MCPGetServerInfoOutput(
            name="bagofwords",
            version=version,
            release_date=release["date"] if release else None,
            release_notes=release["entries"] if release else [],
        ).model_dump()
