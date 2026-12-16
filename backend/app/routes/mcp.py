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
from fastapi.responses import JSONResponse, Response
from starlette.responses import StreamingResponse
from app.streaming.delivery import NO_BUFFER_HEADERS
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel

from app.core.auth import current_user, _jwt_current_user, api_key_header
from app.dependencies import get_async_db, require_mcp_enabled, get_current_organization, resolve_organization
from app.models.user import User
from app.models.organization import Organization
from app.ai.tools.mcp import get_mcp_tool, list_mcp_tools
from app.ai.tools.mcp.base import bind_jsonrpc_id, bind_progress_sink
from app.ai.tools.mcp import tasks as mcp_tasks
from app.ai.tools.mcp import skill_server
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
# The name this server reports to MCP clients (serverInfo.name). Clients key a
# server by its URL and by the name in their own config, never by this, so
# configs written as "bagofwords" keep working.
MCP_SERVER_NAME = "bow"
MCP_SERVER_INFO = {"name": MCP_SERVER_NAME, "title": "Bag of Words", "version": settings.PROJECT_VERSION}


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


async def _visible_tools(db: AsyncSession, user: User, organization: Organization) -> list[dict]:
    """The tools this caller may see: every tool (model + app-only, so MCP Apps
    can call app-only tools) minus those whose permission they hold nowhere.

    Shared by tools/list and the skills a caller is offered, so a skill is never
    listed for someone who cannot use its tools.
    """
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
    return tools


async def _visible_tool_names(db: AsyncSession, user: User, organization: Organization) -> set[str]:
    return {t["name"] for t in await _visible_tools(db, user, organization)}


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
    # MCP tasks (2025-11-25): tools that declare execution.taskSupport can be
    # called as tasks; see app/ai/tools/mcp/tasks.py.
    "tasks": {
        "list": {},
        "cancel": {},
        "requests": {"tools": {"call": {}}},
    },
}

# Seconds without a tool's own progress after which a call that asked for
# progress gets a generic "still working" notification.
PROGRESS_HEARTBEAT_SECONDS = 15.0

# In-flight tools/call requests on this worker, for notifications/cancelled:
# (user id, JSON-RPC request id) -> the tool's asyncio task. Stateless HTTP
# sends the cancellation as its own POST, which reaches this worker only when
# the client's connection stays on it; elsewhere it is a no-op, as the spec
# allows (cancellation is best effort).
_INFLIGHT_CALLS: dict[tuple[str, str], "asyncio.Task"] = {}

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
    {
        "uri": "ui://bagofwords/completion",
        "name": "Run Viewer",
        "mimeType": "text/html;profile=mcp-app",
    },
]

# Cache for loaded HTML bundles
_html_bundle_cache: dict[str, str] = {}


_ALLOWED_BUNDLE_NAMES = {"mcp-artifact-app", "mcp-visualization-app", "mcp-completion-app", "artifact-sandbox"}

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
        if "text/x-bow-lib" in attrs:
            return match.group(0)  # deferred: filled by _inline_lib below
        src_match = re.search(r'(?<![\w-])src="(/libs/[^"]+)"', attrs)
        if not src_match:
            return match.group(0)
        # Cache-busting query strings (?v=11) name the same file.
        rel_path = src_match.group(1).split("?", 1)[0].lstrip("/")
        # Resolve relative to the HTML file's parent (frontend/public/)
        lib_path = os.path.normpath(os.path.join(html_dir, rel_path))
        if not os.path.isfile(lib_path):
            logger.warning("MCP bundle '%s': vendored lib not found at %s", name, lib_path)
            return match.group(0)  # keep original tag as fallback
        with open(lib_path, "r", encoding="utf-8") as lf:
            js_content = lf.read()
        return f"<script>{js_content}</script>"

    content = re.sub(r"<script\b([^>]*\bsrc=\"/libs/[^\"]+\"[^>]*)>\s*</script>", _inline_script, content)

    # Libraries a bundle runs later (after its data arrives) are declared as
    # inert <script type="text/x-bow-lib" data-src="/libs/..."> blocks: fill
    # them here, and the app runs the text when it needs it.
    def _inline_lib(match: re.Match) -> str:
        rel_path = match.group(1).lstrip("/")
        lib_path = os.path.normpath(os.path.join(html_dir, rel_path))
        if not lib_path.startswith(os.path.join(os.path.normpath(html_dir), "libs") + os.sep) or not os.path.isfile(lib_path):
            logger.warning("MCP bundle '%s': deferred lib not found at %s", name, lib_path)
            return match.group(0)
        with open(lib_path, "r", encoding="utf-8") as lf:
            js_content = lf.read()
        return f'<script type="text/x-bow-lib" data-src="{match.group(1)}">{js_content}</script>'

    content = re.sub(
        r'<script type="text/x-bow-lib" data-src="(/libs/[A-Za-z0-9_.\-/]+\.js)"></script>', _inline_lib, content,
    )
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

    if request.method.startswith("notifications/"):
        # Notifications get no JSON-RPC response (202 Accepted, per the
        # Streamable HTTP transport).
        if request.method == "notifications/cancelled":
            request_id = (request.params or {}).get("requestId")
            inflight = _INFLIGHT_CALLS.get((str(user.id), str(request_id)))
            if inflight is not None and not inflight.done():
                logger.info("MCP request id=%r cancelled by the client", request_id)
                inflight.cancel()
        return Response(status_code=202, headers={"MCP-Protocol-Version": MCP_PROTOCOL_VERSION})

    if request.method == "initialize":
        params = request.params or {}
        version = negotiate_protocol_version(params.get("protocolVersion"))
        capabilities: dict[str, Any] = dict(MCP_CAPABILITIES)
        # Extensions are opt-in: only a client that declares the Skills
        # extension (SEP-2640) is told the server speaks it. Others see the
        # exact capabilities they always did.
        if skill_server.client_wants_skills(params):
            capabilities["extensions"] = {skill_server.SKILLS_EXTENSION: {}}
        result: dict[str, Any] = {
            "protocolVersion": version,
            "serverInfo": MCP_SERVER_INFO,
            "capabilities": capabilities,
        }
        # InitializeResult.instructions exists from 2025-03-26 on.
        if version >= "2025-03-26":
            result["instructions"] = skill_server.server_instructions(
                await _visible_tool_names(db, user, organization)
            )
        return _mcp_response(jsonrpc_response(request.id, result), protocol_version=version)

    elif request.method == "skills/list":
        visible = await _visible_tool_names(db, user, organization)
        return _mcp_response(jsonrpc_response(request.id, skill_server.list_result(visible)))

    elif request.method == "skills/get":
        uri = (request.params or {}).get("uri")
        found = skill_server.get_result(uri, await _visible_tool_names(db, user, organization))
        if found is None:
            return _mcp_response(jsonrpc_error(request.id, -32602, f"Unknown skill: {uri}"))
        return _mcp_response(jsonrpc_response(request.id, found))

    elif request.method == "tools/list":
        tools = await _visible_tools(db, user, organization)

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
            if tool.get("execution"):
                entry["execution"] = tool["execution"]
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

        def _call_result(result: Any) -> dict:
            text = json.dumps(result, default=str)
            out = {
                "content": [{"type": "text", "text": text}],
                "isError": bool(tool.result_is_error(result)),
            }
            if isinstance(result, dict):
                # Same object, typed: MCP Apps and newer clients read this
                # rather than re-parsing the text block.
                out["structuredContent"] = json.loads(text)
            return out

        # Task-augmented call (MCP tasks): start the work and answer at once
        # with the task; the client polls tasks/get and fetches tasks/result.
        task_params = params.get("task")
        if task_params is not None:
            if not getattr(tool, "task_support", None):
                return _mcp_response(jsonrpc_error(
                    request.id, -32601, f"Tool {tool_name} does not support task execution",
                ))
            try:
                task = await tool.start_task(arguments, db, user, organization)
            except Exception as e:
                logger.error("MCP tools/call %r id=%r task start failed: %s", tool_name, log_id, describe_for_log(e))
                detail = getattr(e, "detail", None) or str(e)
                return _mcp_response(jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": str(detail)}],
                    "isError": True,
                }))
            ttl = task_params.get("ttl") if isinstance(task_params, dict) else None
            if isinstance(ttl, int) and ttl > 0:
                task["ttl"] = ttl
            logger.info("MCP tools/call %r id=%r started task %s", tool_name, log_id, task.get("taskId"))
            return _mcp_response(jsonrpc_response(request.id, {"task": task}))

        progress_token = (params.get("_meta") or {}).get("progressToken")
        inflight_key = (str(user.id), str(request.id)) if request.id is not None else None

        if not use_sse:
            # Non-streaming fallback: return plain JSON as before (no channel
            # for progress notifications).
            tool_task = asyncio.create_task(tool.execute(arguments, db, user, organization))
            if inflight_key:
                _INFLIGHT_CALLS[inflight_key] = tool_task
            try:
                result = await tool_task
                return _mcp_response(jsonrpc_response(request.id, _call_result(result)))
            except asyncio.CancelledError:
                if tool_task.cancelled():
                    # Cancelled by the client: no response is expected.
                    return Response(status_code=202, headers={"MCP-Protocol-Version": MCP_PROTOCOL_VERSION})
                raise
            except Exception as e:
                logger.error("MCP tools/call %r id=%r failed: %s", tool_name, log_id, describe_for_log(e))
                return _mcp_response(jsonrpc_response(request.id, {
                    "content": [{"type": "text", "text": str(e)}],
                    "isError": True,
                }))
            finally:
                if inflight_key:
                    _INFLIGHT_CALLS.pop(inflight_key, None)

        # SSE streaming: progress notifications (when the client sent a
        # progressToken) and keepalives while the tool executes, then the result.
        async def _sse_tool_stream():
            loop = asyncio.get_running_loop()
            progress_queue: asyncio.Queue = asyncio.Queue()

            async def _sink(message: str, progress: Optional[float], total: Optional[float]) -> None:
                progress_queue.put_nowait((message, progress, total))

            # The tool's task copies this context, sink included.
            bind_progress_sink(_sink if progress_token is not None else None)
            tool_task = asyncio.create_task(tool.execute(arguments, db, user, organization))
            bind_progress_sink(None)
            if inflight_key:
                _INFLIGHT_CALLS[inflight_key] = tool_task

            sent = 0.0
            started = last_progress = loop.time()

            def _progress_event(message: str, progress: Optional[float], total: Optional[float]) -> str:
                nonlocal sent, last_progress
                # progress must increase with every notification (spec).
                sent = max(sent + 1, float(progress)) if progress is not None else sent + 1
                note_params = {"progressToken": progress_token, "progress": sent, "message": message}
                if total is not None and total >= sent:
                    note_params["total"] = total
                last_progress = loop.time()
                note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": note_params}
                return f"event: message\ndata: {json.dumps(note)}\n\n"

            try:
                while True:
                    if tool_task.done() and progress_queue.empty():
                        break
                    getter = asyncio.ensure_future(progress_queue.get())
                    done, _ = await asyncio.wait({tool_task, getter}, timeout=5.0,
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if getter in done:
                        yield _progress_event(*getter.result())
                        continue
                    getter.cancel()
                    if tool_task.done():
                        continue
                    if progress_token is not None and loop.time() - last_progress >= PROGRESS_HEARTBEAT_SECONDS:
                        yield _progress_event(f"Still working ({int(loop.time() - started)}s)", None, None)
                    else:
                        # SSE comment: ignored by every client, keeps the connection alive.
                        yield ": keepalive\n\n"

                if tool_task.cancelled():
                    # Cancelled by the client (notifications/cancelled): no response.
                    return
                result = tool_task.result()
                final_response = jsonrpc_response(request.id, _call_result(result))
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
            finally:
                if inflight_key and _INFLIGHT_CALLS.get(inflight_key) is tool_task:
                    _INFLIGHT_CALLS.pop(inflight_key, None)

        return StreamingResponse(
            _sse_tool_stream(),
            media_type="text/event-stream",
            headers={**NO_BUFFER_HEADERS, "MCP-Protocol-Version": MCP_PROTOCOL_VERSION},
        )

    elif request.method in ("tasks/get", "tasks/cancel", "tasks/list"):
        handler = {
            "tasks/get": mcp_tasks.get_task,
            "tasks/cancel": mcp_tasks.cancel_task,
            "tasks/list": mcp_tasks.list_tasks,
        }[request.method]
        try:
            result = await handler(db, request.params, user, organization)
        except mcp_tasks.TaskError as e:
            return _mcp_response(jsonrpc_error(request.id, e.code, e.message))
        return _mcp_response(jsonrpc_response(request.id, result))

    elif request.method == "tasks/result":
        # Blocks until the task ends. The request session is released first:
        # the wait polls with short sessions of its own.
        from app.dependencies import async_session_maker
        try:
            await db.commit()
        except Exception:
            pass
        await db.close()
        accept_header = raw_request.headers.get("accept", "")
        waiter = asyncio.create_task(
            mcp_tasks.task_result(async_session_maker, request.params, user, organization)
        )

        def _result_message(task: "asyncio.Task") -> dict:
            try:
                return jsonrpc_response(request.id, task.result())
            except mcp_tasks.TaskError as e:
                return jsonrpc_error(request.id, e.code, e.message)

        if "text/event-stream" not in accept_header:
            try:
                await asyncio.wait({waiter})
            finally:
                if not waiter.done():
                    waiter.cancel()
            return _mcp_response(_result_message(waiter))

        async def _sse_result_stream():
            try:
                while not waiter.done():
                    done, _ = await asyncio.wait({waiter}, timeout=5.0)
                    if not done:
                        yield ": keepalive\n\n"
                yield f"event: message\ndata: {json.dumps(_result_message(waiter))}\n\n"
            finally:
                if not waiter.done():
                    waiter.cancel()

        return StreamingResponse(
            _sse_result_stream(),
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
            "ui://bagofwords/completion": "mcp-completion-app",
        }

        if isinstance(uri, str) and uri.startswith(skill_server.SKILL_URI_PREFIX):
            skill_file = skill_server.read_file(uri, await _visible_tool_names(db, user, organization))
            if skill_file is None:
                return _mcp_response(jsonrpc_error(request.id, -32602, f"Unknown resource URI: {uri}"))
            return _mcp_response(jsonrpc_response(request.id, {
                "contents": [{"uri": uri, "mimeType": skill_file.mime_type, "text": skill_file.text}],
            }))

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
