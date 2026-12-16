"""MCP API routes - Model Context Protocol implementation.

Provides a JSON-RPC 2.0 endpoint for Claude, Cursor, and other MCP-compatible clients.
Based on the MCP Streamable HTTP transport specification.

Authentication:
  - API key: Authorization: Bearer bow_<key> or X-API-Key header (Claude Code, Cursor)
  - OAuth 2.1: Authorization: Bearer bow_oauth_<token> (Claude Web)
Organization is derived from the API key or OAuth token.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
from typing import Any, Optional, Union, Tuple

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import JSONResponse
from starlette.responses import StreamingResponse
from app.streaming.delivery import NO_BUFFER_HEADERS
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel

from app.core.auth import current_user, _jwt_current_user, api_key_header
from app.dependencies import get_async_db, require_mcp_enabled, get_current_organization, resolve_organization
from app.models.user import User
from app.models.organization import Organization
from app.ai.tools.mcp import get_mcp_tool, list_mcp_tools
from app.ai.tools.mcp.base import bind_jsonrpc_id
from app.errors import AppError
from app.errors.redact import describe_for_log
from app.settings.config import settings

logger = logging.getLogger(__name__)

# Versions this server speaks over the initialize handshake, newest first.
# 2026-07-28 is not listed: it drops initialize for per-request metadata.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MCP_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

# serverInfo of the initialize handshake (and GET /mcp): the BOW release this
# server runs, so a client can tell which version it is connected to.
MCP_SERVER_INFO = {"name": "bagofwords", "version": settings.PROJECT_VERSION}


def negotiate_protocol_version(requested: Any) -> str:
    """Pick the version to answer an initialize with (MCP lifecycle spec).

    A supported requested version is echoed back; anything else (missing,
    unknown, not a string) gets our latest, and the client decides whether
    it can continue.
    """
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return MCP_PROTOCOL_VERSION


def _resource_metadata_url(request: Request) -> str:
    """Build the well-known URL for the WWW-Authenticate header."""
    from app.core.base_url import derive_mcp_base_url
    return f"{derive_mcp_base_url(request)}/.well-known/oauth-protected-resource"


async def mcp_auth(
    request: Request,
    jwt_user: Optional[User] = Depends(_jwt_current_user),
    api_key: Optional[str] = Depends(api_key_header),
    db: AsyncSession = Depends(get_async_db),
) -> Tuple[User, Organization]:
    """Authenticate MCP requests via JWT, API key, or OAuth access token.

    Returns (user, organization). On failure, raises 401 with WWW-Authenticate
    header pointing to the OAuth protected resource metadata.
    """
    async def _authed(user: User, org: Organization, programmatic: bool = True) -> Tuple[User, Organization]:
        if programmatic:
            # An API key or OAuth token: an app user holding `access_api`
            # passes the workspace check below (a login session does not).
            from app.core.request_origin import mark_programmatic_request
            mark_programmatic_request()
            # A session cookie tried first (step 1) may have memoized this
            # user's permissions as an app user's, without the baseline.
            from app.core.permission_resolver import invalidate_rbac_memo
            invalidate_rbac_memo(db, str(user.id), str(org.id))
        # Same membership invariant as the HTTP org dependency: a principal that
        # is no longer bound to the org (removed member) can't act via MCP even
        # with a still-valid JWT / API key / OAuth token. Service accounts pass
        # via their ServiceAccount row.
        from app.core.permission_resolver import assert_principal_belongs_to_org
        await assert_principal_belongs_to_org(db, user, org.id)
        # MCP is the workspace: an app user (no access_workspace) is refused,
        # unless their roles carry `access_api` and this is a key or token.
        from app.core.workspace_access import assert_workspace_access
        await assert_workspace_access(db, user, str(org.id))
        # Same as get_current_organization: the organization this request is
        # for, read by response schemas and organization-context guards.
        from app.core.request_org import set_request_organization_id
        set_request_organization_id(str(org.id))
        return user, org

    # 1. Try JWT
    session_refusal = None
    if jwt_user is not None:
        try:
            org = await resolve_organization(request, db)
            return await _authed(jwt_user, org, programmatic=False)
        except HTTPException:
            pass
        except AppError as refusal:
            # The session is refused (an app user: no workspace). A key or
            # token sent alongside it may still carry `access_api`; if none
            # does, this refusal is the answer.
            session_refusal = refusal

    # 2. Try API key from X-API-Key header
    if api_key and api_key.startswith("bow_") and not api_key.startswith("bow_oauth_"):
        from app.services.api_key_service import ApiKeyService
        svc = ApiKeyService()
        user = await svc.get_user_by_api_key(db, api_key)
        if user:
            org = await svc.get_organization_by_api_key(db, api_key)
            if org:
                return await _authed(user, org)

    # 3. Try Bearer token from Authorization header
    auth_header = request.headers.get("Authorization", "")
    token_was_provided = False
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
        token_was_provided = bool(token)

        # 3a. OAuth access token
        if token.startswith("bow_oauth_"):
            from app.services.oauth_server_service import OAuthServerService
            svc = OAuthServerService()
            context = await svc.validate_access_token_context(db, token, required_scope="mcp")
            if context:
                from app.core.request_origin import OAUTH_APP, set_origin

                set_origin(OAUTH_APP, str(context.client.id))
                return await _authed(context.user, context.organization)
            # No token characters: past the public bow_oauth_ prefix they are
            # secret. A short sha256 fingerprint matches repeated failures of
            # one token without revealing any of it.
            fingerprint = hashlib.sha256(token.encode()).hexdigest()[:8]
            logger.warning("MCP OAuth token validation failed (token fp=%s)", fingerprint)

        # 3b. API key via Bearer
        if token.startswith("bow_") and not token.startswith("bow_oauth_"):
            from app.services.api_key_service import ApiKeyService
            svc = ApiKeyService()
            user = await svc.get_user_by_api_key(db, token)
            if user:
                org = await svc.get_organization_by_api_key(db, token)
                if org:
                    return await _authed(user, org)

    if session_refusal is not None:
        raise session_refusal

    # No valid auth — return 401 with OAuth metadata
    resource_url = _resource_metadata_url(request)
    # Include error="invalid_token" when a token was provided but failed validation
    # so the client knows to refresh rather than re-authorize from scratch (RFC 6750 §3.1)
    if token_was_provided:
        www_auth = f'Bearer resource_metadata="{resource_url}", error="invalid_token", error_description="The access token is invalid or expired"'
    else:
        www_auth = f'Bearer resource_metadata="{resource_url}"'
    raise HTTPException(
        status_code=401,
        detail="Not authenticated",
        headers={
            "WWW-Authenticate": www_auth,
        },
    )


def _check_mcp_enabled(organization: Organization):
    """Raise 403 if MCP is not enabled for the organization."""
    if not organization.settings:
        raise HTTPException(status_code=403, detail="MCP integration is not enabled for this organization")
    mcp_config = organization.settings.get_config("mcp_enabled")
    if not mcp_config or not getattr(mcp_config, "value", False):
        raise HTTPException(status_code=403, detail="MCP integration is not enabled for this organization")


def _mcp_response(
    content: Any, status_code: int = 200, protocol_version: str = MCP_PROTOCOL_VERSION
) -> JSONResponse:
    """Create a JSONResponse with MCP-Protocol-Version header."""
    response = JSONResponse(content, status_code=status_code)
    response.headers["MCP-Protocol-Version"] = protocol_version
    return response


router = APIRouter(tags=["mcp"])


async def _holds_permission_anywhere(db: AsyncSession, user: User, organization: Organization, permission: str) -> bool:
    """True if the user holds ``permission`` org-wide or on at least one agent."""
    from app.core.permission_resolver import get_ds_ids_with_permission
    is_org_wide, ds_ids = await get_ds_ids_with_permission(db, str(user.id), str(organization.id), permission)
    if is_org_wide or ds_ids:
        return True
    if permission in {"manage_evals", "manage_instructions"}:
        from app.core.permission_resolver import resolve_permissions
        rights = await resolve_permissions(db, user.id, organization.id)
        return rights.has_any_resource_permission(permission, "folder")
    return False


class JsonRpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: Optional[Union[str, int]] = None
    method: str
    params: Optional[dict] = None


def jsonrpc_response(id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": id, "result": result}


def jsonrpc_error(id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}


MCP_CAPABILITIES = {
    "tools": {},
    "resources": {},
}

# UI resource definitions for MCP Apps
MCP_UI_RESOURCES = [
    {
        "uri": "ui://bagofwords/visualization",
        "name": "Visualization Viewer",
        "mimeType": "text/html;profile=mcp-app",
    },
    {
        "uri": "ui://bagofwords/artifact",
        "name": "Artifact Viewer",
        "mimeType": "text/html;profile=mcp-app",
    },
]

# Cache for loaded HTML bundles
_html_bundle_cache: dict[str, str] = {}


_ALLOWED_BUNDLE_NAMES = {"mcp-artifact-app", "mcp-visualization-app", "artifact-sandbox"}

# Stamped into every bundle delivered as ui:// resource text. The shells only
# start their postMessage runtime when it is present, so the copy served by URL
# from the app origin (which an attacker page could frame) stays inert.
MCP_HOST_DELIVERED_MARKER = "<script>window.__BOW_MCP_HOST_DELIVERED__=true;</script>"


def _stamp_host_delivered(content: str) -> str:
    match = re.search(r"<head\b[^>]*>", content, flags=re.IGNORECASE)
    if match:
        return content[: match.end()] + MCP_HOST_DELIVERED_MARKER + content[match.end():]
    return MCP_HOST_DELIVERED_MARKER + content


def _load_html_bundle(name: str) -> str:
    """Load an MCP App HTML bundle from the frontend/public directory.

    MCP app HTML is delivered as a string and rendered in a sandboxed iframe
    (srcdoc / blob:), so external script URLs won't resolve.  This function
    inlines any ``<script src="/libs/...">`` references by reading the vendored
    JS file and replacing the tag with an inline ``<script>`` block.
    """
    # Restrict to a known set of bundle names so the URL parameter can't be
    # used to read arbitrary files via path traversal. Re-validate with a
    # strict regex right before any file operation so static analysers can see
    # the sanitisation at the sink.
    if name not in _ALLOWED_BUNDLE_NAMES or not re.fullmatch(r"[a-z0-9\-]+", name):
        return f"<html><body>MCP App bundle '{name}' not found.</body></html>"

    if name in _html_bundle_cache:
        return _html_bundle_cache[name]

    # Try multiple paths: production SPA dist (where `nuxt generate` output
    # lands in the Docker image), legacy .output/public (for local dev where
    # `yarn generate` was run directly), then source frontend/public.
    candidates: list[str] = []
    dist_dir = os.environ.get("FRONTEND_DIST_DIR")
    if dist_dir:
        candidates.append(os.path.join(dist_dir, f"{name}.html"))
    candidates.extend([
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "frontend", ".output", "public", f"{name}.html"),
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "frontend", "public", f"{name}.html"),
    ])

    content: str | None = None
    html_dir: str | None = None
    for path in candidates:
        resolved = os.path.realpath(path)
        # Inline path-traversal guard at the sink (Snyk python/PT). The bundle
        # filename must match the allow-listed name and the resolved path's
        # parent must be one of the known candidate directories.
        if os.path.basename(resolved) != f"{name}.html" or ".." in resolved.split(os.sep):
            continue
        if not os.path.isfile(resolved):
            continue
        with open(resolved, "r", encoding="utf-8") as f:
            content = f.read()
        html_dir = os.path.dirname(resolved)
        break

    if content is None:
        return f"<html><body>MCP App bundle '{name}' not found.</body></html>"

    # Inline /libs/ script references so the bundle is fully self-contained
    def _inline_script(match: re.Match) -> str:
        attrs = match.group(1)
        src_match = re.search(r'src="(/libs/[^"]+)"', attrs)
        if not src_match:
            return match.group(0)
        rel_path = src_match.group(1).lstrip("/")
        # Resolve relative to the HTML file's parent (frontend/public/)
        lib_path = os.path.normpath(os.path.join(html_dir, rel_path))
        if not os.path.isfile(lib_path):
            logger.warning("MCP bundle '%s': vendored lib not found at %s", name, lib_path)
            return match.group(0)  # keep original tag as fallback
        with open(lib_path, "r", encoding="utf-8") as lf:
            js_content = lf.read()
        return f"<script>{js_content}</script>"

    content = re.sub(r"<script\b([^>]*\bsrc=\"/libs/[^\"]+\"[^>]*)>\s*</script>", _inline_script, content)
    content = _stamp_host_delivered(content)

    _html_bundle_cache[name] = content
    return content


@router.get("/mcp")
async def mcp_get_endpoint(
    auth: Tuple[User, Organization] = Depends(mcp_auth),
):
    """MCP GET endpoint - returns server info."""
    _, organization = auth
    _check_mcp_enabled(organization)
    return _mcp_response({
        "jsonrpc": "2.0",
        "result": {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "serverInfo": MCP_SERVER_INFO,
            "capabilities": MCP_CAPABILITIES,
        }
    })


@router.post("/mcp")
async def mcp_endpoint(
    raw_request: Request,
    auth: Tuple[User, Organization] = Depends(mcp_auth),
    db: AsyncSession = Depends(get_async_db),
):
    """MCP JSON-RPC endpoint.

    Handles:
    - initialize: MCP initialization handshake
    - tools/list: List available tools
    - tools/call: Execute a tool
    """
    user, organization = auth
    _check_mcp_enabled(organization)

    # Logs name the request (method, tool, id) and errors by type only: the
    # body, tool arguments and error messages carry what the client sent.
    try:
        body = await raw_request.json()
    except Exception as e:
        logger.error("Failed to parse MCP request: %s", describe_for_log(e))
        return _mcp_response(jsonrpc_error(None, -32700, f"Parse error: {str(e)}"))

    try:
        request = JsonRpcRequest(**body)
    except Exception as e:
        logger.error("Invalid JSON-RPC request: %s", describe_for_log(e))
        return _mcp_response(jsonrpc_error(None, -32600, f"Invalid request: {str(e)}"))
    # The id as stored on the turn and logged (capped); responses echo request.id.
    log_id = bind_jsonrpc_id(request.id)
    logger.info("MCP request method=%r id=%r", request.method, log_id)

    if request.method == "initialize":
        version = negotiate_protocol_version((request.params or {}).get("protocolVersion"))
        return _mcp_response(jsonrpc_response(request.id, {
            "protocolVersion": version,
            "serverInfo": MCP_SERVER_INFO,
            "capabilities": MCP_CAPABILITIES,
        }), protocol_version=version)

    elif request.method == "tools/list":
        # Include all tools (model + app-only) so MCP Apps can call app-only tools
        tools = list_mcp_tools(include_app_only=True)

        # Filter tools whose required_ds_permission the user doesn't hold
        required_perms = {t["required_ds_permission"] for t in tools if t.get("required_ds_permission")}
        if required_perms:
            denied_perms: set[str] = set()
            for perm in required_perms:
                if not await _holds_permission_anywhere(db, user, organization, perm):
                    denied_perms.add(perm)
            if denied_perms:
                tools = [t for t in tools if t.get("required_ds_permission") not in denied_perms]

        # Hide send_email unless outbound email resolves for this org (AI mailbox
        # / org SMTP / global). Availability is per-org, not a startup global.
        if any(t["name"] == "send_email" for t in tools):
            from app.services.email_client_resolver import is_outbound_available
            if not await is_outbound_available(db, str(organization.id), purpose="analyst"):
                tools = [t for t in tools if t["name"] != "send_email"]

        mcp_tools = []
        for tool in tools:
            entry: dict[str, Any] = {
                "name": tool["name"],
                "description": tool["description"],
                "inputSchema": tool["input_schema"],
            }
            if "_meta" in tool:
                entry["_meta"] = tool["_meta"]
            if tool.get("annotations"):
                entry["annotations"] = tool["annotations"]
            mcp_tools.append(entry)
        return _mcp_response(jsonrpc_response(request.id, {"tools": mcp_tools}))

    elif request.method == "tools/call":
        params = request.params or {}
        tool_name = params.get("name")
        arguments = params.get("arguments", {})

        if not tool_name:
            return _mcp_response(jsonrpc_error(request.id, -32602, "Missing tool name"))

        tool_class = get_mcp_tool(tool_name)
        if not tool_class:
            return _mcp_response(jsonrpc_error(request.id, -32602, f"Unknown tool: {tool_name}"))

        # Check if client supports SSE streaming
        accept_header = raw_request.headers.get("accept", "")
        use_sse = "text/event-stream" in accept_header
        logger.info("MCP tools/call %r id=%r use_sse=%s", tool_name, log_id, use_sse)

        tool = tool_class()

        # Same gate as tools/list, enforced at call time: hiding a tool is not
        # access control, a client can call any name it likes. Each tool still
        # checks the specific agent/instruction it's handed.
        required = tool.required_ds_permission
        if required and not await _holds_permission_anywhere(db, user, organization, required):
            logger.warning("MCP tools/call %s refused for user %s: lacks %s", tool_name, user.id, required)
            return _mcp_response(jsonrpc_response(request.id, {
                "content": [{"type": "text", "text": f"Permission denied: {tool_name} needs '{required}' on at least one agent."}],
                "isError": True,
            }))

        # Per-user prompt rate limit (AI settings) for tools that run BOW's
        # agent. Checked and recorded before the tool writes anything, and
        # committed at once so a long tool run holds no lock.
        if getattr(tool, "counts_as_prompt", False):
            from app.services.rate_limit_service import RateLimitExceeded, check_prompt_rate_limit
            caller_id = str(user.id)
            try:
                await check_prompt_rate_limit(db, organization, user)
                await db.commit()
            except RateLimitExceeded as limited:
                await db.rollback()
                logger.info("MCP tools/call %r refused for user %s: prompt rate limit", tool_name, caller_id)
                return _mcp_response(jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": limited.message}],
                    "isError": True,
                    "_meta": {"error_code": limited.error_code, "retry_after": limited.retry_after,
                              "window": limited.window, "limit": limited.limit},
                }))

        if not use_sse:
            # Non-streaming fallback: return plain JSON as before
            try:
                result = await tool.execute(arguments, db, user, organization)
                return _mcp_response(jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "isError": False,
                }))
            except Exception as e:
                logger.error("MCP tools/call %r id=%r failed: %s", tool_name, log_id, describe_for_log(e))
                return _mcp_response(jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": str(e)}],
                    "isError": True,
                }))

        # SSE streaming: send progress heartbeats every 5s while tool executes
        async def _sse_tool_stream():
            tool_task = asyncio.create_task(tool.execute(arguments, db, user, organization))

            try:
                while not tool_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(tool_task), timeout=5.0)
                    except asyncio.TimeoutError:
                        # Tool still running — send SSE comment to keep connection alive.
                        # Comments are ignored by all SSE clients per spec, so this
                        # won't be mistaken for a tool result by any MCP client.
                        yield ": keepalive\n\n"

                # Tool finished — get result
                result = tool_task.result()
                final_response = jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "isError": False,
                })
                yield f"event: message\ndata: {json.dumps(final_response)}\n\n"

            except Exception as e:
                logger.error("MCP tools/call %r id=%r failed (SSE): %s", tool_name, log_id, describe_for_log(e))
                if not tool_task.done():
                    tool_task.cancel()
                error_response = jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": str(e)}],
                    "isError": True,
                })
                yield f"event: message\ndata: {json.dumps(error_response)}\n\n"

        return StreamingResponse(
            _sse_tool_stream(),
            media_type="text/event-stream",
            headers={**NO_BUFFER_HEADERS, "MCP-Protocol-Version": MCP_PROTOCOL_VERSION},
        )

    elif request.method == "resources/list":
        return _mcp_response(jsonrpc_response(request.id, {
            "resources": MCP_UI_RESOURCES,
        }))

    elif request.method == "resources/read":
        params = request.params or {}
        uri = params.get("uri", "")

        # Map UI resource URIs to HTML bundle filenames
        bundle_map = {
            "ui://bagofwords/visualization": "mcp-visualization-app",
            "ui://bagofwords/artifact": "mcp-artifact-app",
        }

        bundle_name = bundle_map.get(uri)
        if not bundle_name:
            return _mcp_response(jsonrpc_error(
                request.id, -32602, f"Unknown resource URI: {uri}"
            ))

        html_content = _load_html_bundle(bundle_name)
        return _mcp_response(jsonrpc_response(request.id, {
            "contents": [{
                "uri": uri,
                "mimeType": "text/html;profile=mcp-app",
                "text": html_content,
            }],
        }))

    else:
        return _mcp_response(jsonrpc_error(request.id, -32601, f"Method not found: {request.method}"))


# REST endpoint for testing/debugging
@router.get("/mcp/tools")
async def get_tools_rest(
    auth: Tuple[User, Organization] = Depends(mcp_auth),
):
    """REST endpoint to list MCP tools (for testing/debugging)."""
    _, organization = auth
    _check_mcp_enabled(organization)
    return {"tools": list_mcp_tools()}
