import os
import json
import uvicorn
import argparse
import uuid
import time

from tenacity import retry, stop_after_attempt, wait_exponential
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

# Disable Nagle on uvicorn's accepted sockets so SSE/WebSocket streaming
# isn't coalesced into jumpy bursts. Must run before uvicorn imports the
# protocol classes it will instantiate.
from app.core.tcp_nodelay import enable_tcp_nodelay
enable_tcp_nodelay()

# Add this before app initialization
parser = argparse.ArgumentParser()
parser.add_argument('--config', type=str, help='Path to custom config file')
args, _ = parser.parse_known_args()

# Set environment variable for config path if specified
if args.config:
    os.environ['BOW_CONFIG_PATH'] = args.config

# Process-wide TLS verification policy. Must run after --config is exported
# above (settings are built on first import) and before any other app import:
# aiohttp (pulled in by the route modules) builds and caches its SSL context
# at import, and the shared httpx context is cached on first use. Loading
# settings here imports nothing that builds a context.
from app.settings.config import settings
from app.core.tls import configure_process_tls, log_pq_key_exchange_status
configure_process_tls(strict_x509=settings.bow_config.security.tls_strict_x509)

import app.core.mime_types  # noqa: F401  Office types, on every machine

from fastapi import FastAPI, Request, Depends, Response
from fastapi.responses import RedirectResponse
from httpx_oauth.clients.google import GoogleOAuth2
from httpx_oauth.clients.openid import OpenID

from fastapi.openapi.utils import get_openapi

from app.core.auth import get_user_manager, auth_backend, create_fastapi_users, SECRET
from app.dependencies import get_db, async_session_maker
from app.schemas.user_schema import UserCreate, UserRead, UserUpdate
from app.settings.config import settings
from app.settings.logging_config import setup_logging, get_logger
from app.core.cors import init_cors
from app.core.scheduler import scheduler, try_acquire_scheduler_leader
from app.core import health as health_report
from app.core.spa import mount_spa
from app.core.swagger import mount_swagger_ui
from app.core.request_hardening import (
    ControlCharGuardMiddleware,
    traceback_pages_enabled,
    validate_id_path_params,
)
from app.models.user import User
from app.services.maintenance_service import purge_step_payloads_keep_latest_per_query
from app.data_sources.clients.qvd_client import warm_all_qvd_caches
from app.data_sources.clients.powerbi_report_server_client import warm_all_pbirs_caches
from app.data_sources.clients.pbix_client import warm_all_pbix_file_caches
from app.services.scheduled_reindex import sweep_due_reindexes
from app.services.connection_status_sweep import sweep_stale_connection_status
from app.core.otel import setup_telemetry, instrument_app
from app.ee.audit.tool_audit import start_tool_audit_worker, stop_tool_audit_worker

from app.routes import (
    dashboard,
    report,
    artifact_chat,
    project,
    test,
    query,
    visualization,
    entity,
    completion,
    completion_feedback,
    file,
    file_reference,
    organization,
    data_source,
    agent_reliability,
    review,
    notification,
    demo_data_source,
    user_profile,
    user_memory,
    llm,
    git,
    organization_settings,
    branding,
    metadata_resource,
    bow_settings,
    product_updates,
    frame_ancestors,
    external_platform,
    external_user_mapping,
    slack_webhook,
    teams_webhook,
    whatsapp_webhook,
    webhook,
    webhook_receiver,
    trigger,
    step,
    instruction,
    onboarding,
    console,
    agent_execution,
    auth as auth_routes,
    user_data_source_credentials,
    mentions,
    api_key,
    service_account,
    mcp,
    build,
    connection,
    connection_oauth,
    artifact,
    oauth_server,
    rbac,
    usage_limits,
    scheduled_prompt,
    watch,
    shared_scheduled_task,
    trigger_sharing,
    prompt as prompt_routes,
    harness as harness_routes,
    judge as judge_routes,
    secret as secret_routes,
    excel,
    agent_yaml,
    agent_bundle_import,
    eval_yaml,
    data_source_tools,
    agent_lists,
    changelog,
    app_log,
    sandbox,
)
from app.routes.oidc_auth import router as oidc_auth_router
from app.ee.routes import router as enterprise_router
from app.ee.license import get_license_info, has_feature

# Initialize logging
loggers = setup_logging()
# After logging is set up, so the line reaches the configured handlers.
log_pq_key_exchange_status()
# Settings → System logs (only when turned on): buffers log records once the
# app has started.
if settings.bow_config.system_logs.enabled:
    from app.services.app_log_service import install_log_handler  # noqa: E402
    install_log_handler()
logger = get_logger(__name__)
# Initialize OpenTelemetry if enabled (before app creation)
setup_telemetry(settings.bow_config.otel)
# Read configuration
enable_google_oauth = settings.bow_config.google_oauth.enabled
google_client_id = settings.bow_config.google_oauth.client_id
google_client_secret = settings.bow_config.google_oauth.client_secret

# License seat caps (Builder / Regular / total) are enforced at commit for
# every write that changes who holds which seat — see app/core/seats.py.
from app.core.seats import install_seat_guard
install_seat_guard()

# Initialize FastAPI app
swagger_enabled = settings.bow_config.swagger.enabled
app = FastAPI(
    title=settings.PROJECT_NAME,
    # Traceback pages are opt-in only (see Settings.DEBUG_TRACEBACKS); with
    # debug off, unhandled errors go to the sanitized handler in app.errors.
    debug=traceback_pages_enabled(settings),
    dependencies=[Depends(validate_id_path_params)],
    # /swagger is mounted below by mount_swagger_ui so it can use vendored
    # assets instead of the CDN (air-gapped deployments).
    docs_url=None,
    redoc_url=None,
    openapi_url="/openapi.json" if swagger_enabled else None,
    openapi_tags=[
        {"name": "auth", "description": "Authentication operations"},
        {"name": "reports", "description": "Report management"},
        {"name": "data_sources", "description": "Data source management"},
        {"name": "organizations", "description": "Organization management"},
        {"name": "users", "description": "User management"},
        {"name": "files", "description": "File operations"},
        {"name": "completions", "description": "AI completions"},
        {"name": "llm", "description": "LLM and their providers settings"},
        {"name": "memories", "description": "Memory management"},
        {"name": "git", "description": "Git repository and data source integration"},
        {"name": "settings", "description": "Settings management"},
    ],
    swagger_ui_oauth2_redirect_url="/api/auth/jwt/login"
)
if swagger_enabled:
    mount_swagger_ui(app)

# Instrument FastAPI with OpenTelemetry
instrument_app(app, settings.bow_config.otel)
init_cors(app)

# Register typed-error handlers so AppError instances become localized responses.
from app.errors import register_exception_handlers  # noqa: E402
register_exception_handlers(app)


@app.middleware("http")
async def pii_display_redaction_middleware(request, call_next):
    """Set a request-scoped PII display redactor from the org header so every
    serializer (StepSchema.data field_serializer, completion/query/summary
    funnels) masks PII in content sent to the frontend. Enterprise-gated and
    cached; a no-op when unlicensed / disabled or when no org header is present.
    Stored data is never touched — only the serialized view."""
    from app.ai.llm.pii import display as _pii_display
    from app.ai.llm.pii.loader import load_redactor_for_org
    from app.dependencies import async_session_maker
    org_id = request.headers.get("X-Organization-Id") or request.headers.get("x-organization-id")
    token = None
    if org_id:
        try:
            redactor = await load_redactor_for_org(org_id, async_session_maker)
            token = _pii_display._display_redactor.set(redactor)
        except Exception:
            token = None
    try:
        return await call_next(request)
    finally:
        if token is not None:
            _pii_display._display_redactor.reset(token)


oauth_providers = []
google_oauth_client = None

"""
OIDC (with PKCE) is mounted via app.routes.oidc_auth. We keep main.py free of flow details.
"""

fastapi_users = create_fastapi_users(get_user_manager, auth_backend, oauth_providers)
current_user = fastapi_users.current_user(active=True)

app.include_router(user_profile.router, prefix="/api")
from app.routes import invite as invite_routes
app.include_router(invite_routes.router, prefix="/api")
app.include_router(user_memory.router, prefix="/api")

# Determine auth mode
auth_mode = getattr(settings.bow_config, 'auth').mode if hasattr(settings.bow_config, 'auth') else 'hybrid'
enable_local = auth_mode in ("hybrid", "local_only")
enable_sso = auth_mode in ("hybrid", "sso_only")

# New unified auth provider routes (Google + OIDC)
if enable_sso:
    app.include_router(auth_routes.router, prefix="/api", tags=["auth"])

# JWT login/logout route. Mounted in every mode, including sso_only — in
# that mode the sign-in form is hidden behind the `?local=true` UI escape
# hatch and UserManager.authenticate restricts the route to admins so
# regular users can't bypass SSO via password.
if enable_local or auth_mode == "sso_only":
    app.include_router(
        fastapi_users.get_auth_router(auth_backend),
        prefix="/api/auth/jwt",
        tags=["auth"]
    )

# Register / reset / verify remain disabled in sso_only mode — accounts
# are provisioned via SSO, not the local form.
if enable_local:
    app.include_router(
        fastapi_users.get_register_router(UserRead, UserCreate),
        prefix="/api/auth",
        tags=["auth"]
    )

    app.include_router(
        fastapi_users.get_reset_password_router(),
        prefix="/api/auth",
        tags=["auth"],
    )

    if settings.bow_config.features.verify_emails:
        app.include_router(
            fastapi_users.get_verify_router(UserRead),
            prefix="/api/auth",
            tags=["auth"],
        )

app.include_router(
    fastapi_users.get_users_router(UserRead, UserUpdate),
    prefix="/api/users",
    tags=["users"],
)

# Google OAuth is handled by custom OIDC router for uniform behavior

@app.get("/health", include_in_schema=False)
async def health():
    """Liveness probe — used by k8s, docker healthcheck, and CI wait loops.

    Dependency-free and always ``200`` while this process answers: the k8s
    livenessProbe restarts the pod when this fails, so it must never depend on
    the database or any other external component (see app/core/health.py).
    It only adds cheap, non-failing facts; dependency checks that *can* fail
    live at ``/health/ready``.
    """
    return {
        "status": "ok",
        "version": settings.PROJECT_VERSION,
        "uptime_seconds": health_report.uptime_seconds(),
        "timestamp": health_report.utcnow_iso(),
        "worker": health_report.worker_identity(),
    }


@app.get("/health/ready", include_in_schema=False)
async def health_ready(response: Response):
    """Readiness / observability probe — reports dependency health.

    Returns ``200`` when every critical check (currently the database) passes
    and ``503`` otherwise, with a per-check breakdown so an operator or a
    monitoring system sees which component is down. Unlike ``/health`` it is
    free to fail: nothing restarts a pod over it.
    """
    report, healthy = await health_report.build_readiness_report(
        session_maker=async_session_maker,
        scheduler=scheduler,
        is_leader=getattr(app.state, "is_scheduler_leader", False),
        version=settings.PROJECT_VERSION,
    )
    if not healthy:
        response.status_code = 503
    return report


app.include_router(demo_data_source.router, prefix="/api")  # Must be before data_source for /data_sources/demos to match
app.include_router(data_source.router, prefix="/api")
app.include_router(agent_reliability.router, prefix="/api")
app.include_router(review.router, prefix="/api")
app.include_router(notification.router, prefix="/api")
app.include_router(report.router, prefix="/api")
app.include_router(artifact_chat.router, prefix="/api")
app.include_router(dashboard.router, prefix="/api")
from app.routes import dashboard_collab as _dashboard_collab_routes  # noqa: E402
app.include_router(_dashboard_collab_routes.router, prefix="/api")
from app.routes import dashboard_folders as _dashboard_folder_routes  # noqa: E402
app.include_router(_dashboard_folder_routes.router, prefix="/api")
from app.routes import run_jobs as _run_job_routes  # noqa: E402
app.include_router(_run_job_routes.router, prefix="/api")
app.include_router(project.router, prefix="/api")
app.include_router(scheduled_prompt.router, prefix="/api")
app.include_router(watch.router, prefix="/api")
app.include_router(shared_scheduled_task.router, prefix="/api")
app.include_router(trigger_sharing.router, prefix="/api")
from app.routes import broadcast as _broadcast_routes  # noqa: E402
app.include_router(_broadcast_routes.router, prefix="/api")
app.include_router(prompt_routes.router, prefix="/api")
app.include_router(harness_routes.router, prefix="/api")
app.include_router(judge_routes.router, prefix="/api")
app.include_router(secret_routes.router, prefix="/api")
app.include_router(test.router, prefix="/api")
app.include_router(query.router, prefix="/api")
from app.routes import query_run as _query_run_routes  # noqa: E402
app.include_router(_query_run_routes.router, prefix="/api")
app.include_router(visualization.router, prefix="/api")
app.include_router(entity.router, prefix="/api")
app.include_router(completion.router)
from app.routes import tool_jobs as _tool_job_routes  # noqa: E402
app.include_router(_tool_job_routes.router)
from app.routes import instruction_override as _instruction_override_routes  # noqa: E402
app.include_router(_instruction_override_routes.router)
app.include_router(completion_feedback.router, prefix="/api")
app.include_router(file.router, prefix="/api")
app.include_router(file_reference.router, prefix="/api")
app.include_router(organization.router, prefix="/api")
from app.routes import folders, world
app.include_router(folders.router, prefix="/api")
app.include_router(rbac.router, prefix="/api")
app.include_router(usage_limits.router, prefix="/api")
from app.routes import model_training
app.include_router(model_training.router, prefix="/api")
app.include_router(llm.router, prefix="/api")
app.include_router(git.router, prefix="/api")
app.include_router(organization_settings.router, prefix="/api")
app.include_router(app_log.router, prefix="/api")
# Agent sandboxes (Settings → Sandbox). Every route needs `manage_sandboxes`.
app.include_router(sandbox.router, prefix="/api")
app.include_router(branding.router, prefix="/api")
app.include_router(metadata_resource.router, prefix="/api")
app.include_router(bow_settings.router, prefix="/api")
app.include_router(product_updates.router, prefix="/api")
app.include_router(frame_ancestors.router, prefix="/api")
app.include_router(changelog.router, prefix="/api")
app.include_router(external_platform.router, prefix="/api")
app.include_router(external_user_mapping.router, prefix="/api")
app.include_router(slack_webhook.router)
app.include_router(teams_webhook.router)
app.include_router(whatsapp_webhook.router)
app.include_router(webhook.router, prefix="/api")
app.include_router(trigger.router, prefix="/api")
app.include_router(webhook_receiver.router)
app.include_router(step.router, prefix="/api")
app.include_router(world.router, prefix="/api")
app.include_router(instruction.router, prefix="/api")
app.include_router(build.router, prefix="/api")
app.include_router(console.router, prefix="/api")
app.include_router(agent_execution.router, prefix="/api")
app.include_router(onboarding.router, prefix="/api")
app.include_router(user_data_source_credentials.router, prefix="/api")
app.include_router(mentions.router, prefix="/api")
app.include_router(api_key.router, prefix="/api")
app.include_router(service_account.router, prefix="/api")
app.include_router(mcp.router, prefix="/api")
from app.routes import mcp_apps as _mcp_apps_routes  # noqa: E402
app.include_router(_mcp_apps_routes.router, prefix="/api")
app.include_router(oauth_server.well_known_router)  # /.well-known/* at root
app.include_router(oauth_server.router, prefix="/api")  # /api/oauth/*
app.include_router(connection.router, prefix="/api")
app.include_router(data_source_tools.router, prefix="/api")
app.include_router(agent_lists.router, prefix="/api")
app.include_router(agent_yaml.router, prefix="/api")
app.include_router(agent_bundle_import.router, prefix="/api")
app.include_router(eval_yaml.router, prefix="/api")
app.include_router(connection_oauth.router, prefix="/api")
app.include_router(artifact.router, prefix="/api")
from app.routes import artifact_resources
app.include_router(artifact_resources.router, prefix="/api")
from app.routes import host_applications, embed, artifact_conversations, artifact_activity, connected_applications
from app.core import request_origin
request_origin.install()  # stamp conversations and agent runs with the app they came through
app.include_router(host_applications.router, prefix="/api")
app.include_router(connected_applications.router, prefix="/api")
app.include_router(embed.router, prefix="/api")
app.include_router(artifact_conversations.router, prefix="/api")
from app.routes import apps as apps_routes
app.include_router(apps_routes.router, prefix="/api")
app.include_router(artifact_activity.router, prefix="/api")
app.include_router(excel.router, prefix="/api")
app.include_router(enterprise_router, prefix="/api")

# External-facing aliases: MCP clients and the Excel add-in connect to
# /mcp and /excel directly (these paths were previously provided by the
# Nuxt reverse-proxy rewrites /mcp→/api/mcp, /excel→/api/excel).
app.include_router(mcp.router)
app.include_router(excel.router)

# SCIM 2.0 provisioning endpoints (mounted at /scim/v2, not under /api)
from app.ee.scim.routes import scim_router
app.include_router(scim_router)

# SPA: serve generated Nuxt output at / when SERVE_FRONTEND=1.
# Must be the last route registration so it only catches unmatched paths.
if os.environ.get("SERVE_FRONTEND", "").lower() in ("1", "true", "yes"):
    # /d/{ref}?host=… needs a per-artifact frame policy; before the SPA fallback.
    app.include_router(embed.frame_router)
mount_spa(app)


def _build_route_tables(application: FastAPI) -> None:
    """Build every router's routes now, once, instead of on a user request.

    FastAPI builds an included router's routes (dependency graph, request
    and response models) the first time a request is matched against them,
    and a request is matched against every router included before the one
    it lands in: the first request to a late router (/api/connections) paid
    about a second for hundreds of routes. Matching each top-level route
    against a request with a method no route accepts walks and builds every
    router (no route matches it fully, so no walk stops early). Run it after
    the last route is registered; a route added later is built on first use,
    as before.
    """
    scope = {"type": "http", "path": "/", "root_path": "", "method": "", "headers": []}
    for route in application.router.routes:
        route.matches(dict(scope))


# `python main.py` imports this module as __main__ only to launch uvicorn,
# which imports `main` again in the process that serves; building here would
# only cost the launcher time and memory.
if __name__ != "__main__":
    _build_route_tables(app)

# Remove the direct assignment of app.openapi_schema and replace with this function
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=settings.PROJECT_NAME,
        version=settings.PROJECT_VERSION,
        description="BOW API",
        routes=app.routes,
    )

    # Add security schemes
    openapi_schema["components"]["securitySchemes"] = {
        "OAuth2PasswordBearer": {
            "type": "oauth2",
            "flows": {
                "password": {
                    "tokenUrl": "/api/auth/jwt/login",
                    "scopes": {}
                }
            }
        },
        "X-Organization-ID": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Organization-ID",
            "description": "Organization ID header"
        }
    }

    # Add global security requirements
    openapi_schema["security"] = [
        {
            "OAuth2PasswordBearer": [],
            "X-Organization-ID": []
        }
    ]

    # Make sure the security requirement is applied to all paths
    for path in openapi_schema["paths"].values():
        for operation in path.values():
            operation["security"] = [
                {
                    "OAuth2PasswordBearer": [],
                    "X-Organization-ID": []
                }
            ]

    app.openapi_schema = openapi_schema
    return app.openapi_schema

# Assign the custom function to app.openapi
app.openapi = custom_openapi

# Add this function before the startup_event
@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=4, max=10),
    reraise=True
)
async def check_db_connection():
    """Verify database connection with retries"""
    try:
        async with async_session_maker() as session:
            # Try a simple query to verify the connection
            await session.execute(text("SELECT 1"))
            await session.commit()
            logger.info("✅ Database connection successful")
    except Exception as e:
        logger.error(f"❌ Database connection failed: {str(e)}")
        raise

@app.on_event("startup")
async def startup_event():
    # Must run before any Oracle connection is opened; see the helper's docstring.
    from app.data_sources.clients.oracledb_client import init_thick_mode_if_available
    if init_thick_mode_if_available():
        logger.info("Oracle Client libraries loaded — python-oracledb running in thick mode")
    else:
        logger.info("Oracle Client libraries not found — python-oracledb running in thin mode")

    try:
        # Check database connection first with retries
        await check_db_connection()
    except Exception as e:
        logger.error(f"Failed to connect to database after 3 retries: {str(e)}")
        exit(1)

    # Sites admins allowed to frame BOW: load them now (bounded, never fatal)
    # so the first framed page after a restart is not refused.
    from app.services import frame_ancestors_service
    await frame_ancestors_service.warm()

    # Instance administrators named in BOW_SUPERUSER_EMAILS (no-op when unset;
    # idempotent across workers; never fatal).
    from app.core.instance_admin import sync_superusers_at_startup
    await sync_superusers_at_startup()

    # Object storage (storage.backend = s3 | azure): prove read/write/delete
    # before serving, so bad credentials fail the pod instead of every upload.
    try:
        import asyncio as _asyncio
        from app.services import storage as _storage
        try:
            _storage.ensure_layout()
        except OSError as e:
            logger.warning(f"Could not create the uploads/ folders: {e}")
        where = await _asyncio.to_thread(_storage.check)
        logger.info(f"File storage: {where}")
    except Exception as e:
        logger.error(f"❌ File storage is not usable: {e}")
        exit(1)

    # Pay process-local tool discovery/schema and active connector import costs
    # during worker startup, rather than on the first user's first prompt.
    try:
        from app.services.agent_runtime_warmup import warm_agent_runtime
        await warm_agent_runtime()
    except Exception:
        # Warmup is an optimization. A transient database or optional-import
        # failure must not make an otherwise healthy web worker unavailable.
        logger.exception("Agent runtime warmup failed; continuing startup")

    # With BOW_SANDBOX_REQUIRE_LANDLOCK (the production default) the code
    # sandbox refuses to run on a host without the kernel confinement it
    # needs, and production refuses in-process mode. Say so once, at startup,
    # instead of through every user request.
    try:
        from app.ai.code_execution.sandbox.runner import startup_sandbox_problem
        problem, remedy = startup_sandbox_problem()
        if problem:
            from app.ai.code_execution.sandbox.runner import CONFINEMENT_REMEDY
            scope = (
                " for organizations that require sandbox confinement (the default)"
                if remedy == CONFINEMENT_REMEDY else ""
            )
            logger.error(f"Code execution is disabled on this host{scope}: {problem}. {remedy}")
    except Exception:
        logger.exception("Code sandbox confinement check failed; continuing startup")

    await start_tool_audit_worker()
    # Platform audit stream (bow-config audit.platform_stream): the restricted
    # collector for events that belong to no organization.
    try:
        from app.ee.audit.maintenance import sync_platform_stream
        await sync_platform_stream()
    except Exception:
        logger.exception("Platform audit stream sync failed; continuing startup")

    # Index historical agent runs for the diagnosis explorer in the background
    # (newest first, batched, no-op once every run carries the current rollup
    # version). Serving starts now; the sweep never blocks it.
    try:
        from app.dependencies import async_session_maker
        from app.services.diagnosis.sweep import start_background_sweep
        start_background_sweep(async_session_maker)
    except Exception:
        logger.exception("diagnosis rollup sweep could not start; continuing startup")

    logger.info(
        "Application starting",
        extra={
            "environment": settings.ENVIRONMENT,
            "debug_mode": settings.DEBUG,
            "google_oauth": enable_google_oauth,
            "email_verification": settings.bow_config.features.verify_emails,
            "deployment_type": settings.bow_config.deployment.type,
            "version": settings.PROJECT_VERSION
        }
    )

    # Only one uvicorn worker should register & run scheduled jobs. Otherwise
    # N-workers × every scheduled tick becomes an N-way resource storm
    # (customer log showed warm_all_qvd_caches firing 5–6× simultaneously).
    is_scheduler_leader = try_acquire_scheduler_leader()
    # Exposed on /health/ready so an operator can see which worker runs jobs.
    app.state.is_scheduler_leader = is_scheduler_leader
    if not is_scheduler_leader:
        logger.info("Scheduler leader lock not acquired — skipping job registration in this worker")

    # Tool-audit events that could not reach the database before a previous
    # shutdown were spilled to disk; put them into audit_logs now. Leader-only
    # so a multi-worker start does not race the same files (each file is also
    # claimed by atomic rename). Background task: a large spill never delays
    # serving.
    if is_scheduler_leader:
        try:
            import asyncio as _asyncio
            from app.ee.audit.tool_audit import replay_spilled_tool_audit_events
            app.state.tool_audit_replay_task = _asyncio.create_task(replay_spilled_tool_audit_events())
        except Exception as e:
            logger.error(f"Failed to start tool audit spill replay: {e}")

    # Organizations created before a pre-built skill was flagged
    # default_enabled get it installed once, here. Leader-only so multiple
    # workers do not race the same check-then-install; a background task so a
    # large multi-org deployment does not hold up the first request.
    if is_scheduler_leader:
        try:
            import asyncio as _asyncio
            from app.services.skill_catalog_service import run_default_skill_backfill
            app.state.default_skill_backfill_task = _asyncio.create_task(run_default_skill_backfill())
        except Exception as e:
            logger.error(f"Failed to start default skill backfill: {e}")

    # Watches: one job starts every check that is due (watch_runner.py).
    if is_scheduler_leader:
        try:
            from app.services.watch_runner import scheduled_purge_watch_history, scheduled_watch_tick
            scheduler.add_job(scheduled_watch_tick, trigger="cron", minute="*", id="watch_tick",
                              replace_existing=True, coalesce=True, max_instances=1, misfire_grace_time=60)
            scheduler.add_job(scheduled_purge_watch_history, trigger="cron", hour=3, minute=40,
                              id="purge_watch_history_daily", replace_existing=True, coalesce=True,
                              max_instances=1, misfire_grace_time=3600)
        except Exception:
            logger.exception("Failed to schedule watches")

    # Register daily maintenance jobs
    if is_scheduler_leader:
        try:
            from app.services.fast_artifact_maintenance import scheduled_purge_orphaned_fast_artifacts
            scheduler.add_job(
                scheduled_purge_orphaned_fast_artifacts,
                trigger="cron",
                hour=3,
                minute=15,
                id="purge_orphaned_fast_artifacts_daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
        except Exception:
            logger.exception("Failed to schedule custom-table artifact cleanup")
        try:
            scheduler.add_job(
                purge_step_payloads_keep_latest_per_query,
                trigger="cron",
                hour=3,
                minute=0,
                id="purge_step_payloads_daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
                kwargs={"null_fields": ("data", "data_model", "view")},
            )
            logger.info("Scheduled job: purge_step_payloads_keep_latest_per_query @ 03:00 daily")
        except Exception as e:
            logger.error(f"Failed to schedule purge job: {e}")
        # File retention: each org's file_retention_days (off by default).
        try:
            from app.services.file_retention_service import purge_expired_files
            scheduler.add_job(
                purge_expired_files,
                trigger="cron",
                hour=3,
                minute=45,
                id="purge_expired_files_daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: purge_expired_files (file retention) @ 03:45 daily")
        except Exception as e:
            logger.error(f"Failed to schedule file retention job: {e}")
        # Prompt / webhook rate-limit events older than every window.
        try:
            from app.services.rate_limit_service import prune_rate_limit_events
            scheduler.add_job(
                prune_rate_limit_events,
                trigger="cron",
                hour=3,
                minute=50,
                id="prune_rate_limit_events_daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
        except Exception as e:
            logger.error(f"Failed to schedule rate-limit event pruning: {e}")
        # Answers of `llm.*` in generated code older than each org's window.
        try:
            from app.ai.code_execution.answer_store import PURGE_JOB_ID, purge_expired_job
            scheduler.add_job(
                purge_expired_job,
                trigger="cron",
                hour=3,
                minute=55,
                id=PURGE_JOB_ID,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
        except Exception as e:
            logger.error(f"Failed to schedule llm answer cache pruning: {e}")
        # LiteLLM providers with automatic sync on (off by default).
        try:
            from app.services.litellm_sync_service import register_auto_sync_job
            register_auto_sync_job(scheduler)
            logger.info("Scheduled job: litellm_auto_sync (LiteLLM providers) hourly")
        except Exception as e:
            logger.error(f"Failed to schedule LiteLLM automatic sync: {e}")
        # Report and artifact retention (off by default), then the retry of
        # file bytes a delete could not remove yet.
        try:
            from app.services.retention.jobs import JOB_ID as RETENTION_JOB_ID, purge_expired as purge_retention
            scheduler.add_job(
                purge_retention,
                trigger="cron",
                hour=4,
                minute=0,
                id=RETENTION_JOB_ID,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: purge_retention (report + artifact retention) @ 04:00 daily")
        except Exception as e:
            logger.error(f"Failed to schedule report/artifact retention job: {e}")
        # A dashboard's refresh history keeps 30 days (refhist01).
        try:
            from app.services.dashboard_refresh_history import purge_old_runs
            scheduler.add_job(
                purge_old_runs,
                trigger="cron",
                hour=3,
                minute=30,
                id="purge_dashboard_refresh_runs_daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: purge_old_runs (dashboard refresh history) @ 03:30 daily")
        except Exception as e:
            logger.error(f"Failed to schedule refresh history purge job: {e}")
        # A custom table's run history keeps 30 days (cqruns01).
        try:
            from app.services.custom_table_runs import purge_old_runs as purge_custom_table_runs
            scheduler.add_job(
                purge_custom_table_runs,
                trigger="cron",
                hour=3,
                minute=40,
                id="purge_custom_table_runs_daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
        except Exception as e:
            logger.error(f"Failed to schedule custom table run history purge job: {e}")

    # Custom table refresh jobs: fail the runs whose worker is gone and start
    # the retries that are due (custom_table_jobs). Every worker runs it; each
    # step claims its row, so nothing is done twice.
    try:
        import asyncio as _asyncio
        from app.services import custom_table_jobs

        async def _custom_table_sweep_loop():
            while True:
                await custom_table_jobs.sweep()
                await _asyncio.sleep(custom_table_jobs.SWEEP_SECONDS)

        app.state.custom_table_sweep_task = _asyncio.create_task(_custom_table_sweep_loop())
    except Exception as e:
        logger.error(f"Failed to start custom table job sweep: {e}")

    # Connection query history (query_executions): stamp rows whose worker
    # died as stale (their lease already stopped them holding a slot), and
    # drop finished history past its retention.
    if is_scheduler_leader:
        try:
            from app.data_sources.query_executions import run_stale_sweep, run_history_purge
            scheduler.add_job(
                run_stale_sweep,
                trigger="interval",
                minutes=1,
                id="query_executions_stale_sweep",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=300,
            )
            scheduler.add_job(
                run_history_purge,
                trigger="cron",
                hour=3,
                minute=50,
                id="query_executions_history_purge",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            from app.services.query_run_service import run_orphan_purge
            scheduler.add_job(
                run_orphan_purge,
                trigger="interval",
                hours=1,
                id="query_runs_orphan_purge",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled jobs: query_executions stale sweep (1 min) and history purge (daily), "
                        "query_runs orphan purge (hourly)")
        except Exception as e:
            logger.error(f"Failed to schedule query history jobs: {e}")

    # Background tool runs: mark jobs whose worker died 'interrupted' and wake
    # the agent (docs/design/background-tool-execution.md §4.3). Every 60 s and
    # once at startup.
    if is_scheduler_leader:
        try:
            from app.services.tool_job_service import register_sweep
            register_sweep(scheduler)
            logger.info("Scheduled job: tool_job_stale_sweep every 60 s")
        except Exception as e:
            logger.error(f"Failed to schedule tool job stale sweep: {e}")

    # Agent check-ins: fail rows left in 'running' by a restart/crash mid-run.
    if is_scheduler_leader:
        try:
            from app.services.checkin_service import sweep_stale_checkins
            scheduler.add_job(
                sweep_stale_checkins,
                trigger="interval",
                hours=1,
                id="checkin_stale_sweep",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: checkin_stale_sweep every 1 hour")
        except Exception as e:
            logger.error(f"Failed to schedule check-in stale sweep: {e}")

    # Eval runs: close the ones a restart/crash left in progress.
    if is_scheduler_leader:
        try:
            from app.services.test_run_service import sweep_stale_eval_runs
            scheduler.add_job(
                sweep_stale_eval_runs,
                trigger="interval",
                minutes=10,
                id="eval_run_stale_sweep",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=600,
            )
            logger.info("Scheduled job: eval_run_stale_sweep every 10 min")
        except Exception as e:
            logger.error(f"Failed to schedule eval run stale sweep: {e}")

    # Overnight learning: hourly sweep that runs the nightly user dreams
    # (01:00-03:00 org-local) and agent dreams (03:00-05:00 org-local).
    # Leader-only; each unit runs at most once per org-local night.
    if is_scheduler_leader:
        try:
            from app.services.dreams.runtime import overnight_sweep
            scheduler.add_job(
                overnight_sweep,
                trigger="interval",
                hours=1,
                id="overnight_sweep",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: overnight_sweep every 1 hour")
        except Exception as e:
            logger.warning(f"Failed to schedule overnight_sweep: {e}")

    # Background warmup of QVD Parquet caches so the first create_data/inspect_data
    # on a 1-5GB QVD doesn't block the UI for minutes.
    if is_scheduler_leader:
        try:
            scheduler.add_job(
                warm_all_qvd_caches,
                trigger="interval",
                hours=1,
                id="qvd_warmup",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: qvd_warmup every 1 hour")
        except Exception as e:
            logger.error(f"Failed to schedule QVD warmup job: {e}")

    # Background warmup of PBIRS pbix Parquet caches so first queries against a
    # Power BI report don't pay the pbixray parse cost (~10-30s on ~50MB pbix).
    if is_scheduler_leader:
        try:
            scheduler.add_job(
                warm_all_pbirs_caches,
                trigger="interval",
                hours=1,
                id="pbirs_warmup",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: pbirs_warmup every 1 hour")
        except Exception as e:
            logger.error(f"Failed to schedule PBIRS warmup job: {e}")

    # Background warmup of file-based PBIX Parquet caches so a first query after
    # a .pbix file edit doesn't pay the in-process pbixray decode.
    if is_scheduler_leader:
        try:
            scheduler.add_job(
                warm_all_pbix_file_caches,
                trigger="interval",
                hours=1,
                id="pbix_file_warmup",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=3600,
            )
            logger.info("Scheduled job: pbix_file_warmup every 1 hour")
        except Exception as e:
            logger.error(f"Failed to schedule PBIX file warmup job: {e}")

    # Periodic schema auto-reload: re-index connection schemas whose tables are
    # stale past their per-connection interval (enterprise `scheduled_reindex`).
    # A frequent, cheap sweep + staleness gate keeps reindex work proportional
    # to N/interval rather than O(N) per tick; the sweep no-ops without license.
    if is_scheduler_leader:
        try:
            scheduler.add_job(
                sweep_due_reindexes,
                trigger="interval",
                minutes=1,
                id="schema_reindex_sweep",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=60,
            )
            logger.info("Scheduled job: schema_reindex_sweep every 1 minute")
        except Exception as e:
            logger.error(f"Failed to schedule schema reindex sweep job: {e}")

    # Member file lists built in advance: connections that sign each member in
    # themselves (KMS Lighthouse secret key) and are set to build every night.
    # The sweep spreads the builds over each organization's night.
    if is_scheduler_leader:
        try:
            from app.services.member_file_lists import SWEEP_JOB_ID as _file_list_job, sweep_member_file_lists
            scheduler.add_job(
                sweep_member_file_lists,
                trigger="interval",
                minutes=10,
                id=_file_list_job,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=300,
            )
            logger.info("Scheduled job: member_file_list_sweep every 10 minutes")
        except Exception as e:
            logger.error(f"Failed to schedule member file list sweep job: {e}")

    # Tool-audit spill files left by a database outage: replay them while the
    # service runs, not only at startup. Every worker's scheduler fires it
    # (shared job store); files are claimed by atomic rename, so that is safe.
    if is_scheduler_leader:
        try:
            from app.ee.audit.tool_audit import scheduled_spill_replay
            scheduler.add_job(
                scheduled_spill_replay,
                trigger="interval",
                seconds=60,
                id="tool_audit_spill_replay",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=60,
            )
            logger.info("Scheduled job: tool_audit_spill_replay every 60 seconds")
        except Exception as e:
            logger.error(f"Failed to schedule tool audit spill replay job: {e}")

    # Audit log streams: deliver new audit events to each org's SIEM/bucket.
    # Leader-only; each stream is additionally claimed with a row lease so
    # multiple hosts never double-send. No-ops without the license feature.
    if is_scheduler_leader:
        try:
            from app.ee.audit.streams.exporter import scheduled_export_tick
            scheduler.add_job(
                scheduled_export_tick,
                trigger="interval",
                seconds=int(os.environ.get("BOW_AUDIT_STREAM_INTERVAL_SECONDS", "15")),
                id="audit_stream_export",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=60,
            )
            logger.info("Scheduled job: audit_stream_export")
        except Exception as e:
            logger.error(f"Failed to schedule audit stream export job: {e}")
        # Audit health: a heartbeat event per streamed organization (so a
        # collector can tell silence from inactivity) and the retention purge.
        try:
            from app.ee.audit.maintenance import heartbeat_tick, retention_purge
            hb = int(settings.bow_config.audit.heartbeat_interval_seconds or 0)
            if hb > 0:
                scheduler.add_job(
                    heartbeat_tick, trigger="interval", seconds=hb, id="audit_heartbeat",
                    replace_existing=True, coalesce=True, max_instances=1, misfire_grace_time=hb,
                )
                logger.info("Scheduled job: audit_heartbeat every %s seconds", hb)
            scheduler.add_job(
                retention_purge, trigger="interval", hours=24, id="audit_retention_purge",
                replace_existing=True, coalesce=True, max_instances=1, misfire_grace_time=3600,
            )
            logger.info("Scheduled job: audit_retention_purge daily")
        except Exception as e:
            logger.error(f"Failed to schedule audit maintenance jobs: {e}")

    # Background connection-status refresher: re-tests system_only connections
    # whose cached status is stale past the TTL (~5 min). Read endpoints serve
    # the cached status and never live-test — this job is what keeps the
    # badges honest, so it runs on every install (not enterprise-gated).
    if is_scheduler_leader:
        try:
            scheduler.add_job(
                sweep_stale_connection_status,
                trigger="interval",
                minutes=5,
                id="connection_status_sweep",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=300,
            )
            logger.info("Scheduled job: connection_status_sweep every 5 minutes")
        except Exception as e:
            logger.error(f"Failed to schedule connection status sweep job: {e}")

    # Diagnosis rollup sweep: the startup pass runs once per process, but runs
    # keep becoming pending afterwards (a run orphaned by a restart turns stale
    # an hour later). This indexes them without waiting for the next restart.
    if is_scheduler_leader:
        try:
            from app.services.diagnosis.sweep import SCHEDULE_MINUTES, SCHEDULED_JOB_ID, enabled, scheduled_sweep
            if enabled():
                scheduler.add_job(
                    scheduled_sweep,
                    trigger="interval",
                    minutes=SCHEDULE_MINUTES,
                    id=SCHEDULED_JOB_ID,
                    replace_existing=True,
                    coalesce=True,
                    max_instances=1,
                    misfire_grace_time=SCHEDULE_MINUTES * 60,
                )
                logger.info(f"Scheduled job: {SCHEDULED_JOB_ID} every {SCHEDULE_MINUTES} minutes")
        except Exception as e:
            logger.error(f"Failed to schedule diagnosis rollup sweep job: {e}")

    # Register LDAP group sync job if configured AND licensed (sync is enterprise-only)
    if is_scheduler_leader and settings.bow_config.ldap.enabled and has_feature("ldap"):
        try:
            from app.ee.ldap.jobs import ldap_sync_all_organizations
            scheduler.add_job(
                ldap_sync_all_organizations,
                trigger="interval",
                minutes=settings.bow_config.ldap.sync_interval_minutes,
                id="ldap_group_sync",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=300,
            )
            logger.info(f"Scheduled job: ldap_group_sync every {settings.bow_config.ldap.sync_interval_minutes}m")
        except Exception as e:
            logger.error(f"Failed to schedule LDAP sync job: {e}")

    # All workers must start their scheduler (route handlers in this worker
    # call scheduler.add_job to persist user-scheduled prompts/reports to the
    # shared jobstore). Only the leader registers the global warmup jobs
    # above — those are the ones that fanned out to N workers.
    scheduler.start()

    # Close app-database connections the pools hold but nobody uses. Per
    # worker: each one has its own pools.
    try:
        from app.core import db_idle_reaper
        db_idle_reaper.start()
    except Exception as e:
        logger.error(f"Failed to start the database idle reaper: {e}")

    # Per-tile chart runs: every worker claims jobs (dashboard_run_jobs).
    try:
        from app.services.dashboard_run_jobs import runner as _run_job_runner
        _run_job_runner.start()
    except Exception as e:
        logger.error(f"Failed to start the dashboard run job runner: {e}")

    if is_scheduler_leader:
        # Re-register scheduled prompt jobs and move dashboard refresh jobs onto
        # their org timezone (only the leader flushes these to the jobstore;
        # non-leaders would duplicate the set).
        from app.services.scheduled_prompt_service import scheduled_prompt_service
        await scheduled_prompt_service.register_all_jobs()
        # Broadcasts: expire runs nobody approved, start approved runs whose
        # send time or send window has come (app/services/broadcast_service.py).
        try:
            from app.core.scheduler import scheduler as _bcast_scheduler
            from app.services.broadcast_service import broadcast_service as _bcast
            _bcast_scheduler.add_job(func=_bcast.tick, trigger="interval", minutes=1, id="broadcast_tick",
                                     replace_existing=True, coalesce=True, max_instances=1)
        except Exception:
            logger.warning("Broadcast tick was not registered", exc_info=True)
        # Best effort: a failure here must not stop the app from starting.
        try:
            from app.services.report_service import ReportService
            await ReportService().register_schedule_timezones()
        except Exception as e:
            logger.error(f"Failed to move dashboard refresh jobs to their org timezone: {e}")
        # Published dashboards' schedules (phase 6), rebuilt from the table.
        try:
            from app.services.dashboard_refresh import register_all_jobs as register_dashboard_jobs
            await register_dashboard_jobs()
        except Exception:
            logger.warning("Dashboard schedules were not registered", exc_info=True)
        # And kept: a server on an older version (a rolling upgrade) drops the
        # jobs it cannot load; the leader puts missing ones back.
        import asyncio as _asyncio_keep
        from app.services.dashboard_refresh import keep_jobs as keep_dashboard_jobs
        app.state.dashboard_jobs_task = _asyncio_keep.create_task(keep_dashboard_jobs())

    # Inbound email polling. Email has no native webhook, so the leader worker
    # polls each org's analyst mailbox (IMAP) and routes authentic messages to
    # the same agent path Slack/Teams use. Leader-gated like the warmup jobs so
    # N workers don't all poll the same mailbox.
    if is_scheduler_leader:
        try:
            import asyncio
            from app.services.email_poller_service import run_email_pollers

            app.state.email_poller_stop = asyncio.Event()
            interval = settings.bow_config.email_poll_interval_seconds if hasattr(
                settings.bow_config, "email_poll_interval_seconds"
            ) else 30
            app.state.email_poller_task = asyncio.create_task(
                run_email_pollers(interval_seconds=interval, stop_event=app.state.email_poller_stop)
            )
            logger.info("Started inbound email poller (interval=%ss)", interval)
        except Exception as e:
            logger.error(f"Failed to start email poller: {e}")

    # Google Chat Pub/Sub listener. Chat's Pub/Sub connection mode publishes
    # events to a topic in the customer's GCP project and we pull them
    # outbound (no public URL needed). Leader-gated like the email poller so
    # only one worker consumes the subscription.
    if is_scheduler_leader:
        try:
            import asyncio
            from app.services.google_chat_listener_service import run_google_chat_listeners

            app.state.google_chat_listener_stop = asyncio.Event()
            app.state.google_chat_listener_task = asyncio.create_task(
                run_google_chat_listeners(stop_event=app.state.google_chat_listener_stop)
            )
            logger.info("Started Google Chat Pub/Sub listener")
        except Exception as e:
            logger.error(f"Failed to start Google Chat listener: {e}")

    # Slack Socket Mode listener. Workspaces configured with
    # connection_mode="socket_mode" get their events over an outbound
    # WebSocket instead of the Events API webhook (no public URL needed).
    # Leader-gated like the other inbound listeners.
    if is_scheduler_leader:
        try:
            import asyncio
            from app.services.slack_socket_service import run_slack_socket_listeners

            app.state.slack_socket_stop = asyncio.Event()
            app.state.slack_socket_task = asyncio.create_task(
                run_slack_socket_listeners(stop_event=app.state.slack_socket_stop)
            )
            logger.info("Started Slack Socket Mode listener")
        except Exception as e:
            logger.error(f"Failed to start Slack Socket Mode listener: {e}")

    # Agent sandboxes: lifecycle, compute health and reconcile jobs. They find
    # nothing to do in an organization that has no computes.
    if is_scheduler_leader:
        try:
            from app.services.sandbox.jobs import register_sandbox_jobs
            register_sandbox_jobs(scheduler)
        except Exception as e:
            logger.error(f"Failed to register agent sandbox jobs: {e}")

    # Load the license key stored in the database (Settings → License), which
    # overrides BOW_LICENSE_KEY, before anything reads the license status.
    from app.services.license_service import load_license_at_startup, run_license_refresher
    await load_license_at_startup()

    # Every worker keeps its own license cache, so every worker refreshes it —
    # deliberately not behind is_scheduler_leader (that lock is for jobs that
    # must run exactly once across workers). This is what makes a key saved on
    # one worker take effect on the others without a restart.
    try:
        import asyncio

        app.state.license_refresher_stop = asyncio.Event()
        app.state.license_refresher_task = asyncio.create_task(
            run_license_refresher(stop_event=app.state.license_refresher_stop)
        )
    except Exception as e:
        logger.error(f"Failed to start license refresher: {e}")

    # Worker memory in the log (app/core/memory_monitor.py). Memory is per
    # process, so every worker reports its own.
    try:
        import asyncio
        from app.core import memory_monitor

        memory_monitor.watch_scheduler(scheduler)
        app.state.memory_monitor_stop = asyncio.Event()
        app.state.memory_monitor_task = asyncio.create_task(
            memory_monitor.run(stop_event=app.state.memory_monitor_stop)
        )
    except Exception as e:
        logger.error(f"Failed to start memory monitor: {e}")

    # Settings → System logs, only when the deployment turns it on
    # (system_logs.enabled / BOW_SYSTEM_LOGS_ENABLED); otherwise nothing is
    # captured and no files are written. Every worker writes its own log
    # files, so like the license refresher this runs in every worker. Stream
    # capture is installed here rather than at import so test runs, which
    # never start the app, keep their own stdout/stderr untouched.
    if settings.bow_config.system_logs.enabled:
        try:
            from app.services import app_log_service

            # uvicorn may have configured its loggers after import; attach again.
            app_log_service.install_log_handler()
            app_log_service.install_stream_capture()
            app_log_service.start()
        except Exception as e:
            logger.error(f"Failed to start system logs writer: {e}")

    # Validate license at startup
    license_info = get_license_info()
    license_status = f"Enterprise ({license_info.org_name})" if license_info.licensed else "Community"

    print(f"""
   ____                       __                         _
 |  _ \\                     / _|                       | |
 | |_) | __ _  __ _    ___ | |_  __      _____  _ __ __| |___
 |  _ < / _` |/ _` |  / _ \\|  _| \\ \\ /\\ / / _ \\| '__/ _` / __|
 | |_) | (_| | (_| | | (_) | |    \\ V  V / (_) | | | (_| \\__ \\
 |____/ \\__,_|\\__, |  \\___/|_|     \\_/\\_/ \\___/|_|  \\__,_|___/
               __/ |
              |___/

Starting server with configuration:
    - Environment: {settings.ENVIRONMENT}
    - Debug Mode: {settings.DEBUG}
    - Google OAuth: {'Enabled' if enable_google_oauth else 'Disabled'}
    - Email Verification: {'Enabled' if settings.bow_config.features.verify_emails else 'Disabled'}
    - Deployment Type: {settings.bow_config.deployment.type}
    - License: {license_status}
    - Version: {settings.PROJECT_VERSION}

    You can now start using the app at {settings.bow_config.base_url}
    """)

@app.on_event("shutdown")
async def shutdown_event():
    await stop_tool_audit_worker()
    sweep_task = getattr(app.state, "custom_table_sweep_task", None)
    if sweep_task is not None:
        sweep_task.cancel()
    try:
        # Refreshes in flight record that the server stopped (and are retried
        # once it is back) instead of being left "running".
        from app.services import custom_table_jobs
        await custom_table_jobs.shutdown()
    except Exception:
        logger.exception("custom table jobs did not shut down cleanly")
    dashboard_jobs_task = getattr(app.state, "dashboard_jobs_task", None)
    if dashboard_jobs_task is not None:
        dashboard_jobs_task.cancel()
    stop_event = getattr(app.state, "email_poller_stop", None)
    if stop_event is not None:
        stop_event.set()
    poller_task = getattr(app.state, "email_poller_task", None)
    if poller_task is not None:
        try:
            await poller_task
        except Exception:
            pass
    gchat_stop = getattr(app.state, "google_chat_listener_stop", None)
    if gchat_stop is not None:
        gchat_stop.set()
    gchat_task = getattr(app.state, "google_chat_listener_task", None)
    if gchat_task is not None:
        try:
            await gchat_task
        except Exception:
            pass
    slack_socket_stop = getattr(app.state, "slack_socket_stop", None)
    if slack_socket_stop is not None:
        slack_socket_stop.set()
    slack_socket_task = getattr(app.state, "slack_socket_task", None)
    if slack_socket_task is not None:
        try:
            await slack_socket_task
        except Exception:
            pass
    try:
        from app.services import app_log_service

        app_log_service.stop()
    except Exception:
        pass
    memory_monitor_stop = getattr(app.state, "memory_monitor_stop", None)
    if memory_monitor_stop is not None:
        memory_monitor_stop.set()
    license_refresher_stop = getattr(app.state, "license_refresher_stop", None)
    if license_refresher_stop is not None:
        license_refresher_stop.set()
    license_refresher_task = getattr(app.state, "license_refresher_task", None)
    if license_refresher_task is not None:
        try:
            await license_refresher_task
        except Exception:
            pass
    try:
        from app.services.dashboard_run_jobs import runner as _run_job_runner
        await _run_job_runner.stop()
    except Exception:
        pass
    try:
        from app.core import db_idle_reaper
        await db_idle_reaper.stop()
    except Exception:
        pass
    scheduler.shutdown()

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_dirs=["app"],
        reload_excludes=["uploads/*", "**/uploads/*", "*.parquet", "*.pbix", "*.qvd"],
        workers=20
    )

# Bound new resource payloads without changing legacy upload contracts.
from app.services.artifact_body_limit import ArtifactBodyLimit
app.add_middleware(ArtifactBodyLimit)
# Site-wide security headers (fills gaps; route-set headers win).
from app.core.security_headers import SecurityHeadersMiddleware
app.add_middleware(SecurityHeadersMiddleware)
# Audit provenance: request id (validated or minted, echoed as X-Request-ID),
# opaque session id, client IP via trusted proxies, user agent — bound in a
# contextvar every audit producer reads (app/ee/audit/context.py).
from starlette.middleware.base import BaseHTTPMiddleware
from app.ee.audit import context as _audit_context
app.add_middleware(BaseHTTPMiddleware, dispatch=_audit_context.middleware)
# Outermost: reject control characters in the URL before any routing.
app.add_middleware(ControlCharGuardMiddleware)
from app.core.workspace_access import SignupIntentMiddleware
app.add_middleware(SignupIntentMiddleware)
# Which routes ran, for the worker memory growth warning.
from app.core.memory_monitor import MemoryActivityMiddleware
app.add_middleware(MemoryActivityMiddleware)
