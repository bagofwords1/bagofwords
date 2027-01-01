from typing import AsyncGenerator
from fastapi import Depends
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi_users import exceptions as fastapi_users_exceptions
from fastapi_users.db import SQLAlchemyUserDatabase
from app.settings.database import create_session_factory, create_async_session_factory, create_async_database_engine
from app.models.user import User
from app.models.organization import Organization
from fastapi import HTTPException
from fastapi import Request
from typing import Optional
from sqlalchemy import select
from app.models.oauth_account import OAuthAccount

from app.settings import config
from app.errors import AppError, ErrorCode

# Create a session factory at the start to reuse
SessionLocal = create_session_factory()

# Create an async session factory at the start to reuse
# async_session_maker = create_async_session_factory()
# Create an async engine
engine = create_async_database_engine()

# Create an async session maker
async_session_maker = create_async_session_factory()

async def get_db():
    try:
        db = SessionLocal()
        yield db
    finally:
        db.close()

async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            # Belt-and-suspenders: ensure the connection isn't returned to the
            # pool in `idle in transaction` state. Rollback on a committed
            # session is a no-op; on a read-only session it ends the implicit
            # transaction asyncpg opened for the SELECT.
            await session.rollback()

async def get_async_db() -> AsyncSession:
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            # A long-running SSE handler may close the session early to
            # release its pool slot before the response finishes streaming
            # (see completion_service.create_completion_stream). Rollback
            # on an already-closed session would raise — swallow it here
            # because cleanup is best-effort.
            try:
                await session.rollback()
            except Exception:
                pass

async def release_request_db(db: AsyncSession) -> None:
    """Return the request's pooled connection to the pool NOW, instead of when
    FastAPI tears down ``get_async_db`` after the response is sent.

    Read endpoints otherwise hold their connection (idle in transaction) across
    response serialization, so a burst of them pins the pool for each request's
    full wall-time and starves it (the QueuePool timeout / 500s under load).
    Calling this right after the response object is built frees the slot before
    serialization. Mirrors the early-release in
    ``completion_service.create_completion_stream`` for the SSE path.

    Safe ONLY when the caller will not touch ``db`` again and the value it is
    about to return is detached-safe (a Pydantic model / plain data, not lazy
    ORM objects). ``get_async_db``'s ``finally`` already tolerates the early
    close (its rollback is wrapped in try/except).
    """
    try:
        await db.commit()  # end the read txn; no-op commit for pure reads
    except Exception:
        pass
    try:
        await db.close()   # returns the connection to the pool
    except Exception:
        pass


class UserDatabase(SQLAlchemyUserDatabase):
    """Creates an account without committing it.

    ``UserManager`` commits once the account's memberships are written too, so
    a failure in between (a lock, a dropped connection) cannot leave an account
    that belongs to no organization and can never register again.
    """

    async def create(self, create_dict):
        user = self.user_table(**create_dict)
        self.session.add(user)
        try:
            await self.session.flush()
        except IntegrityError:
            # Lost a race for the same address.
            await self.session.rollback()
            raise fastapi_users_exceptions.UserAlreadyExists() from None
        await self.session.refresh(user)
        return user


async def get_user_db(session: AsyncSession = Depends(get_async_db)):
    # Share the request's main DB session (get_async_db) instead of opening a
    # second one via get_async_session. FastAPI caches get_async_db per request,
    # so the fastapi-users auth lookup, current_user, and the route handler all
    # use ONE pooled connection — previously every authenticated request checked
    # out TWO connections from the same pool for its whole lifetime, halving
    # effective concurrency (the pool-exhaustion knee sat at ~pool_size/2). This
    # also lets release_request_db actually free the request's only connection.
    yield UserDatabase(session, User, OAuthAccount)

async def resolve_organization(request: Request, db: AsyncSession) -> Organization:
    """Resolve the request's organization from the X-Organization-Id header or
    API key, WITHOUT enforcing that the caller belongs to it.

    Callers that already establish the principal separately (e.g. MCP auth,
    which returns (user, org) and enforces membership itself) use this. Regular
    HTTP routes go through ``get_current_organization``, which layers the
    membership check on top.
    """
    # OAuth access tokens are tenant-bound. Resolve them before considering a
    # caller-controlled organization header so a token can never be replayed
    # into another tenant. ``current_user`` caches this context on request.state.
    oauth_context = getattr(request.state, "oauth_token_context", None)
    auth_header = request.headers.get("Authorization", "")
    if oauth_context is not None:
        return oauth_context.organization
    if auth_header.startswith("Bearer bow_oauth_"):
        from app.services.oauth_server_service import OAuthServerService

        oauth_context = await OAuthServerService().validate_access_token_context(
            db,
            auth_header[7:],
            required_scope="app",
        )
        if not oauth_context:
            raise AppError.unauthorized(
                ErrorCode.API_KEY_INVALID,
                "Invalid, expired, or insufficiently scoped OAuth token",
            )
        request.state.oauth_token_context = oauth_context
        return oauth_context.organization

    organization_id: Optional[str] = request.headers.get("X-Organization-Id")

    if organization_id:
        # Header provided - use it
        organization = await db.execute(select(Organization).filter(Organization.id == organization_id))
        organization = organization.scalar_one_or_none()
        if not organization:
            raise AppError.not_found(ErrorCode.ORG_NOT_FOUND, "Organization not found")
        return organization

    # No header - try to get from API key
    api_key = request.headers.get("X-API-Key") or ""
    if api_key.startswith("bow_") or (
        auth_header.startswith("Bearer bow_")
        and not auth_header.startswith("Bearer bow_oauth_")
    ):
        from app.services.api_key_service import ApiKeyService
        api_key_service = ApiKeyService()

        key = api_key if api_key.startswith("bow_") else auth_header[7:]
        org = await api_key_service.get_organization_by_api_key(db, key)
        if org:
            return org
        # API key was provided but is invalid/expired
        raise AppError.unauthorized(ErrorCode.API_KEY_INVALID, "Invalid or expired API key")

    raise AppError.bad_request(ErrorCode.ORG_HEADER_REQUIRED, "Organization ID header missing")


async def ensure_path_organization_matches(
    request: Request, db: AsyncSession = Depends(get_async_db)
) -> None:
    """Reject requests whose ``{organization_id}`` path segment differs from
    the organization the caller is authorized against.

    Permission checks resolve the org from the X-Organization-Id header / API
    key, while services act on the org named in the path. Without this check a
    caller authorized in org A could operate on org B by changing the path.
    Mount as a router-level dependency; routes without the path param pass.
    """
    path_org_id = request.path_params.get("organization_id")
    if path_org_id is None:
        return
    organization = await resolve_organization(request, db)
    if str(path_org_id) != str(organization.id):
        raise HTTPException(status_code=403, detail="Organization mismatch")


def __getattr__(name: str):
    """Lazily expose the enforcing ``get_current_organization`` from core.auth.

    The enforcing dependency needs ``current_user`` as a sub-dependency, which
    lives in ``app.core.auth`` — and core.auth imports session providers from
    this module, so importing it eagerly here would be a circular import at load
    time. PEP 562 module ``__getattr__`` defers that import until the symbol is
    actually looked up (route-registration time), by which point core.auth has
    finished loading. Every ``from app.dependencies import get_current_organization``
    keeps working unchanged.
    """
    if name == "get_current_organization":
        from app.core.auth import get_current_organization
        return get_current_organization
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _locale_from_org(organization: Optional[Organization]) -> Optional[str]:
    """Extract org's configured locale, if any. Returns None when unset or invalid."""
    if organization is None or organization.settings is None:
        return None
    cfg_dict = getattr(organization.settings, "config", None) or {}
    if not isinstance(cfg_dict, dict):
        return None
    candidate = cfg_dict.get("locale")
    if candidate in config.settings.bow_config.i18n.enabled_locales:
        return candidate
    return None


async def get_current_locale(request: Request) -> str:
    """Resolve the effective locale for the current request.

    Priority: X-Locale header override (must be in enabled_locales) →
    system default. Unauthed-safe: no DB access. Authed callers that need
    org-aware resolution should use `get_org_locale` instead.
    """
    enabled = config.settings.bow_config.i18n.enabled_locales
    override = request.headers.get("X-Locale")
    if override and override in enabled:
        return override
    return config.settings.bow_config.i18n.default_locale


async def _resolve_organization_dep(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
) -> Organization:
    """Depends-compatible wrapper around ``resolve_organization`` (no membership
    enforcement). Used by the locale/MCP-enabled read helpers below, which don't
    gate access themselves — the route's own ``get_current_organization`` /
    ``@requires_permission`` dependency enforces membership."""
    return await resolve_organization(request, db)


async def get_org_locale(
    request: Request,
    organization: Organization = Depends(_resolve_organization_dep),
) -> str:
    """Effective locale for authed requests: header override → org → default."""
    enabled = config.settings.bow_config.i18n.enabled_locales
    override = request.headers.get("X-Locale")
    if override and override in enabled:
        return override
    org_locale = _locale_from_org(organization)
    if org_locale:
        return org_locale
    return config.settings.bow_config.i18n.default_locale


async def require_mcp_enabled(
    organization: Organization = Depends(_resolve_organization_dep)
) -> Organization:
    """Dependency to ensure MCP is enabled for the organization."""
    if not organization.settings:
        raise AppError.forbidden(ErrorCode.MCP_DISABLED, "MCP integration is not enabled for this organization")

    mcp_config = organization.settings.get_config("mcp_enabled")
    if not mcp_config or not getattr(mcp_config, "value", False):
        raise AppError.forbidden(ErrorCode.MCP_DISABLED, "MCP integration is not enabled for this organization")

    return organization
