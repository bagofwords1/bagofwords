"""
OAuth Delegated Credentials Service.

Handles OAuth authorization code flow for per-user data source authentication.
Maps connection types to their OAuth provider configuration and manages token lifecycle.
"""
import asyncio
import base64
import contextlib
import hashlib
import json
import os
import time
import weakref
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.egress import Policy, pinned_async_client, tls_kwargs
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy import select

from app.models.connection import Connection
from app.models.data_source import DataSource
from app.models.user_connection_credentials import UserConnectionCredentials
from app.settings.logging_config import get_logger

logger = get_logger(__name__)


def parse_expires_at(value: Optional[str]) -> Optional[datetime]:
    """Parse an OAuth ``expires_at`` ISO string into a naive UTC datetime.

    Token responses encode ``expires_at`` as an RFC3339 string with a UTC
    offset (e.g. ``2026-06-02T10:09:32+00:00``), which ``datetime.fromisoformat``
    turns into a timezone-aware datetime. The ``user_connection_credentials``
    columns are ``TIMESTAMP WITHOUT TIME ZONE`` (matching ``created_at`` /
    ``updated_at``, which use naive UTC), and asyncpg rejects aware datetimes
    for those columns. Normalize to naive UTC so the value is consistent with
    the rest of the schema and storable on PostgreSQL.
    """
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ---------------------------------------------------------------------------
# PKCE helpers (extracted from auth_providers.py for reuse)
# ---------------------------------------------------------------------------

def generate_pkce_pair() -> Tuple[str, str]:
    """Generate PKCE code_verifier and S256 code_challenge."""
    verifier_bytes = os.urandom(64)
    code_verifier = base64.urlsafe_b64encode(verifier_bytes).decode().rstrip("=")
    challenge = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(challenge).decode().rstrip("=")
    return code_verifier, code_challenge


# ---------------------------------------------------------------------------
# OAuth provider mapping
# ---------------------------------------------------------------------------

def _priority_domain(service_root: str) -> Optional[str]:
    """Derive Priority's OAuth host from an OData service root.

    Priority defines PRIORITY_DOMAIN as "whatever comes before the 'odata'
    segment" of the service URL, e.g.
      https://priority.acme.local/odata/Priority/tabula.ini/acme
        -> https://priority.acme.local
    A sub-path before /odata is preserved, since some on-prem IIS deployments
    host Priority under a virtual directory.
    """
    if not service_root:
        return None
    parts = urlsplit(service_root)
    if not parts.scheme or not parts.netloc:
        return None
    path = parts.path or ""
    idx = path.lower().find("/odata")
    prefix = path[:idx] if idx >= 0 else ""
    return urlunsplit((parts.scheme, parts.netloc, prefix.rstrip("/"), "", ""))


def _connection_config(connection: Connection) -> dict:
    config = getattr(connection, "config", None)
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            return {}
    return config if isinstance(config, dict) else {}


async def warm_sap_business_one_oidc(connection: Connection) -> None:
    """Find a SAP Business One landscape's OpenID Connect endpoints before
    `get_oauth_params` is asked for them.

    That function is synchronous and must not wait on the network, so the
    lookup (two requests to the customer's servers) happens here, off the
    event loop, and is cached for the process. A no-op for other types and
    once the endpoints are known. A failed lookup is left for
    `get_oauth_params` to report.
    """
    if getattr(connection, "type", None) != "sap_business_one":
        return
    from app.data_sources.clients.sap_business_one_client import oidc_endpoints
    cfg = _connection_config(connection)
    if not (cfg.get("sld_url") or "").strip():
        return
    try:
        await asyncio.to_thread(oidc_endpoints, cfg.get("sld_url"), cfg.get("verify_ssl", True), True)
    except Exception as e:
        logger.warning("SAP Business One OIDC discovery failed for connection %s: %s", connection.id, e)


def get_oauth_params(connection: Connection) -> dict:
    """Return OAuth provider config for a connection type.

    Returns dict with keys:
        authorize_url, token_url, client_id, client_secret,
        scopes, provider_name
    """
    creds = connection.decrypt_credentials() or {}
    conn_type = connection.type

    if conn_type in ("powerbi", "ms_fabric", "sharepoint", "sharepoint_lists", "onedrive", "outlook_mail", "onenote", "teams_messages"):
        tenant_id = creds.get("tenant_id")
        if not tenant_id:
            raise ValueError(f"Connection {connection.id} missing tenant_id in credentials")

        client_id = creds.get("oauth_client_id") or creds.get("client_id")
        client_secret = creds.get("oauth_client_secret") or creds.get("client_secret")

        if not client_id or not client_secret:
            raise ValueError(f"Connection {connection.id} missing client_id/client_secret for OAuth")

        scopes_map = {
            "powerbi": "https://analysis.windows.net/powerbi/api/.default offline_access",
            # Fabric Warehouse/Lakehouse SQL endpoints authenticate with Azure SQL
            # tokens (aud=database.windows.net), NOT Fabric API tokens — the latter
            # are rejected by the SQL endpoint with login error 18456. Requires the
            # app registration to have the "Azure SQL Database / user_impersonation"
            # delegated permission with admin consent. (Matches _OBO_SCOPES.)
            "ms_fabric": "https://database.windows.net/user_impersonation offline_access",
            # Graph delegated scopes for file access. `Sites.Read.All` covers
            # SharePoint sites; `Files.Read.All` covers personal OneDrive and
            # files shared with the user. `openid profile offline_access` give
            # us the user identity + refresh token.
            "sharepoint": "openid profile offline_access Files.Read.All Sites.Read.All User.Read",
            # Lists connector reads list items over the same Graph resource;
            # `Sites.Read.All` is the one delegated permission it needs.
            "sharepoint_lists": "openid profile offline_access Sites.Read.All User.Read",
            "onedrive": "openid profile offline_access Files.Read.All User.Read",
            # Outlook mail is surfaced through the same Graph file-tool surface;
            # `Mail.Read` covers reading + $search over the signed-in user's
            # messages. Without this entry the authorize route raised "OAuth not
            # supported for connection type: outlook_mail", so its only usable
            # auth mode (Sign in with Microsoft) was unreachable.
            "outlook_mail": "openid profile offline_access Mail.Read User.Read",
            # OneNote is delegated-only (Microsoft retired app-only tokens for
            # the OneNote APIs in March 2025). `Notes.Read` covers the user's
            # own notebooks; `Notes.Read.All` is what reaches SHARED/team
            # notebooks, which is the common deployment.
            "onenote": "openid profile offline_access Notes.Read Notes.Read.All User.Read",
            # Teams knowledge source: Graph Search over chatMessage plus thread
            # reads. Chat.Read reaches the user's chats; ChannelMessage.Read.All
            # (admin consent) reaches channel posts in teams they joined.
            "teams_messages": (
                "openid profile offline_access User.Read Chat.Read "
                "ChannelMessage.Read.All Team.ReadBasic.All Channel.ReadBasic.All"
            ),
        }

        scopes = scopes_map[conn_type]
        # Write actions a connection admin turned on (send_email, post_message,
        # ...) need their own delegated scopes: Mail.ReadWrite, Mail.Send,
        # ChannelMessage.Send. Recorded on the connection when its tools change.
        cfg = connection.config
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except Exception:
                cfg = {}
        extra = [x for x in ((cfg or {}).get("action_scopes") or []) if isinstance(x, str) and x not in scopes.split()]
        if extra:
            scopes = f"{scopes} {' '.join(extra)}"
        if conn_type == "outlook_mail" and str((cfg or {}).get("mailbox") or "").strip():
            # A named shared mailbox is someone else's mailbox to Graph: each
            # mail permission needs its ".Shared" form next to it.
            shared = [f"{x}.Shared" for x in scopes.split()
                      if x in ("Mail.Read", "Mail.ReadWrite", "Mail.Send") and f"{x}.Shared" not in scopes.split()]
            if shared:
                scopes = f"{scopes} {' '.join(shared)}"
        authority = (os.getenv("BOW_GRAPH_TOKEN_BASE_URL") or "https://login.microsoftonline.com").rstrip("/")
        return {
            "authorize_url": f"{authority}/{tenant_id}/oauth2/v2.0/authorize",
            "token_url": f"{authority}/{tenant_id}/oauth2/v2.0/token",
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": scopes,
            "provider_name": "microsoft",
        }

    if conn_type in ("google_drive", "gmail_mail"):
        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")

        if not client_id or not client_secret:
            product = "Google Drive" if conn_type == "google_drive" else "Gmail"
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id/oauth_client_secret for {product}. "
                "Configure these in the connection credentials."
            )

        if conn_type == "google_drive":
            # Drive + Sheets read-only. Google-native spreadsheets are read via
            # Sheets API while all other Drive content uses Drive API.
            scopes = (
                "openid email profile "
                "https://www.googleapis.com/auth/drive.readonly "
                "https://www.googleapis.com/auth/spreadsheets.readonly"
            )
        else:
            # Read/search only. Drafting, labels and sending are deliberately
            # excluded from the native connector's first release.
            scopes = (
                "openid email profile "
                "https://www.googleapis.com/auth/gmail.readonly"
            )

        return {
            "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_url": "https://oauth2.googleapis.com/token",
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": scopes,
            "provider_name": "google",
        }

    if conn_type in ("mcp", "custom_api"):
        # Pre-configured OAuth client for an MCP server OR a Custom API (e.g. the
        # "X Write" preset: POST /2/tweets with the user's X token). The admin
        # registered an OAuth client at the identity provider (which may or may
        # not be the server itself); the per-user dance is standard
        # authorization-code + PKCE. RFC 8707 resource indicator is optional but
        # recommended so the issued token is audience-bound to the server URL.
        # Endpoints + client may be admin-supplied OR obtained via Dynamic Client
        # Registration (mcp_dcr_service.ensure_mcp_oauth_config, run before this in
        # the authorize route). client_secret is OPTIONAL — DCR public clients
        # (token_endpoint_auth_method="none", e.g. Notion) use PKCE only.
        authorize_url = creds.get("authorize_url")
        token_url = creds.get("token_url")
        client_id = creds.get("client_id")
        client_secret = creds.get("client_secret")
        if not (authorize_url and token_url and client_id):
            raise ValueError(
                f"MCP connection {connection.id} OAuth is missing authorize_url / token_url / "
                "client_id (run discovery + DCR, or supply them in credentials)."
            )
        # How the token endpoint authenticates the client. Stored on the
        # connection when the admin OAuth app is configured; DCR public clients
        # have no secret. Fall back to Basic auth for X (api.x.com) so existing
        # X connections created before this field existed still work without
        # being recreated — X rejects client_secret-in-body with 401.
        token_endpoint_auth_method = creds.get("token_endpoint_auth_method")
        if not token_endpoint_auth_method:
            if "api.x.com" in (token_url or ""):
                token_endpoint_auth_method = "client_secret_basic"
            elif client_secret:
                token_endpoint_auth_method = "client_secret_post"
            else:
                token_endpoint_auth_method = "none"
        return {
            "authorize_url": authorize_url,
            "token_url": token_url,
            "client_id": client_id,
            "client_secret": client_secret,  # may be None (public client)
            # An admin's explicit scopes win; otherwise what DCR discovery
            # derived from the server (401 challenge / resource metadata).
            "scopes": creds.get("scopes") or creds.get("discovered_scopes") or "",
            "audience": creds.get("audience"),
            "token_endpoint_auth_method": token_endpoint_auth_method,
            "provider_name": "mcp",
            # The connection's Verify SSL switch also covers its token
            # endpoint: a self-hosted server's identity provider usually has a
            # certificate from the same internal CA.
            "verify_ssl": _connection_config(connection).get("verify_ssl", True),
        }

    if conn_type == "gitlab":
        # GitLab is its own OAuth server, on the customer's instance (also
        # self-managed and air-gapped): {instance}/oauth/authorize and
        # /oauth/token, relative URL root kept. The admin registers the
        # application in GitLab (Admin area > Applications) and saves its id
        # and secret as the connection's system credentials.
        from app.data_sources.clients.gitlab_client import normalize_instance_url
        cfg = _connection_config(connection)
        instance_url = normalize_instance_url(cfg.get("instance_url") or "https://gitlab.com")
        client_id = creds.get("client_id")
        if not client_id:
            raise ValueError(
                f"Connection {connection.id} has no GitLab OAuth application. Register one in GitLab "
                "(Admin area > Applications) and save its Application ID and Secret on the connection."
            )
        # read_api for the read tools; `api` joins only once a write tool
        # (comment, approve, open MR/issue) is turned on (config.action_scopes,
        # kept by ConnectionService._refresh_action_scopes). read_user lets the
        # sign-in check who signed in.
        scopes = ["read_api", "read_user"]
        for extra in (cfg.get("action_scopes") or []):
            if isinstance(extra, str) and extra not in scopes:
                scopes.append(extra)
        return {
            "authorize_url": f"{instance_url}/oauth/authorize",
            "token_url": f"{instance_url}/oauth/token",
            "client_id": client_id,
            "client_secret": creds.get("client_secret"),
            "scopes": " ".join(scopes),
            "token_endpoint_auth_method": "client_secret_post" if creds.get("client_secret") else "none",
            "provider_name": "gitlab",
            "verify_ssl": cfg.get("verify_ssl", True),
        }

    if conn_type == "servicenow":
        # ServiceNow OAuth endpoints are instance-specific (unlike Google /
        # Microsoft): {instance_url}/oauth_auth.do and /oauth_token.do. The
        # instance URL lives in the connection *config*, not credentials.
        import json as _json
        config = connection.config
        if isinstance(config, str):
            try:
                config = _json.loads(config)
            except (TypeError, ValueError):
                config = {}
        instance_url = ((config or {}).get("instance_url") or "").rstrip("/")
        if not instance_url:
            raise ValueError(f"Connection {connection.id} missing instance_url in config for ServiceNow OAuth")

        client_id = creds.get("oauth_client_id")
        # Secret is optional: a ServiceNow OAuth app marked "public client"
        # authenticates with PKCE only (no secret at the token endpoint).
        client_secret = creds.get("oauth_client_secret")
        if not client_id:
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id for ServiceNow OAuth. "
                "Register an OAuth app in the instance (System OAuth → Application Registry) and save its "
                "client ID (and secret, unless it's a public client) on the connection."
            )

        return {
            "authorize_url": f"{instance_url}/oauth_auth.do",
            "token_url": f"{instance_url}/oauth_token.do",
            "client_id": client_id,
            "client_secret": client_secret,  # None → public client (PKCE only)
            # `useraccount` is ServiceNow's standard delegated scope: the token
            # acts as the signing-in user. Refresh tokens are always issued
            # (default ~100-day lifetime); no offline_access-style scope exists.
            "scopes": "useraccount",
            "provider_name": "servicenow",
        }

    if conn_type == "documentum":
        # OTDS (OpenText Directory Services) is the OAuth2 authorization server
        # in front of every Documentum 23.4+ repository. The admin registers a
        # confidential OAuth client in OTDS (with BOW's redirect URI) and saves
        # it as the connection's "OTDS OAuth client" system credentials; the
        # same client also powers per-user impersonation. Endpoints are
        # per-tenant, derived from the OTDS URL.
        otds_url = (creds.get("otds_url") or "").rstrip("/")
        if otds_url.endswith("/otdsws"):
            otds_url = otds_url[: -len("/otdsws")]
        client_id = creds.get("oauth_client_id") or creds.get("client_id")
        client_secret = creds.get("oauth_client_secret") or creds.get("client_secret")
        if not (otds_url and client_id and client_secret):
            raise ValueError(
                f"Connection {connection.id} needs OTDS OAuth client credentials (OTDS URL, client ID, client secret) "
                "for Documentum sign-in. Save an 'OTDS OAuth client' on the connection first."
            )
        return {
            "authorize_url": f"{otds_url}/otdsws/oauth2/auth",
            "token_url": f"{otds_url}/otdsws/oauth2/token",
            "client_id": client_id,
            "client_secret": client_secret,
            # OTDS scopes are optional; `otds:roles` is what OpenText's own
            # clients request. Refresh tokens are issued when the OAuth client
            # allows them (default on).
            "scopes": creds.get("oauth_scopes") or "otds:roles",
            "provider_name": "documentum",
        }

    if conn_type == "monday":
        # monday.com OAuth endpoints are global (auth.monday.com) for all
        # regions — an EU account still authorizes against the global host.
        # The admin registers an app in the Developer Center and saves its
        # client id/secret on the connection (api_token credentials schema).
        # monday access tokens DO NOT expire and no refresh token is issued,
        # so there is no refresh path — a 401 later means re-connect.
        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id/oauth_client_secret for monday.com OAuth. "
                "Create an app in monday.com's Developer Center (with this server's redirect URL) and save its "
                "client ID and secret on the connection."
            )

        return {
            "authorize_url": "https://auth.monday.com/oauth2/authorize",
            "token_url": "https://auth.monday.com/oauth2/token",
            "client_id": client_id,
            "client_secret": client_secret,
            # Read-only scopes: enough to index boards and run queries as the
            # signed-in user. Write scopes are deliberately excluded. `me:read`
            # covers the Query.me identity probe in test_connection — personal
            # API tokens carry it implicitly, delegated tokens must request it.
            "scopes": "me:read boards:read workspaces:read users:read account:read",
            "provider_name": "monday",
        }

    if conn_type == "priority_erp":
        # Priority's OAuth2 is ON-PREMISE ONLY — its own guide states it is
        # "relevant only for on-prem (non-SaaS) installations" — and needs the
        # paid External ID module with users signing into the Priority UI via an
        # external IdP. Cloud tenants have no OAuth at all and use per-user PATs.
        #
        # Endpoints are per-tenant, like ServiceNow rather than Microsoft:
        # PRIORITY_DOMAIN is "whatever comes before the 'odata' segment" of the
        # service root, which lives in the connection *config*, not credentials.
        import json as _json
        config = connection.config
        if isinstance(config, str):
            try:
                config = _json.loads(config)
            except (TypeError, ValueError):
                config = {}
        service_root = ((config or {}).get("service_root") or "").strip()
        if not service_root:
            raise ValueError(
                f"Connection {connection.id} missing service_root in config for Priority ERP OAuth"
            )
        domain = _priority_domain(service_root)
        if not domain:
            raise ValueError(
                f"Connection {connection.id} service_root is not a Priority OData URL "
                "(expected https://<host>/odata/Priority/<tabula>.ini/<company>)"
            )

        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id/oauth_client_secret for "
                "Priority ERP OAuth. Register an application in Priority (System Management → "
                "System Maintenance → Users → Manage IDs Externally → External Applications), "
                "add this server's redirect URL, and save the generated Application ID and "
                "Secret ID on the connection."
            )

        return {
            "authorize_url": f"{domain}/accounts/connect/authorize",
            "token_url": f"{domain}/accounts/connect/token",
            "client_id": client_id,
            "client_secret": client_secret,
            # Priority documents exactly this scope pair for the REST API.
            "scopes": "openid rest_api",
            # "Client Authentication: Send as Basic Auth header" — Priority is a
            # confidential client and rejects a body-carried secret.
            "token_endpoint_auth_method": "client_secret_basic",
            "provider_name": "priority_erp",
        }

    if conn_type == "sap_business_one":
        # SAP Business One signs members in at its own authentication server
        # (OpenID Connect), on the customer's landscape. The admin registers a
        # Web App in the Extension Single Sign-On Manager and saves its client
        # ID and secret on the connection; the authorization and token
        # endpoints are not typed in but found through the System Landscape
        # Directory (see warm_sap_business_one_oidc, which every caller of
        # this function awaits first for this type).
        from app.data_sources.clients.sap_business_one_client import oidc_endpoints
        cfg = _connection_config(connection)
        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} has no SAP Business One sign-in client. Register a Web App "
                "in the Extension Single Sign-On Manager, add this server's redirect URL to it, and "
                "save its client ID and secret on the connection."
            )
        if not (cfg.get("sld_url") or "").strip():
            raise ValueError(
                f"Connection {connection.id} has no SLD URL. Signing in with SAP Business One needs the "
                "System Landscape Directory address (for example https://b1server:40000) on the connection."
            )
        endpoints = oidc_endpoints(cfg.get("sld_url"), cfg.get("verify_ssl", True))
        if not endpoints:
            raise ValueError(
                f"Connection {connection.id}: the SAP Business One authentication server could not be "
                "found through the System Landscape Directory. Check the SLD URL and that an identity "
                "provider is activated."
            )
        return {
            "authorize_url": endpoints["authorization_endpoint"],
            "token_url": endpoints["token_endpoint"],
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": "openid",
            "token_endpoint_auth_method": "client_secret_post",
            "provider_name": "sap_business_one",
            "verify_ssl": cfg.get("verify_ssl", True),
        }

    if conn_type == "workday":
        # Per-tenant endpoints, ServiceNow-style: the token endpoint is the
        # API host's /ccx/oauth2/<tenant>/token; the authorization endpoint is
        # the one View API Clients shows for the sign-in client (often on the
        # UI host), defaulting to <host>/<tenant>/authorize. The sign-in client
        # is an API client registered with the Authorization Code grant — not
        # the API Client for Integrations the connection itself uses.
        from app.data_sources.clients.workday_client import WorkdayClient
        cfg = _connection_config(connection)
        try:
            base_url, derived_tenant = WorkdayClient._normalize_host(cfg.get("host") or "")
        except ValueError as exc:
            raise ValueError(f"Connection {connection.id}: {exc}")
        tenant = (cfg.get("tenant") or derived_tenant or "").strip().strip("/")
        if not tenant:
            raise ValueError(f"Connection {connection.id} missing tenant in config for Workday OAuth")
        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing the sign-in API client for Workday OAuth. Register an "
                "API client with the Authorization Code grant and this server's redirect URL (Register API "
                "Client), then save its client ID and secret on the connection."
            )
        authorize_url = (cfg.get("oauth_authorize_url") or "").strip() or f"{base_url}/{tenant}/authorize"
        return {
            "authorize_url": authorize_url,
            "token_url": f"{base_url}/ccx/oauth2/{tenant}/token",
            "client_id": client_id,
            "client_secret": client_secret,
            # Access is decided by the API client's functional areas and the
            # user's own security groups; Workday takes no scope parameter.
            "scopes": "",
            "token_endpoint_auth_method": "client_secret_basic",
            "provider_name": "workday",
            "verify_ssl": cfg.get("verify_ssl", True),
        }

    if conn_type == "sage_intacct":
        # The REST API's own authorization server, next to the API base. The
        # sign-in uses the REST API client the connection is configured with
        # (or a separate one in oauth_client_id/secret).
        from app.data_sources.clients.sage_intacct_client import DEFAULT_API_URL
        cfg = _connection_config(connection)
        api_url = (cfg.get("api_url") or DEFAULT_API_URL).strip().rstrip("/")
        client_id = creds.get("oauth_client_id") or creds.get("client_id")
        client_secret = creds.get("oauth_client_secret") or creds.get("client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing the REST API client for Sage Intacct OAuth. Create an "
                "application in the Sage Intacct developer console with this server's redirect URL and save "
                "its client ID and secret on the connection."
            )
        return {
            "authorize_url": f"{api_url}/oauth2/authorize",
            "token_url": f"{api_url}/oauth2/token",
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": "offline_access",
            "token_endpoint_auth_method": "client_secret_post",
            "provider_name": "sage_intacct",
        }

    if conn_type == "snowflake":
        # Snowflake's built-in OAuth authorization server ("Snowflake OAuth", a
        # CUSTOM security integration): endpoints are account-specific, like
        # ServiceNow rather than Microsoft. The account identifier lives in the
        # connection *config*, not credentials. The admin creates the client with
        #   CREATE SECURITY INTEGRATION ... TYPE = OAUTH OAUTH_CLIENT = CUSTOM
        #     OAUTH_CLIENT_TYPE = 'CONFIDENTIAL' OAUTH_REDIRECT_URI = '<callback>'
        #     OAUTH_ISSUE_REFRESH_TOKENS = TRUE
        # and reads the client id/secret with SYSTEM$SHOW_OAUTH_CLIENT_SECRETS.
        import json as _json
        config = connection.config
        if isinstance(config, str):
            try:
                config = _json.loads(config)
            except (TypeError, ValueError):
                config = {}
        config = config or {}
        account = (config.get("account") or "").strip()
        if not account:
            raise ValueError(f"Connection {connection.id} missing account in config for Snowflake OAuth")
        # Account URLs use hyphens where the identifier has underscores
        # (ORG_NAME-ACCOUNT_NAME → org_name-account_name.snowflakecomputing.com
        # is invalid; Snowflake documents the hyphenated form for URLs).
        account_host = account.replace("_", "-").lower()
        base_url = f"https://{account_host}.snowflakecomputing.com"

        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id/oauth_client_secret for Snowflake OAuth. "
                "Create a Snowflake OAuth security integration (TYPE = OAUTH, OAUTH_CLIENT = CUSTOM) and save "
                "its client ID and secret on the connection."
            )

        # `refresh_token` asks Snowflake for a refresh token (requires
        # OAUTH_ISSUE_REFRESH_TOKENS = TRUE on the integration). Without a role
        # scope the token is bound to the user's default role; when the
        # connection pins a role, request it explicitly so the client's
        # `role=...` connect arg matches what the token authorizes.
        scopes = "refresh_token"
        role = (config.get("role") or "").strip() if isinstance(config.get("role"), str) else config.get("role")
        if role:
            scopes += f" session:role:{role}"

        return {
            "authorize_url": f"{base_url}/oauth/authorize",
            "token_url": f"{base_url}/oauth/token-request",
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": scopes,
            # Snowflake's token endpoint authenticates confidential clients with
            # HTTP Basic (client_id:client_secret in the Authorization header).
            "token_endpoint_auth_method": "client_secret_basic",
            "provider_name": "snowflake",
        }

    if conn_type == "bigquery":
        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")

        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id/oauth_client_secret for BigQuery OAuth. "
                "Configure these in the connection credentials."
            )

        return {
            "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_url": "https://oauth2.googleapis.com/token",
            "client_id": client_id,
            "client_secret": client_secret,
            # No `offline_access` here — that is a Microsoft scope Google
            # rejects with invalid_scope. Google issues refresh tokens via the
            # `access_type=offline` + `prompt=consent` authorize params, which
            # the authorize route already sends for provider_name == "google".
            "scopes": "https://www.googleapis.com/auth/bigquery.readonly",
            "provider_name": "google",
        }

    if conn_type == "sap_datasphere":
        # Datasphere OAuth endpoints are tenant-specific (the tenant's XSUAA/IAS
        # auth server), shown in Administration → App Integration and stored in
        # the connection *config*. Per-user sign-in uses a separate "Interactive
        # Usage" OAuth client (authorization_code); its client_id/secret live in
        # credentials as oauth_client_id/oauth_client_secret, falling back to the
        # technical-user client if the interactive one wasn't configured.
        import json as _json
        config = connection.config
        if isinstance(config, str):
            try:
                config = _json.loads(config)
            except (TypeError, ValueError):
                config = {}
        config = config or {}
        authorize_url = (config.get("authorization_url") or "").strip()
        token_url = (config.get("token_url") or "").strip()
        if not authorize_url or not token_url:
            raise ValueError(
                f"Connection {connection.id} missing authorization_url/token_url in config for SAP Datasphere OAuth"
            )

        client_id = creds.get("oauth_client_id") or creds.get("client_id")
        client_secret = creds.get("oauth_client_secret") or creds.get("client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing an Interactive OAuth client_id/client_secret for SAP Datasphere"
            )

        return {
            "authorize_url": authorize_url,
            "token_url": token_url,
            "client_id": client_id,
            "client_secret": client_secret,
            # Datasphere issues refresh tokens for the authorization_code grant by
            # default; no scope parameter is required for consumption-API access.
            "scopes": (config.get("scopes") or "").strip(),
            "provider_name": "sap_datasphere",
            "token_endpoint_auth_method": "client_secret_post",
        }

    if conn_type == "slack_messages":
        client_id = creds.get("oauth_client_id")
        client_secret = creds.get("oauth_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"Connection {connection.id} missing oauth_client_id/oauth_client_secret for Slack. "
                "Configure the Slack app's Client ID and Secret in the connection credentials."
            )
        # USER token scopes, all read-only. They are sent as `user_scope` (see
        # the authorize route): sent as `scope` Slack would mint a bot token,
        # which sees only channels the bot was invited to and cannot search.
        # DM scopes are always requested: whether an agent reads DMs is a
        # per-agent choice made after sign-in, on the same token.
        from app.data_sources.clients.slack_messages_client import DM_SCOPES, REQUIRED_SCOPES
        scopes = [*REQUIRED_SCOPES, *DM_SCOPES]
        return {
            "authorize_url": "https://slack.com/oauth/v2/authorize",
            "token_url": "https://slack.com/api/oauth.v2.access",
            "client_id": client_id,
            "client_secret": client_secret,
            "scopes": ",".join(scopes),
            "provider_name": "slack",
            "token_endpoint_auth_method": "client_secret_post",
        }

    raise ValueError(f"OAuth not supported for connection type: {conn_type}")


def normalize_slack_token_response(token_data: dict) -> dict:
    """Pull the USER token out of a Slack ``oauth.v2.access`` response.

    Slack answers HTTP 200 with ``ok: false`` on failure. The code exchange
    puts the user token under ``authed_user`` (a top-level ``access_token``
    there is a bot token, present only when bot scopes were requested); a
    token-rotation REFRESH answers flat, with ``token_type: "user"`` at the top
    level. Without rotation the token never expires — no ``expires_in``, so
    ``expires_at`` stays None and the refresh path never fires; with rotation
    it expires every 12 hours and is refreshed through this same function.
    """
    if not token_data.get("ok"):
        raise ValueError(f"Slack rejected the sign-in: {token_data.get('error') or 'unknown error'}")
    user = token_data.get("authed_user") or {}
    if not user.get("access_token") and token_data.get("token_type") == "user":
        # A token-rotation REFRESH answers flat: the user token, its refresh
        # token and expiry at the top level (the code exchange nests them).
        user = token_data
    token = user.get("access_token")
    if not token:
        raise ValueError(
            "Slack returned no user token. Add the scopes under User Token Scopes "
            "(not Bot Token Scopes) in the Slack app, then sign in again."
        )
    expires_in = user.get("expires_in")
    return {
        "access_token": token,
        "refresh_token": user.get("refresh_token"),
        "expires_at": (
            datetime.fromtimestamp(time.time() + int(expires_in), tz=timezone.utc).isoformat()
            if expires_in else None
        ),
        "token_type": "Bearer",
    }


# ---------------------------------------------------------------------------
# Client authentication at the token endpoint
# ---------------------------------------------------------------------------

def _apply_client_auth(oauth_params: dict, data: dict) -> Optional[httpx.BasicAuth]:
    """Attach client credentials to a token request per its auth method.

    Returns an ``httpx.BasicAuth`` to pass as ``auth=`` (for
    ``client_secret_basic``) or ``None``. Mutates ``data`` in place:
      - client_secret_basic → move the secret to the Authorization header,
        keep client_id OUT of the body (X rejects a body-carried secret with
        401 unauthorized_client).
      - client_secret_post  → put client_secret in the body (default).
      - none                → public client, no secret.

    The method is derived from ``token_endpoint_auth_method`` when present,
    otherwise inferred from whether a secret exists (backward-compatible with
    connections created before the field existed).
    """
    client_secret = oauth_params.get("client_secret")
    method = oauth_params.get("token_endpoint_auth_method")
    if not method:
        method = "client_secret_post" if client_secret else "none"

    if method == "client_secret_basic":
        if not client_secret:
            raise ValueError("client_secret_basic requires a client_secret")
        # Basic auth carries client_id:client_secret in the header; the body
        # must not repeat the secret. Drop client_id from the body too — X
        # authenticates it solely via the header.
        data.pop("client_id", None)
        data.pop("client_secret", None)
        return httpx.BasicAuth(oauth_params["client_id"], client_secret)

    if method == "client_secret_post":
        if client_secret:
            data["client_secret"] = client_secret
        return None

    if method == "none":
        # Public client — nothing to attach.
        return None

    raise ValueError(f"Unsupported token_endpoint_auth_method: {method}")


# ---------------------------------------------------------------------------
# Token exchange
# ---------------------------------------------------------------------------

async def exchange_code_for_tokens(
    oauth_params: dict,
    code: str,
    redirect_uri: str,
    code_verifier: Optional[str] = None,
) -> dict:
    """Exchange an authorization code for access/refresh tokens."""
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": oauth_params["client_id"],
    }
    auth = _apply_client_auth(oauth_params, data)
    if code_verifier:
        data["code_verifier"] = code_verifier
    # RFC 8707 resource indicator — audience-binds the token. Used by MCP
    # (and any provider that supports it). Ignored by providers that don't.
    if oauth_params.get("audience"):
        data["resource"] = oauth_params["audience"]

    async with pinned_async_client(Policy.ADMIN, **tls_kwargs(oauth_params.get("verify_ssl", True))) as client:
        resp = await client.post(
            oauth_params["token_url"],
            data=data,
            auth=auth,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            timeout=30,
        )

    if resp.status_code >= 400:
        logger.error(f"OAuth token exchange failed: {resp.status_code} {resp.text}")
        raise ValueError(f"OAuth token exchange failed: {resp.text}")

    token_data = resp.json()
    if oauth_params.get("provider_name") == "slack":
        return normalize_slack_token_response(token_data)
    expires_in = token_data.get("expires_in", 3600)
    return {
        "access_token": token_data["access_token"],
        "refresh_token": token_data.get("refresh_token"),
        "expires_at": datetime.fromtimestamp(
            time.time() + int(expires_in), tz=timezone.utc
        ).isoformat(),
        "token_type": token_data.get("token_type", "Bearer"),
    }


# ---------------------------------------------------------------------------
# Token refresh
# ---------------------------------------------------------------------------

async def refresh_access_token(
    oauth_params: dict,
    refresh_token: str,
) -> dict:
    """Use a refresh token to obtain new access/refresh tokens."""
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": oauth_params["client_id"],
    }
    auth = _apply_client_auth(oauth_params, data)
    if oauth_params.get("audience"):
        data["resource"] = oauth_params["audience"]

    async with pinned_async_client(Policy.ADMIN, **tls_kwargs(oauth_params.get("verify_ssl", True))) as client:
        resp = await client.post(
            oauth_params["token_url"],
            data=data,
            auth=auth,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                # GitHub's token endpoint returns form-encoded (or an HTML
                # page) unless JSON is explicitly requested.
                "Accept": "application/json",
            },
            timeout=30,
        )

    if resp.status_code >= 400:
        logger.error(f"OAuth token refresh failed: {resp.status_code} {resp.text}")
        raise ValueError(f"OAuth token refresh failed: {resp.text}")

    # Parse defensively: JSON first, then form-encoded (GitHub's default),
    # never a bare resp.json() — a non-JSON 200 used to surface as the
    # meaningless "Expecting value: line 1 column 1 (char 0)".
    try:
        token_data = resp.json()
    except Exception:
        from urllib.parse import parse_qs

        parsed = parse_qs(resp.text or "")
        token_data = {k: v[0] for k, v in parsed.items() if v}
        if not token_data.get("access_token") and not token_data.get("error"):
            snippet = (resp.text or "")[:200]
            raise ValueError(
                f"OAuth token refresh returned an unrecognized body "
                f"(content-type={resp.headers.get('content-type')}): {snippet}"
            )

    # Providers (GitHub included) report failures like bad_refresh_token as
    # HTTP 200 with an error payload — treat that as a failure, not a token.
    if token_data.get("error"):
        desc = token_data.get("error_description") or token_data["error"]
        logger.error(f"OAuth token refresh rejected: {desc}")
        raise ValueError(f"OAuth token refresh rejected: {desc}")

    if oauth_params.get("provider_name") == "slack":
        tokens = normalize_slack_token_response(token_data)
        tokens["refresh_token"] = tokens.get("refresh_token") or refresh_token
        return tokens
    expires_in = token_data.get("expires_in", 3600)
    return {
        "access_token": token_data["access_token"],
        "refresh_token": token_data.get("refresh_token", refresh_token),
        "expires_at": datetime.fromtimestamp(
            time.time() + int(expires_in), tz=timezone.utc
        ).isoformat(),
        "token_type": token_data.get("token_type", "Bearer"),
    }


# ---------------------------------------------------------------------------
# OBO (On-Behalf-Of) token exchange — Phase 2
# ---------------------------------------------------------------------------

# Connection types that support OBO auto-provisioning from Entra ID login
ENTRA_OBO_CONNECTION_TYPES = {"powerbi", "ms_fabric", "sharepoint", "sharepoint_lists", "onedrive", "outlook_mail", "onenote", "teams_messages"}

# Resource scopes used when requesting OBO tokens per connection type.
# These must match the API permissions granted to the Entra app registration.
# `offline_access` requests a refresh_token so the token can be renewed without
# requiring the user to re-authenticate when the short-lived access token expires.
_OBO_SCOPES = {
    "powerbi": "https://analysis.windows.net/powerbi/api/.default offline_access",
    # Fabric Warehouse SQL endpoint authenticates with Azure SQL tokens, not Fabric API tokens.
    # Requires the app registration to have "Azure SQL Database / user_impersonation" delegated
    # permission with admin consent — the Fabric API scope returns tokens the SQL endpoint rejects.
    "ms_fabric": "https://database.windows.net/user_impersonation offline_access",
    # Microsoft Graph delegated scopes for file access.
    "sharepoint": "https://graph.microsoft.com/.default offline_access",
    "sharepoint_lists": "https://graph.microsoft.com/.default offline_access",
    "onedrive": "https://graph.microsoft.com/.default offline_access",
    # Outlook mail reads over Graph use the same Graph resource; `.default`
    # yields whatever Graph delegated permissions (e.g. Mail.Read) the app
    # registration was granted.
    "outlook_mail": "https://graph.microsoft.com/.default offline_access",
    # OneNote reads go through the same Graph resource; `.default` yields the
    # Notes.Read / Notes.Read.All delegated permissions the app was granted.
    "onenote": "https://graph.microsoft.com/.default offline_access",
    # Teams reads use the same Graph resource; `.default` yields the Chat.Read /
    # ChannelMessage.Read.All delegated permissions the app was granted.
    "teams_messages": "https://graph.microsoft.com/.default offline_access",
}


async def exchange_obo_token(
    login_access_token: str,
    connection: Connection,
) -> dict:
    """Exchange a user's Entra ID login token for a connection-scoped token via OBO flow.

    Uses the `urn:ietf:params:oauth:grant-type:jwt-bearer` grant type with
    `requested_token_use=on_behalf_of` as per the Microsoft identity platform.

    The connection's own OAuth client credentials (client_id / client_secret)
    are used for authentication, and the login token is the assertion.
    """
    conn_type = connection.type
    if conn_type not in ENTRA_OBO_CONNECTION_TYPES:
        raise ValueError(f"OBO not supported for connection type: {conn_type}")

    creds = connection.decrypt_credentials() or {}
    tenant_id = creds.get("tenant_id")
    if not tenant_id:
        raise ValueError(f"Connection {connection.id} missing tenant_id for OBO")

    client_id = creds.get("oauth_client_id") or creds.get("client_id")
    client_secret = creds.get("oauth_client_secret") or creds.get("client_secret")
    if not client_id or not client_secret:
        raise ValueError(f"Connection {connection.id} missing client credentials for OBO")

    scope = _OBO_SCOPES[conn_type]
    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"

    data = {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "client_id": client_id,
        "client_secret": client_secret,
        "assertion": login_access_token,
        "scope": scope,
        "requested_token_use": "on_behalf_of",
    }

    async with pinned_async_client(Policy.ADMIN) as client:
        resp = await client.post(
            token_url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=30,
        )

    if resp.status_code >= 400:
        # Provider descriptions can echo assertions. Keep useful numeric Entra
        # codes, but never log raw response bodies during automatic recovery.
        try:
            codes = [c for c in resp.json().get("error_codes", []) if isinstance(c, int)]
        except (ValueError, TypeError, AttributeError):
            codes = []
        error = f"OBO token exchange failed: HTTP {resp.status_code}, AADSTS codes {codes}"
        logger.warning("%s for connection %s", error, connection.id)
        raise ValueError(error)

    token_data = resp.json()
    expires_in = token_data.get("expires_in", 3600)
    if not isinstance(token_data.get("access_token"), str) or not token_data["access_token"]:
        raise ValueError("OBO response missing access token")
    return {
        "access_token": token_data["access_token"],
        "refresh_token": token_data.get("refresh_token"),
        "expires_at": datetime.fromtimestamp(
            time.time() + int(expires_in), tz=timezone.utc
        ).isoformat(),
        "token_type": token_data.get("token_type", "Bearer"),
    }


# ---------------------------------------------------------------------------
# Auto-provision connection credentials after Entra ID login
# ---------------------------------------------------------------------------

def _obo_identity_key(connection) -> Optional[tuple]:
    """The identity of the OBO exchange a connection needs, or None if it can't
    be determined.

    Two connections pointing at the same Entra app and asking for the same scope
    receive byte-identical tokens, so the exchange only has to happen once. An
    org that registers a hundred SharePoint sites against one app registration
    needs one round trip, not a hundred — which is the difference between a
    login that returns promptly and one that hangs for well over a minute.

    The secret is fingerprinted rather than used directly: cache keys surface in
    tracebacks and repr output.
    """
    try:
        creds = connection.decrypt_credentials() or {}
    except Exception:
        return None
    tenant_id = creds.get("tenant_id")
    client_id = creds.get("oauth_client_id") or creds.get("client_id")
    client_secret = creds.get("oauth_client_secret") or creds.get("client_secret")
    scope = _OBO_SCOPES.get(connection.type)
    if not (tenant_id and client_id and client_secret and scope):
        return None
    secret_fp = hashlib.sha256(client_secret.encode()).hexdigest()[:16]
    return (tenant_id, client_id, secret_fp, scope)


async def _auto_provision_in_background(user_id: str, login_access_token: str) -> None:
    """Provision on the worker loop without borrowing request-loop connections."""
    from app.settings.database import create_async_database_engine_for_indexing
    from app.models.user import User

    # A new session on the main engine still borrows its loop-bound asyncpg
    # connections. Use the same isolated engine as the indexing worker.
    engine = create_async_database_engine_for_indexing()
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as db:
            user = await db.get(User, str(user_id))
            if user is None:
                logger.warning(f"OBO auto-provision: user {user_id} not found")
                return
            await auto_provision_connection_credentials(db, user, login_access_token)
    except Exception as e:
        logger.warning(f"OBO auto-provision (background) failed for user {user_id}: {e}")
    finally:
        await engine.dispose()


def schedule_auto_provision(user_id: str, login_access_token: str) -> None:
    """Kick auto-provisioning off the login request path.

    Provisioning walks every Entra connection in the org, so its cost scales
    with connection count while the user waits on the OIDC callback. Nothing in
    the login response depends on the result — the agent pages poll connection
    status — so it runs on the shared background loop instead.
    """
    from app.services.connection_indexing_service import _get_background_loop

    loop = _get_background_loop()
    asyncio.run_coroutine_threadsafe(
        _auto_provision_in_background(str(user_id), login_access_token), loop
    )


async def auto_provision_connection_credentials(
    db: AsyncSession, user, login_access_token: str, *,
    missing_only: bool = False, client_id: Optional[str] = None,
    catalog_targets: Optional[list] = None,
    organization_id: Optional[str] = None, tenant_id: Optional[str] = None,
) -> dict:
    from app.services.credential_coordination import provisioning_lock

    async with provisioning_lock(db, str(user.id)) as acquired:
        if not acquired:
            return {"provisioned": [], "skipped": [{"reason": "provisioning_in_progress"}], "failed": []}
        summary, pending = await _provision_connection_credentials(
            db, user, login_access_token, missing_only=missing_only, client_id=client_id,
            organization_id=organization_id, tenant_id=tenant_id,
        )
    # Recovery holds the outer lock before refreshing the assertion. Let it
    # defer all catalog IO until that outer lock has also been released.
    if catalog_targets is not None:
        catalog_targets.extend(pending)
    else:
        await sync_obo_catalogs(db, user, pending)
    return summary


async def _provision_connection_credentials(
    db: AsyncSession,
    user,
    login_access_token: str,
    *,
    missing_only: bool = False,
    client_id: Optional[str] = None,
    organization_id: Optional[str] = None, tenant_id: Optional[str] = None,
) -> dict:
    """Auto-provision OAuth credentials for Entra-based connections after OIDC login.

    Queries all connections where:
      - auth_policy = "user_required"
      - "oauth" in allowed_user_auth_modes
      - type in ENTRA_OBO_CONNECTION_TYPES (powerbi, ms_fabric, sharepoint, onedrive)

    For each, if the user doesn't already have valid credentials, performs
    an OBO token exchange and stores the result.

    A Disconnect leaves an inactive row flagged ``auto_recovery_disabled``;
    stored-login recovery respects it, but a fresh OIDC login may reconnect
    after a successful exchange. Concurrent manual changes still take priority.

    ``missing_only`` (stored-login recovery): only connections in the user's
    current organizations with no credential row at all, optionally limited to
    connections registered on ``client_id``.

    Returns a summary dict: {provisioned: [...], skipped: [...], failed: [...]}.
    """
    from sqlalchemy.orm import selectinload
    from app.models.membership import Membership

    # Find eligible connections
    stmt = (
        select(Connection)
        .options(
            selectinload(Connection.organization),
            # The overlay sync below walks data_source.connections; without this
            # nested load it lazy-loads inside the async session and raises
            # MissingGreenlet, poisoning the transaction.
            selectinload(Connection.data_sources).selectinload(DataSource.connections),
        )
        .where(
            Connection.auth_policy == "user_required",
            Connection.type.in_(list(ENTRA_OBO_CONNECTION_TYPES)),
        )
    )
    # Fresh login and recovery must both be scoped before any token leaves BOW.
    stmt = stmt.where(
        Connection.is_active.is_(True),
        Connection.deleted_at.is_(None),
        Connection.organization_id.in_(
            select(Membership.organization_id).where(
                Membership.user_id == str(user.id),
                Membership.deleted_at.is_(None),
            )
        ),
    )
    if organization_id:
        stmt = stmt.where(Connection.organization_id == organization_id)
    result = await db.execute(stmt)
    connections = result.scalars().all()

    # All of the user's rows for these connections, active or not, in one query.
    rows_by_conn: dict = {}
    if connections:
        all_rows = (await db.execute(
            select(UserConnectionCredentials).where(
                UserConnectionCredentials.user_id == str(user.id),
                UserConnectionCredentials.connection_id.in_([c.id for c in connections]),
            )
        )).scalars().all()
        for r in all_rows:
            rows_by_conn.setdefault(str(r.connection_id), []).append(r)

    original_rows = {
        key: [(str(r.id), r.encrypted_credentials, r.auth_mode, r.is_active, r.metadata_json) for r in rows]
        for key, rows in rows_by_conn.items()
    }
    summary = {"provisioned": [], "skipped": [], "failed": []}
    pending_overlay: list = []
    # One exchange per distinct (tenant, app, scope) — see _obo_identity_key.
    obo_cache: dict = {}
    failed_exchanges: dict = {}
    exchanged: list = []

    for connection in connections:
        # Check allowed_user_auth_modes includes oauth
        allowed_modes = connection.allowed_user_auth_modes or []
        if "oauth" not in allowed_modes:
            continue

        conn_rows = rows_by_conn.get(str(connection.id), [])
        if missing_only and any(not r.is_active and (r.metadata_json or {}).get("auto_recovery_disabled") for r in conn_rows):
            summary["skipped"].append({"connection_id": connection.id, "reason": "disconnected"})
            continue
        if missing_only:
            if conn_rows:
                continue
            creds = connection.decrypt_credentials() or {}
            if tenant_id and creds.get("tenant_id") != tenant_id:
                continue
            if client_id and (creds.get("oauth_client_id") or creds.get("client_id")) != client_id:
                continue

        # Check if user already has a credential/preference row (any auth_mode, so a
        # service-account marker row gets promoted rather than duplicated).
        existing_stmt = select(UserConnectionCredentials).where(
            UserConnectionCredentials.connection_id == connection.id,
            UserConnectionCredentials.user_id == str(user.id),
            UserConnectionCredentials.is_active == True,
        ).order_by(
            UserConnectionCredentials.is_primary.desc(),
            UserConnectionCredentials.updated_at.desc(),
        )
        existing = (await db.execute(existing_stmt)).scalars().first()
        if existing and existing.auth_mode == "oauth" and existing.expires_at:
            exp = existing.expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp > datetime.now(timezone.utc):
                summary["skipped"].append({"connection_id": connection.id, "reason": "valid_credentials_exist"})
                continue

        # Perform OBO exchange (reusing the token when another connection on
        # this same app registration and scope already exchanged one).
        cache_key = _obo_identity_key(connection)
        if cache_key is not None and cache_key in failed_exchanges:
            summary["failed"].append({"connection_id": connection.id, "error": failed_exchanges[cache_key]})
            continue
        try:
            if cache_key is not None and cache_key in obo_cache:
                tokens = obo_cache[cache_key]
            else:
                tokens = await exchange_obo_token(login_access_token, connection)
                if cache_key is not None:
                    obo_cache[cache_key] = tokens
        except Exception as e:
            # exchange_obo_token raises ValueError with a redacted message;
            # anything else (transport errors) can echo request data, so only
            # its type is recorded.
            error = str(e) if isinstance(e, ValueError) else type(e).__name__
            logger.warning(f"OBO auto-provision failed for connection {connection.id}: {error}")
            summary["failed"].append({"connection_id": connection.id, "error": error})
            if cache_key is not None:
                failed_exchanges[cache_key] = error
            continue

        exchanged.append((connection, tokens, cache_key, connection.config))

    # Token IO is finished. Serialize only the short final read/write window
    # with manual Connect, Disconnect and query-identity changes.
    from app.services.credential_coordination import lock_credential_writes
    from app.models.user import User
    await lock_credential_writes(db, str(user.id))
    active_user = await db.scalar(select(User.id).where(
        User.id == str(user.id), User.is_active.is_(True),
    ).with_for_update(read=True))
    for connection, tokens, exchange_key, original_config in exchanged:
        await db.refresh(connection, attribute_names=[
            "is_active", "deleted_at", "auth_policy", "allowed_user_auth_modes",
            "type", "credentials", "config", "organization_id",
        ], with_for_update={"read": True})
        membership = await db.scalar(select(Membership.id).where(
            Membership.user_id == str(user.id),
            Membership.organization_id == connection.organization_id,
            Membership.deleted_at.is_(None),
        ).with_for_update(read=True))
        if (not active_user or not membership or not connection.is_active or connection.deleted_at
                or (organization_id and str(connection.organization_id) != str(organization_id))
                or connection.auth_policy != "user_required"
                or "oauth" not in (connection.allowed_user_auth_modes or [])
                or connection.type not in ENTRA_OBO_CONNECTION_TYPES
                or _obo_identity_key(connection) != exchange_key
                or connection.config != original_config):
            summary["skipped"].append({"connection_id": connection.id, "reason": "eligibility_changed"})
            continue
        fresh_rows = (await db.scalars(select(UserConnectionCredentials).where(
            UserConnectionCredentials.user_id == str(user.id),
            UserConnectionCredentials.connection_id == connection.id,
        ).execution_options(populate_existing=True))).all()
        # An explicit choice made during token IO always wins, for login too.
        if missing_only and any(not r.is_active and (r.metadata_json or {}).get("auto_recovery_disabled") for r in fresh_rows):
            continue
        if missing_only and fresh_rows:
            continue
        current_state = [(str(r.id), r.encrypted_credentials, r.auth_mode, r.is_active, r.metadata_json) for r in fresh_rows]
        if sorted(current_state) != sorted(original_rows.get(str(connection.id), [])):
            continue
        existing = next((r for r in fresh_rows if r.is_active), None)
        if existing and existing.auth_mode == "oauth" and existing.expires_at and existing.expires_at > datetime.utcnow():
            continue

        # Reuse the disconnected row only after successful login token exchange
        # and the concurrent-change checks above. Failed exchanges leave the
        # opt-out intact, so status polling cannot undo Disconnect.
        if existing is None and not missing_only:
            existing = next((r for r in fresh_rows
                             if (r.metadata_json or {}).get("auto_recovery_disabled")), None)

        # Upsert credentials
        if existing:
            existing.is_active = True
            existing.is_primary = True
            existing.metadata_json = {
                k: v for k, v in (existing.metadata_json or {}).items()
                if k != "auto_recovery_disabled"
            }
            # Promote a preference-only marker row (auth_mode="service_account") to a
            # real OAuth credential now that we have a delegated token.
            existing.auth_mode = "oauth"
            existing.encrypt_credentials(tokens)
            existing.expires_at = parse_expires_at(tokens.get("expires_at"))
            db.add(existing)
        else:
            row = UserConnectionCredentials(
                connection_id=connection.id,
                user_id=str(user.id),
                organization_id=str(connection.organization_id),
                auth_mode="oauth",
                is_active=True,
                is_primary=True,
                expires_at=parse_expires_at(tokens.get("expires_at")),
            )
            row.encrypt_credentials(tokens)
            db.add(row)

        summary["provisioned"].append({"connection_id": connection.id, "type": connection.type})
        pending_overlay.append(connection)

    # Persist the credentials BEFORE the best-effort overlay sync. The sync
    # touches many lazy relationships; letting it run first means one failure
    # leaves the session in a rolled-back state and the (successful) OBO
    # credentials are lost with it — the user then silently has no access.
    await db.commit()
    if summary["provisioned"]:
        logger.info(
            f"OBO auto-provisioned {len(summary['provisioned'])} connection(s) for user {user.id} "
            f"using {len(obo_cache)} token exchange(s): "
            f"{[c['connection_id'] for c in summary['provisioned']]}"
        )

    return summary, pending_overlay


async def sync_obo_catalogs(db: AsyncSession, user, connections: list[Connection]) -> None:
    """Sync committed delegated credentials using sessions on the caller's engine."""
    # Trigger overlay sync (best-effort; never fails the provisioning above).
    #
    # Sync per DATA SOURCE, not per connection. `get_user_data_source_schema`
    # already fans out over every per-user connection on the data source, so
    # looping connections here made an agent with N connections cost N x N
    # crawls — 10,000 SharePoint round trips for a 100-connection agent.
    #
    # The list is materialised from `connections` BEFORE any sync runs,
    # while the objects are still live on `db`.
    ds_ids: list = []
    seen_ds: set = set()
    for connection in connections:
        for ds in (connection.data_sources or []):
            if str(ds.id) not in seen_ds:
                seen_ds.add(str(ds.id))
                ds_ids.append(str(ds.id))

    # Each sync gets its OWN session. A failure here is routine — a user who
    # genuinely cannot read one SharePoint site gets a 403 — but rolling back a
    # SHARED session expires its identity map, and the next iteration's
    # attribute access then needs IO that async SQLAlchemy cannot perform
    # implicitly, raising MissingGreenlet and aborting every remaining sync.
    # That turned one inaccessible source into an empty catalog for every other
    # agent the user had just been provisioned for.
    from app.models.user import User
    from sqlalchemy.orm import selectinload

    # Keep fresh sessions on the caller's engine: this also runs on the
    # dedicated OBO loop, where the request pool is unsafe.
    session_factory = async_sessionmaker(db.bind, expire_on_commit=False)
    synced = 0
    for ds_id in ds_ids:
        try:
            from app.services.data_source_service import DataSourceService
            async with session_factory() as sync_db:
                ds = (await sync_db.execute(
                    select(DataSource)
                    .options(selectinload(DataSource.connections))
                    .where(DataSource.id == ds_id)
                )).scalars().first()
                sync_user = await sync_db.get(User, str(user.id))
                if ds is None or sync_user is None:
                    continue
                await DataSourceService().get_user_data_source_schema(
                    db=sync_db, data_source=ds, user=sync_user
                )
                await sync_db.commit()
                synced += 1
        except Exception as e:
            logger.warning(
                f"Overlay sync after OBO provision failed for data source {ds_id}: {e}"
            )

    if ds_ids:
        logger.info(
            f"OBO overlay sync for user {user.id}: {synced}/{len(ds_ids)} data source(s) synced"
        )


async def maybe_refresh_oauth_credentials(
    db: AsyncSession,
    connection: Connection,
    cred_row: UserConnectionCredentials,
) -> dict:
    """Check if OAuth credentials need refresh and refresh if necessary.

    Returns the (possibly refreshed) decrypted credentials dict.
    """
    creds = cred_row.decrypt_credentials()

    if cred_row.auth_mode != "oauth":
        return creds
    if not _needs_refresh(creds):
        return creds

    refresh_token = creds.get("refresh_token")
    if not refresh_token:
        logger.warning(f"OAuth token expired for connection {connection.id} but no refresh_token available")
        return creds

    # Providers that rotate refresh tokens (GitLab, X, …) revoke the old one on
    # every refresh, so two refreshes of one sign-in must not race: the loser
    # would send a revoked token and leave the user signed out. One refresh
    # per sign-in at a time in this process; then look at the row again — a
    # refresh that just finished (here or in another worker) already holds
    # fresh tokens.
    async with _refresh_lock(str(cred_row.id)):
        try:
            await db.refresh(cred_row)
            creds = cred_row.decrypt_credentials()
        except Exception:
            pass
        if not _needs_refresh(creds):
            return creds
        refresh_token = creds.get("refresh_token") or refresh_token
        saving = False
        try:
            await warm_sap_business_one_oidc(connection)
            oauth_params = get_oauth_params(connection)
            new_tokens = await refresh_access_token(oauth_params, refresh_token)
            # Update stored credentials
            saving = True
            cred_row.encrypt_credentials(new_tokens)
            cred_row.expires_at = parse_expires_at(new_tokens.get("expires_at"))
            db.add(cred_row)
            await db.commit()
            await db.refresh(cred_row)
            logger.info(f"OAuth token refreshed for connection {connection.id}")
            return new_tokens
        except Exception as e:
            logger.error(f"Failed to refresh OAuth token for connection {connection.id}: {e}")
            if saving:
                # The provider answered but storing its tokens failed: the
                # session cannot go on without a rollback.
                with contextlib.suppress(Exception):
                    await db.rollback()
            # Another worker may have rotated the token meanwhile: its fresh
            # tokens are in the row now, and the one we sent was revoked. Read
            # the row in a session of our own: rolling back the caller's would
            # expire everything it has loaded (a publish, an agent run), and
            # its next attribute read would fail with MissingGreenlet.
            latest = await _stored_credentials(str(cred_row.id))
            if latest and latest.get("refresh_token") != refresh_token and not _needs_refresh(latest):
                return latest
            return creds


async def _stored_credentials(cred_row_id: str) -> dict | None:
    """The credentials as stored now, read in a session of its own (None
    when the row is gone or cannot be read)."""
    from app.dependencies import async_session_maker

    try:
        async with async_session_maker() as session:
            row = await session.get(UserConnectionCredentials, cred_row_id)
            return row.decrypt_credentials() if row is not None else None
    except Exception:
        logger.warning("Could not re-read OAuth credentials %s after a failed refresh", cred_row_id, exc_info=True)
        return None


_REFRESH_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


def _refresh_lock(key: str) -> "asyncio.Lock":
    lock = _REFRESH_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _REFRESH_LOCKS[key] = lock
    return lock


def _needs_refresh(creds: dict) -> bool:
    """True when the access token expires within five minutes (unknown expiry: no)."""
    expires_at_str = (creds or {}).get("expires_at")
    if not expires_at_str:
        return False
    try:
        expires_at = datetime.fromisoformat(expires_at_str)
    except (ValueError, TypeError):
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc) + timedelta(minutes=5)
