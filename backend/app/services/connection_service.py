"""
Connection Service - Handles connection-level operations.
Extracted from DataSourceService for the domain-connection architecture.
"""
from app.errors import AppError
import os
import asyncio
import itertools
import logging
import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload, lazyload
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException
from app.errors import ErrorCode

from app.data_sources.clients.progress import IndexingCancelled, unreadable_note
from app.models.connection import Connection, RUNTIME_CONFIG_KEYS
from app.models.connection_table import ConnectionTable, KIND_TABLE, KIND_BOW
from app.models.former_names import names_of
from app.utils.json_sanitize import sanitize_json_strings, sanitize_utf8
from app.models.connection_tool import ConnectionTool
from app.models.user_connection_tool import UserConnectionTool
from app.models.organization import Organization
from app.models.user import User
from app.models.user_connection_credentials import UserConnectionCredentials
from app.models.user_connection_overlay import UserConnectionTable
from app.models.domain_connection import domain_connection
from app.errors.redact import redact_error
from app.schemas.data_source_registry import (
    resolve_client_class,
    get_entry,
    catalog_nouns_for,
)
from app.ee.audit.service import audit_service
from app.services import private_content

logger = logging.getLogger(__name__)


def _user_auth_needs_enterprise(conn_type: str) -> bool:
    """Per-user auth (`user_required` / OAuth / OBO) is Enterprise-gated only for
    TABULAR / warehouse connections (per-user identity / OBO into a database).
    Integrations — tools / files / objects (MCP, OneDrive, GDrive, popular apps)
    — get per-user sign-in for free. Unknown types default to gated (safe)."""
    try:
        return get_entry(conn_type).data_shape == "tables"
    except Exception:
        return True


# `refresh_schema` yields to the event loop every this many tables while it
# normalizes and upserts the catalog, so a large save does not stall the
# indexing heartbeat.
_SAVE_YIELD_EVERY = 500


def _table_columns(table) -> list:
    """Columns of a fetched table, whether a dict or a `Table` object."""
    if isinstance(table, dict):
        return table.get("columns") or []
    return getattr(table, "columns", None) or []


# Config keys that name the host a tool-provider connection talks to.
_TOOL_PROVIDER_URL_KEYS = {"mcp": ("server_url",), "custom_api": ("base_url",), "gitlab": ("instance_url",)}


def _check_tool_provider_url(conn_type: str, config) -> None:
    """Save/test-time SSRF guard for MCP / custom API URLs (admin tier:
    metadata + link-local always refused, private only with
    ``block_private_outbound``). Connect time is guarded again by the pinned
    transport in the clients, which also closes DNS rebinding."""
    from app.core.egress import Policy, check_url
    from app.core.url_safety import UnsafeURLError

    cfg = json.loads(config) if isinstance(config, str) else (config or {})
    for key in _TOOL_PROVIDER_URL_KEYS.get(conn_type, ()):
        url = cfg.get(key)
        if not url:
            continue
        try:
            check_url(str(url), Policy.ADMIN)
        except UnsafeURLError as e:
            raise HTTPException(status_code=400, detail=f"{key}: {e}")


def _check_network_dir_root(conn_type: str, config) -> None:
    """Save/test-time guard: a network_dir root must pass the root policy
    (``security.network_dir_allowed_roots``). Enforced again in the client.
    File-based connectors (duckdb, csv, qvd, pbix, sqlite) get their own
    local-path policy here too."""
    cfg = json.loads(config) if isinstance(config, str) else (config or {})
    if conn_type != "network_dir":
        from app.data_sources.clients._duckdb_lockdown import check_connection_config

        try:
            check_connection_config(conn_type, cfg)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return
    from app.data_sources.clients.network_dir_client import check_network_dir_root

    root = (cfg.get("root_path") or "").strip() if isinstance(cfg.get("root_path"), str) else ""
    if not root:
        return
    try:
        check_network_dir_root(root)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"root_path: {e}")


def _check_query_tag_label(config) -> None:
    """Save/test-time guard: a warehouse query tag label must fit in a tag
    (app/data_sources/query_tag.py). The client drops an unfit one silently,
    so say so here instead."""
    from app.data_sources.query_tag import label_error
    from app.errors import ErrorCode

    cfg = json.loads(config) if isinstance(config, str) else (config or {})
    if not isinstance(cfg, dict):
        return
    problem = label_error(cfg.get("query_tag_label"))
    if problem:
        raise AppError.bad_request(ErrorCode.VALIDATION, f"Query tag label {problem}.")


_GOOGLE_SA_KEYS = ("credentials_json", "service_account_json")


def _reject_unsafe_google_keys(credentials) -> None:
    """A pasted service-account key's ``token_uri`` is where google-auth
    POSTs a signed assertion; refuse anything but Google's endpoint at save
    time (same check as Google Chat). Enforced again in the clients."""
    from app.core.egress import check_google_token_uri
    from app.core.url_safety import UnsafeURLError

    if not isinstance(credentials, dict):
        return
    for key in _GOOGLE_SA_KEYS:
        raw = credentials.get(key)
        info = raw
        if isinstance(raw, str):
            try:
                info = json.loads(raw)
            except ValueError:
                continue  # not JSON (e.g. a server file path) — checked at use
        if isinstance(info, dict) and info.get("type") == "service_account":
            try:
                check_google_token_uri(info)
            except UnsafeURLError as e:
                raise HTTPException(status_code=400, detail=f"{key}: {e}")


def _config_auth_type(config) -> Optional[str]:
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            return None
    return (config or {}).get("auth_type") if isinstance(config, dict) else None


def _auth_methods_exclusive(conn_type: str) -> bool:
    from app.schemas.data_source_registry import get_entry

    try:
        return bool(get_entry(conn_type).credentials_auth.exclusive_methods)
    except ValueError:
        return False


def _merge_credential_changes(conn_type: str, existing: Optional[dict], incoming: Optional[dict]) -> dict:
    """Saved credentials with an edit applied.

    Edits are partial: an omitted or blank value keeps what is saved, so one
    secret can be rotated without resending the rest (a blank secret box means
    "unchanged"). Where a connector declares its auth methods exclusive, an
    explicit ``null`` additionally clears the field — its optional, non-secret
    fields (a service account to impersonate) must be removable, and the form
    sends null only for a field the admin emptied.
    """
    merged = dict(existing or {})
    incoming = incoming or {}
    merged.update({k: v for k, v in incoming.items() if v is not None and v != ""})
    if _auth_methods_exclusive(conn_type):
        for key, value in incoming.items():
            if value is None:
                merged.pop(key, None)
    return merged


def _prepare_auth_credentials(conn_type: str, config, credentials):
    """System credentials as they should be stored for the connection's auth
    method (`config.auth_type`).

    * A method the deployment has not enabled (one that borrows the server's
      own identity) is refused.
    * Fields that belong to another method are dropped where the connector
      declares its methods exclusive, so the saved blob never says two things.
    * A deployment-identity method has no secret to check by connecting, so
      its fields are validated against the schema here and its defaults filled
      in — the client can then rely on what is stored.
    """
    from app.schemas.data_source_registry import (
        auth_variant_enabled, credentials_for_auth_method, get_entry,
    )

    if not isinstance(credentials, dict) and credentials is not None:
        return credentials
    auth_type = _config_auth_type(config)
    try:
        options = get_entry(conn_type).credentials_auth
    except ValueError:
        return credentials
    variant = options.by_auth.get(auth_type or options.default)
    if variant is None or not variant.requires_security_flag:
        if credentials is None:
            return None
        return credentials_for_auth_method(conn_type, auth_type, credentials)

    if not auth_variant_enabled(variant):
        raise HTTPException(
            status_code=400,
            detail=f"{variant.title} is turned off on this deployment. Ask the operator to enable it before using this authentication method.",
        )
    from pydantic import ValidationError
    cleaned = credentials_for_auth_method(conn_type, auth_type, credentials or {})
    try:
        validated = variant.schema(**{k: v for k, v in cleaned.items() if v is not None and v != ""})
    except ValidationError as e:
        first = e.errors()[0]
        reason = str(first["msg"]).removeprefix("Value error, ")
        raise HTTPException(status_code=400, detail=reason)
    return {**cleaned, **validated.model_dump(exclude_none=True)}


def _overrides_change_settings(connection, config_overrides: Optional[dict], credential_overrides: Optional[dict]) -> bool:
    """True when a test's overrides differ from what is saved on the
    connection. Blank values mean "keep the saved one", as in construct_client."""
    if config_overrides:
        saved = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
        saved = saved if isinstance(saved, dict) else {}
        incoming = _gateway_headers_config(connection.type, config_overrides, saved, seal=False)
        for key, value in incoming.items():
            if value is None or value == "" or saved.get(key) == value:
                continue
            if key not in saved and value in ([], {}):
                continue  # an empty list the saved row predates is not an edit
            return True
    if credential_overrides:
        try:
            saved_creds = connection.decrypt_credentials() or {}
        except Exception:
            return True
        return _merge_credential_changes(connection.type, saved_creds, credential_overrides) != saved_creds
    return False


# The Ask/Allow a custom API endpoint carried when it last set its tool's policy,
# kept in the tool's metadata. Two places write that policy: the endpoint and the
# connection's Tools tab. The endpoint's value is applied again only when it
# changed, so the latest choice stands whichever place it was made in.
_AUTHORED_POLICY = "authored_policy"


def _authored_policies(config) -> Dict[str, Optional[str]]:
    """``{endpoint name: its explicit policy, or None when left on Auto}``."""
    from app.data_sources.clients.custom_api_client import authored_policy

    config = json.loads(config) if isinstance(config, str) else config
    endpoints = config.get("endpoints") if isinstance(config, dict) else None
    return {ep["name"]: authored_policy(ep) for ep in endpoints or [] if isinstance(ep, dict) and ep.get("name")}


async def _note_authored_policies(db: AsyncSession, connection) -> None:
    """Call before a custom API's config is replaced: tools saved before the
    authored policy was recorded get the one of the config they came from, so
    the refresh that follows can tell an edit from a value that was there."""
    authored = _authored_policies(connection.config)
    rows = await db.execute(select(ConnectionTool).where(ConnectionTool.connection_id == str(connection.id)))
    for tool in rows.scalars().all():
        metadata = tool.metadata_json if isinstance(tool.metadata_json, dict) else {}
        if _AUTHORED_POLICY not in metadata and tool.name in authored:
            tool.metadata_json = {**metadata, _AUTHORED_POLICY: authored[tool.name]}


def _renamed_custom_api_tools(existing: dict, incoming: dict) -> Dict[str, str]:
    """``{old name: new name}`` for custom API tools whose endpoint was only
    renamed: the HTTP method and path of a tool that disappeared match exactly
    one that appeared. Ambiguous matches are left as a removal plus an
    addition, so a tool never inherits another endpoint's rules by accident."""
    def endpoint(metadata):
        metadata = metadata if isinstance(metadata, dict) else {}
        method, path = metadata.get("method"), metadata.get("path")
        return (str(method).upper(), str(path)) if method and path else None

    def by_endpoint(pairs):
        out: Dict[tuple, list] = {}
        for name, metadata in pairs:
            key = endpoint(metadata)
            if key:
                out.setdefault(key, []).append(name)
        return out

    gone = by_endpoint((n, t.metadata_json) for n, t in existing.items() if n not in incoming)
    added = by_endpoint((n, p.get("metadata")) for n, p in incoming.items() if n not in existing)
    return {
        names[0]: added[key][0] for key, names in gone.items()
        if len(names) == 1 and len(added.get(key, ())) == 1
    }


_NAME_TAKEN = "Another connection with this name already exists."


async def connectors_deleted_with(db: AsyncSession, connection) -> List[tuple]:
    """``[(id, name)]`` of the data sources that deleting ``connection``
    deletes: connectors (someone's own mailbox, an MCP preset; see
    app/services/data_source_kind.py) whose only connection it is. Every other
    linked data source is kept. The delete itself and the delete confirmation
    both use this, so what the warning names is what goes."""
    from app.models.domain_connection import domain_connection
    from app.services.data_source_kind import CONNECTOR, KINDS, connection_is_connector

    linked = list(connection.data_sources or [])
    if not linked:
        return []
    counts = dict((await db.execute(
        select(domain_connection.c.data_source_id, func.count())
        .where(domain_connection.c.data_source_id.in_([str(ds.id) for ds in linked]))
        .group_by(domain_connection.c.data_source_id)
    )).all())
    out = []
    for ds in linked:
        if counts.get(str(ds.id), 0) > 1:
            continue
        # With this as its only connection the derived kind is this
        # connection's; an explicit kind wins, as in data_source_kind().
        kind = ds.kind if ds.kind in KINDS else (CONNECTOR if connection_is_connector(connection) else None)
        if kind == CONNECTOR:
            out.append((str(ds.id), ds.name))
    return out


async def grant_connection_owner(
    db: AsyncSession, organization_id: str, connection_id: str, user_id: str,
) -> None:
    """Give a user full per-connection control (manage config + manage all
    agents on it). Idempotent — skips if a grant already exists. Used when a
    user creates a connection so non-admins can manage and build on it."""
    from app.models.resource_grant import ResourceGrant

    existing = await db.execute(
        select(ResourceGrant).where(
            ResourceGrant.resource_type == "connection",
            ResourceGrant.resource_id == str(connection_id),
            ResourceGrant.principal_type == "user",
            ResourceGrant.principal_id == str(user_id),
            ResourceGrant.deleted_at.is_(None),
        )
    )
    if existing.scalar_one_or_none():
        return
    db.add(ResourceGrant(
        organization_id=str(organization_id),
        resource_type="connection",
        resource_id=str(connection_id),
        principal_type="user",
        principal_id=str(user_id),
        permissions=["manage_connection", "manage_data_sources"],
    ))
    await db.commit()


async def add_auto_named_connection(db: AsyncSession, connection: Connection) -> None:
    """Insert ``connection`` (not yet in the session) as ``<type>-<n>``, with
    the lowest n no connection of the organization has or used to have: saved
    code still reaches a renamed connection by its old name.

    Two creates at once can pick the same name. The insert runs in a savepoint,
    so the one that loses takes the next free name instead of failing."""
    organization_id, conn_type = str(connection.organization_id), connection.type
    for _ in range(20):
        rows = (await db.execute(
            select(Connection.name, Connection.previous_names)
            .where(Connection.organization_id == organization_id)
        )).all()
        taken = {name for name, _previous in rows}
        for _name, previous in rows:
            taken.update(names_of(previous))
        name = next(c for c in (f"{conn_type}-{n}" for n in itertools.count(1)) if c not in taken)
        connection.name = name
        try:
            async with db.begin_nested():
                db.add(connection)
            return
        except IntegrityError:
            clash = await db.execute(select(Connection.id).where(
                Connection.organization_id == organization_id, Connection.name == name))
            if clash.first() is None:
                raise  # not the name: retrying would not help
    raise HTTPException(status_code=409, detail="Could not find a free name for this connection. Please name it yourself.")


# An MCP server answering an *unauthenticated* probe with one of these is
# advertising "I require auth" (RFC 9728 / standard OAuth). For a per-user OAuth
# connector (oauth_app / DCR) there is no token at admin-config time, so this is
# the expected, healthy response — not a failure.
_AUTH_CHALLENGE_MARKERS = (
    "401", "403", "unauthorized", "forbidden",
    "www-authenticate", "invalid_token", "invalid token",
)


def _looks_like_auth_challenge(message: str | None) -> bool:
    if not message:
        return False
    lowered = message.lower()
    return any(marker in lowered for marker in _AUTH_CHALLENGE_MARKERS)


# Ceiling on how many files a connection TEST will enumerate. A test only has
# to prove "we can read this source"; the exact inventory is the indexing job's
# job. Without a ceiling, testing a SharePoint library or a OneDrive walked one
# Graph round-trip per folder — minutes of waiting for a number the UI prints
# once and discards.
VALIDATION_FILE_CAP = 200


class _SessionKeepalive:
    """Keeps a Postgres session from being dropped as idle-in-transaction
    while its owner waits on something long that does not use the session.

    Runs `SELECT 1` on the session at an interval well under the server's
    limit. `stop()` lets a statement in flight finish instead of cancelling
    it — a cancelled statement would abort the very transaction this
    protects. The owner must not use the session between `start()` and the
    end of `stop()`. No-op on SQLite, which has no such limit.
    """

    INTERVAL_S = 20.0

    def __init__(self, db: AsyncSession):
        self._db = db
        self._stop = asyncio.Event()
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        try:
            if self._db.get_bind().dialect.name != "postgresql":
                return
        except Exception:
            return
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        from sqlalchemy import text
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.INTERVAL_S)
                return
            except asyncio.TimeoutError:
                pass
            try:
                await self._db.execute(text("SELECT 1"))
            except Exception:
                # The session is gone or busy; the owner will see the real
                # error on its next statement.
                return

    async def stop(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            try:
                await asyncio.shield(task)
            except Exception:
                pass


def status_notes(connection_status: Optional[dict]) -> str:
    """The client's informational `notes` (what a table count leaves out —
    QVD: the Qlik apps its paths also matched, read as files), as a suffix
    for the success message that replaces the client's own."""
    notes = [
        n.strip() for n in ((connection_status or {}).get("notes") or [])
        if isinstance(n, str) and n.strip()
    ]
    return (" " + " ".join(notes)) if notes else ""


async def _ahybrid_has_files(client) -> bool:
    """True when a client that queries tables also lists at least one file
    (the QVD connector's Qlik apps)."""
    import asyncio

    from app.data_sources.clients.base import Capability

    caps = getattr(client, "capabilities", None) or set()
    if Capability.LIST_FILES not in caps or not hasattr(client, "list_files"):
        return False
    try:
        files = await asyncio.to_thread(client.list_files)
    except Exception:
        return False
    return bool(files)


async def _acount_files_for_validation(client, limit: int | None = None) -> int | None:
    """Metadata-only inventory count for validating file or mail sources.

    File-source clients content-index inside get_schemas(): with the default
    'content' index mode every PDF/Office document in the source is parsed for
    keywords — minutes of sequential extraction on a directory full of PDFs —
    and the connection test only uses len() of the result (real indexing
    re-runs on save anyway). A plain listing proves connectivity and access
    just as well. Mail clients use the same normalized inventory payload and
    intentionally expose no schema, so LIST_EMAILS follows this path too, as
    does LIST_CHAT_MESSAGES (Teams). Gated on LIST_FILES/LIST_EMAILS/
    LIST_CHAT_MESSAGES-without-QUERY so a hybrid client that also
    exposes a tabular schema still gets full schema validation.

    `limit` bounds the listing for clients whose `list_files` accepts it (the
    Graph drives, where each folder is a network round-trip). A count that comes
    back equal to `limit` is a floor, not a total — callers surface it as "N+".
    """
    import asyncio

    from app.data_sources.clients.base import Capability, _accepts_kwarg

    caps = getattr(client, "capabilities", None) or set()
    has_inventory = bool(
        Capability.LIST_FILES in caps
        or Capability.LIST_EMAILS in caps
        or Capability.LIST_CHAT_MESSAGES in caps
    )
    if not has_inventory or (Capability.QUERY in caps and not getattr(client, "index_file_tables", False)):
        return None
    if limit is not None and _accepts_kwarg(client.list_files, "limit"):
        files = await asyncio.to_thread(client.list_files, limit=limit)
    else:
        files = await asyncio.to_thread(client.list_files)
    return sum(1 for f in files or [] if not f.get("is_folder"))


async def _acount_tables_for_validation(client) -> int | None:
    """Catalog-level table count for validating tabular sources, or None.

    The connection test only uses len(get_schemas()), but for some engines that
    call is the expensive part: Oracle reads every column of every table plus
    comments and foreign keys, which on a 10g warehouse with 4k tables runs
    for minutes while the HTTP request times out. A client that can count its
    tables from a one-row-per-object catalog view exposes `count_tables()`,
    and the test uses that instead; real indexing still runs get_schemas()
    on save. Clients without the method keep full schema validation.

    Best-effort: a count that fails (missing grant on the catalog view, an
    older dialect rejecting the statement) returns None so the caller falls
    back to full introspection, the same way get_tables() falls back from its
    detailed query to the basic one. A connection that validated before this
    shortcut existed must not start failing because the shortcut did.
    """
    import asyncio

    count_fn = getattr(client, "count_tables", None)
    if not callable(count_fn):
        return None
    try:
        return int(await asyncio.to_thread(count_fn))
    except Exception:
        logger.warning(
            "count_tables() failed for %s; falling back to full schema validation",
            type(client).__name__, exc_info=True,
        )
        return None


def _unread_prefixes(client) -> tuple[str, ...]:
    sep = getattr(client, "unindexed_table_prefix_separator", "/") or "/"
    try:
        return tuple(
            f"{str(p).rstrip(sep)}{sep}"
            for p in (client.unindexed_table_prefixes() or [])
            if p and str(p).strip(sep)
        )
    except Exception:
        return ()


def _athena_config_mode(config) -> tuple[bool, bool]:
    from app.schemas.data_sources.configs import athena_unify_tables_enabled, parse_athena_database_spec
    config = config or {}
    return (
        parse_athena_database_spec(config.get("database"))[2],
        athena_unify_tables_enabled(config.get("unify_tables")),
    )


def normalize_connection_config(connection_type: str, config):
    """The config as it should be stored, or a 400 when it cannot be.

    GitLab: the instance URL is stored in one form (scheme, no trailing slash,
    no /api/v4, relative URL root kept), which the OAuth endpoints, the API
    base and the egress check are all built from. A URL with credentials or a
    query string is refused rather than stored.
    """
    if connection_type != "gitlab" or not isinstance(config, (dict, str)):
        return config
    cfg = json.loads(config) if isinstance(config, str) else dict(config)
    if cfg.get("instance_url") is None:
        return config
    from app.data_sources.clients.gitlab_client import normalize_instance_url
    try:
        cfg["instance_url"] = normalize_instance_url(cfg["instance_url"])
    except ValueError as e:
        raise AppError.bad_request(
            ErrorCode.CONNECTION_CONFIG_INVALID, f"instance_url: {e}", detail=f"instance_url: {e}",
        )
    return json.dumps(cfg) if isinstance(config, str) else cfg


def _gateway_headers_config(connection_type: str, config, stored_config=None, *, seal: bool = True):
    """The config with its gateway headers ready to store (``seal``) or to
    test unsaved (not ``seal``); a blank value keeps the saved one. A 400
    naming the header when one cannot be used. Connectors without the field
    are untouched. See app/data_sources/gateway_headers.py."""
    from app.data_sources.gateway_headers import FIELD, GatewayHeaderError, overlay_config, seal_config

    try:
        return (seal_config if seal else overlay_config)(connection_type, config, stored_config)
    except GatewayHeaderError as refused:
        reason = str(refused)
    # Raised outside the except block: the cause chain is not part of the answer.
    raise AppError.bad_request(
        ErrorCode.CONNECTION_CONFIG_INVALID, f"{FIELD}: {reason}", detail=f"{FIELD}: {reason}",
    )


def _validate_connection_config(connection_type: str, config) -> None:
    if connection_type not in ("aws_athena", "postgresql_multi", "qvd", "gitlab", "appdynamics", "browser") or not isinstance(config, dict):
        return
    from pydantic import ValidationError
    from app.schemas.data_sources.configs import (
        AppDynamicsConfig, AWSAthenaConfig, BrowserConfig, GitLabConfig, PostgreSQLMultiConfig, QVDConfig,
    )
    config_class = {
        # The identity fields go straight to the browser (a user agent becomes
        # an HTTP header, a time zone a launch option): an unknown time zone
        # would make every browser session of the connection fail to open.
        "browser": BrowserConfig,
        # Analytics turned on without its address or account name: say which
        # field, before anything is tested or stored.
        "appdynamics": AppDynamicsConfig,
        "aws_athena": AWSAthenaConfig, "postgresql_multi": PostgreSQLMultiConfig,
        # A stored row cap of 0 or 1.5 makes the client refuse to construct:
        # every query, schema refresh and cache warmup of the connection fails.
        "qvd": QVDConfig,
        "gitlab": GitLabConfig,
    }[connection_type]
    try:
        config_class(**{k: v for k, v in config.items() if v is not None and v != ""})
    except ValidationError as e:
        first = e.errors()[0]
        field = ".".join(str(p) for p in first["loc"]) or "config"
        reason = str(first["msg"]).removeprefix("Value error, ")
        raise AppError.bad_request(
            ErrorCode.CONNECTION_CONFIG_INVALID, f"{field}: {reason}", detail=f"{field}: {reason}",
        )


# ── AppDynamics Analytics key ────────────────────────────────────────────────
#
# The Analytics API key is the one secret of this connector that goes to a
# second destination (the Events Service). Three rules keep it tied to the
# destination it was entered for:
#   * Analytics off → no key is kept, for the shared credentials or anyone's own.
#   * Events Service address changed → the saved keys are not carried over;
#     the shared one must be entered again in the same save.
#   * Shared (system) credentials on a connection that uses them for queries
#     must include a key while Analytics is on.

_APPD_ANALYTICS_KEY = "analytics_api_key"


def _appdynamics_analytics_target(config) -> Optional[str]:
    """The Events Service origin a key would be sent to, or None while
    Analytics is off (or its address unusable)."""
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            return None
    if not isinstance(config, dict) or not config.get("analytics_enabled"):
        return None
    from app.data_sources.clients.appdynamics_events import events_origin

    return events_origin(config.get("events_service_url"))


def _require_appdynamics_analytics(connection_type: str, status: dict, require_key: bool = True) -> dict:
    """Setup and edits are strict about Analytics: a passing AppDynamics test
    whose Analytics was asked for and does not work becomes the failure it is
    for someone about to save it. `connectivity` stays true — the Controller
    part did pass. Ongoing health checks of a saved connection do not come
    through here: there the Controller decides, and Analytics is a note.

    `require_key=False` is for credentials that may legitimately have no
    Analytics key (a member of a per-user connection, or the shared login of
    one): `no_key` then passes, any other Analytics failure still does not.
    """
    if connection_type != "appdynamics" or not isinstance(status, dict) or not status.get("success"):
        return status
    analytics = (status.get("capabilities") or {}).get("analytics") or {}
    state = analytics.get("status")
    if state in (None, "ok", "disabled") or (state == "no_key" and not require_key):
        return status
    if state == "no_key":
        message = (
            "Analytics API Key: required when Analytics (ADQL) is enabled. Enter the key, "
            "or turn Analytics off to save a Controller-only connection."
        )
    else:
        message = (
            f"The Controller connected, but the Analytics (ADQL) check failed: "
            f"{analytics.get('detail') or state} "
            "Fix the Analytics settings, or turn Analytics off to save a Controller-only connection."
        )
    return {**status, "success": False, "connectivity": True, "message": message}


async def _rebind_appdynamics_analytics_key(
    db: AsyncSession, connection, previous_config, current_config, incoming_credentials,
) -> bool:
    """Apply the rules above to an update. Returns whether the stored shared
    credentials changed. Raises when the address changed without a new key."""
    before = _appdynamics_analytics_target(previous_config)
    after = _appdynamics_analytics_target(current_config)
    supplied = bool((incoming_credentials or {}).get(_APPD_ANALYTICS_KEY))
    try:
        stored = connection.decrypt_credentials() or {}
    except Exception:
        stored = {}
    changed = False

    if after is None:
        if _APPD_ANALYTICS_KEY in stored:
            stored = {k: v for k, v in stored.items() if k != _APPD_ANALYTICS_KEY}
            connection.encrypt_credentials(stored)
            changed = True
    elif before is not None and before != after and stored.get(_APPD_ANALYTICS_KEY) and not supplied:
        raise AppError.bad_request(
            ErrorCode.CONNECTION_CONFIG_INVALID,
            "Analytics API Key: enter the key again — the Events Service URL changed, and a "
            "saved key is only ever sent to the address it was entered for.",
            detail="Analytics API Key: enter the key again — the Events Service URL changed, and a "
                   "saved key is only ever sent to the address it was entered for.",
        )

    if before != after:
        # Members' own keys were entered for the previous destination (or
        # for an Analytics that is now off): drop just that field, keep
        # their Controller login.
        from app.models.user_data_source_credentials import UserDataSourceCredentials
        rows = list((await db.execute(
            select(UserConnectionCredentials).where(
                UserConnectionCredentials.connection_id == str(connection.id),
            )
        )).scalars().all())
        rows += list((await db.execute(
            select(UserDataSourceCredentials).where(
                UserDataSourceCredentials.organization_id == str(connection.organization_id),
                UserDataSourceCredentials.data_source_id.in_(
                    select(domain_connection.c.data_source_id).where(
                        domain_connection.c.connection_id == str(connection.id)
                    )
                ),
            )
        )).scalars().all())
        for row in rows:
            try:
                own = row.decrypt_credentials() or {}
            except Exception:
                continue
            if _APPD_ANALYTICS_KEY in own:
                row.encrypt_credentials({k: v for k, v in own.items() if k != _APPD_ANALYTICS_KEY})
    return changed


def _reject_athena_mode_switch(connection, new_config) -> None:
    if connection.type != "aws_athena" or not isinstance(new_config, dict):
        return
    stored = connection.config
    if isinstance(stored, str):
        stored = json.loads(stored)
    if _athena_config_mode(stored) != _athena_config_mode(new_config):
        raise AppError.bad_request(
            ErrorCode.CONNECTION_ATHENA_MODE_SWITCH,
            "Cannot change an Athena connection between one database, several databases and unified tables. Create a new connection instead.",
        )


def _unreadable_after_count(client) -> list:
    try:
        return list((client.index_stats() or {}).get("unreadable_datasets") or [])
    except Exception:
        return []


def _connected_message(
    connection_type: str, table_count: int, approximate: bool = False,
    config: Optional[dict] = None,
) -> str:
    """Build the success message after a connection test.

    Branches on the registry's `catalog_ownership` + `data_shape`:
    - per_user → admin has no catalog to count; explain how it'll populate
    - shared + zero items → "No X visible yet" wording
    - shared + N items → "Found N X" using the right noun

    `approximate` marks a count that hit the test's enumeration cap: the source
    has at least that many items, so it reads "N+" and says the real catalog is
    built after save rather than implying the test counted everything.
    """
    try:
        entry = get_entry(connection_type)
    except ValueError:
        return f"Connected successfully. Found {table_count} tables."

    singular, plural = catalog_nouns_for(connection_type)
    from app.schemas.data_source_registry import catalog_ownership_for
    ownership = catalog_ownership_for(connection_type, config)

    if ownership == "per_user":
        from app.schemas.data_source_registry import member_identity_for
        if member_identity_for(connection_type, config) == "email":
            # Nobody signs in: each member is signed in by their own login email.
            return (
                f"Connected successfully as you. Each member is signed in with their own email "
                f"and sees their own {plural}."
            )
        return (
            f"Connected successfully. Each user sees their own {plural} after "
            "signing in — no admin-side catalog for this connector."
        )

    if ownership == "none":
        return f"Connected successfully. Found {table_count} {plural if table_count != 1 else singular}."

    # shared
    if table_count == 0 and entry.data_shape == "files":
        return (
            "Connected successfully. No files visible yet — files appear as "
            "users sign in, or once the configured folder has content."
        )
    noun = singular if table_count == 1 else plural
    if approximate:
        return (
            f"Connected successfully. Found {table_count}+ {plural} — the full "
            "catalog is indexed in the background after saving."
        )
    return f"Connected successfully. Found {table_count} {noun}."


def _invalidate_engine_pool(connection) -> None:
    """Drop pooled engines for a connection whose config/credentials changed.

    Engines are cached by URI (which embeds credentials), so a rotated password
    yields a new key on its own — but a host/port/database edit, or deleting the
    connection outright, would otherwise leave a live pool authenticated against
    the old target until it aged out.
    """
    try:
        from app.data_sources.engine_pool import dispose_for_uri
        from app.services.data_source_service import resolve_client_class
        cfg = connection.config
        if isinstance(cfg, str):
            import json as _json
            cfg = _json.loads(cfg)
        creds = {}
        try:
            creds = connection.decrypt_credentials() or {}
        except Exception:
            creds = {}
        ClientClass = resolve_client_class(connection.type)
        import inspect as _inspect
        sig = _inspect.signature(ClientClass.__init__)
        params = {**(cfg or {}), **creds}
        allowed = {k: v for k, v in params.items() if k in sig.parameters and k != "self"}
        from app.data_sources.clients._duckdb_lockdown import bind_organization
        client = bind_organization(ClientClass(**allowed), getattr(connection, "organization_id", None))
        for attr in ("pg_uri", "mysql_uri", "mariadb_uri", "sql_server_uri",
                     "oracle_uri", "trino_uri", "presto_uri", "teradata_uri", "db2_uri"):
            uri = getattr(client, attr, None)
            if uri:
                n = dispose_for_uri(uri)
                if n:
                    logger.info("engine_pool: disposed %d engine(s) for connection %s", n, connection.id)
                break
    except Exception as e:
        # Never fail an update/delete because a pool could not be dropped; the
        # engine ages out via pool_recycle / LRU eviction.
        logger.warning("engine_pool: could not invalidate for connection %s: %s",
                       getattr(connection, "id", "?"), e)


def default_user_auth_modes(conn_type: str, config: dict, credentials: dict) -> Optional[list]:
    """Default allowed_user_auth_modes for a user_required connection.

    The create/edit forms have no mode picker, so a null/[] value would
    silently disable both OBO auto-provision and the /oauth/authorize route.
    Returns None when no sensible default exists (e.g. userpass-only types,
    where users bring their own credentials).
    """
    from app.services.connection_oauth_service import ENTRA_OBO_CONNECTION_TYPES
    if conn_type in ENTRA_OBO_CONNECTION_TYPES:
        return ["oauth"]
    if conn_type in _SIGN_IN_ONLY_OAUTH_APP_TYPES:
        # An OAuth application means users sign in with it; an access token
        # under per-user auth means each user brings their own token.
        from app.schemas.data_source_registry import get_entry
        auth_type = (config or {}).get("auth_type") or get_entry(conn_type).credentials_auth.default
        return ["oauth"] if auth_type == "oauth_app" else None
    if conn_type == "sage_intacct" and ((credentials or {}).get("oauth_client_id") or (credentials or {}).get("client_id")):
        # The REST API client the connection uses also signs members in; an
        # XML sender-only connection has no OAuth client, so no default mode.
        return ["oauth"]
    if conn_type in ("servicenow", "snowflake", "bigquery", "monday", "workday") and (credentials or {}).get("oauth_client_id"):
        # Admin supplied an OAuth app/security integration → per-user auth
        # means OAuth sign-in (Fabric-style). Without one, modes stay unset so
        # users may still bring their own credentials (password, keypair, or
        # service-account JSON).
        return ["oauth"]
    if conn_type == "teamcenter":
        # Teamcenter signs members in through Teamcenter Security Services: a
        # Kerberos system identity means members go through the login service
        # as themselves (constrained delegation); a configured TcSS login URL
        # means the browser SSO sign-in. Otherwise members bring their own login.
        cfg = config or {}
        if cfg.get("auth_type") == "kerberos":
            return ["kerberos_delegated"]
        if cfg.get("sso_login_url") and cfg.get("sso_app_id"):
            return ["oauth"]
        return None
    if conn_type in ("MSSQL", "neo4j") and (config or {}).get("auth_type") == "kerberos":
        # System auth is Kerberos → per-user auth means Kerberos SSO via
        # constrained delegation (no per-user secret; UPN derived at query
        # time from the login identity).
        return ["kerberos_delegated"]
    if conn_type in ("trino", "starburst"):
        auth_type = (config or {}).get("auth_type")
        if auth_type == "kerberos":
            # System auth is the service keytab → members run as themselves
            # through delegation, as for SQL Server. A member delegation
            # cannot cover (no directory sign-in, an account that may not be
            # delegated) can save their own principal and password instead.
            return ["kerberos_delegated", "kerberos_password"]
        if auth_type == "kerberos_password":
            # A coordinator the admin reaches with a typed Kerberos login:
            # members type their own.
            return ["kerberos_password"]
    if conn_type == "documentum":
        # Per-user auth follows what the admin stored on the connection: an
        # OTDS OAuth client enables both impersonation (identity overlay, no
        # per-user secret) and OTDS sign-in; a plain repository user/password
        # leaves modes unset so members bring their own login.
        creds = credentials or {}
        if creds.get("otds_url") and creds.get("client_id") and creds.get("client_secret"):
            return ["otds_impersonation", "oauth"]
        return None
    from app.schemas.data_source_registry import member_bindable_fields
    if member_bindable_fields(conn_type, (config or {}).get("auth_type")):
        # One admin-equivalent secret that can act as any account (Qlik
        # certificate): per-user auth means each member acts as the account
        # an admin mapped to them — never one they name themselves.
        from app.services.member_identity import MEMBER_MAPPED_MODE
        return [MEMBER_MAPPED_MODE]
    return None


def check_member_bindings(conn_type, config, auth_policy, allowed_user_auth_modes, bindings) -> dict:
    """Validate a connection's member bindings against its resulting state.

    A member_mapped connection needs at least one binding — otherwise every
    member would act as the single saved identity, which per-user auth exists
    to prevent. Bindings are kept (inactive) while per-user auth is off, so
    turning it back on restores the admin's mapping.
    """
    from app.errors import AppError, ErrorCode
    from app.services.member_identity import MEMBER_MAPPED_MODE, validate_member_bindings

    normalized = validate_member_bindings(conn_type, (config or {}).get("auth_type"), bindings)
    mapped = auth_policy == "user_required" and MEMBER_MAPPED_MODE in (allowed_user_auth_modes or [])
    if mapped and not normalized:
        raise AppError.bad_request(
            ErrorCode.MEMBER_IDENTITY_INVALID,
            "Per-user authentication on this connection needs at least one field mapped "
            "to a member attribute.",
        )
    return normalized


def _dialect_insert(db: AsyncSession):
    """INSERT construct with ON CONFLICT support for the app database."""
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise ValueError(f"Unsupported application database: {dialect}")
    return insert



def _reject_unsafe_oauth_urls(config, credentials) -> None:
    """OAuth authorize endpoints become browser navigation targets; refuse
    anything but absolute http(s) at save time (pentest 829383570)."""
    from app.core.url_safety import is_safe_http_url
    for source, key in ((config, "authorization_url"), (credentials, "authorize_url")):
        value = source.get(key) if isinstance(source, dict) else None
        if isinstance(value, str) and value.strip() and not is_safe_http_url(value.strip()):
            raise HTTPException(status_code=400, detail=f"{key} must be an absolute http(s) URL")

def _require_datasphere_authorize_url(conn_type, config, allowed_user_auth_modes) -> None:
    """SAP Datasphere per-user sign-in needs the tenant's authorize endpoint;
    refuse enabling the `oauth` user mode without it at save time instead of
    failing the first user who clicks Sign in."""
    if conn_type != "sap_datasphere" or "oauth" not in (allowed_user_auth_modes or []):
        return
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except (TypeError, ValueError):
            config = {}
    value = (config or {}).get("authorization_url") if isinstance(config, dict) else None
    if not (isinstance(value, str) and value.strip()):
        raise HTTPException(
            status_code=400,
            detail="SAP Datasphere per-user sign-in requires authorization_url in the connection config.",
        )


# Connection types whose system "oauth_app" variant is only an OAuth client
# registered on the provider: it cannot authenticate a call itself, so the
# connection only works with each user signing in.
_SIGN_IN_ONLY_OAUTH_APP_TYPES = frozenset({"gitlab"})


def sign_in_only_auth(conn_type) -> frozenset:
    """Auth variants of ``conn_type`` that make a connection per-user."""
    from app.schemas.data_source_registry import member_identity_auth
    oauth_app = {"oauth_app"} if conn_type in _SIGN_IN_ONLY_OAUTH_APP_TYPES else set()
    return frozenset(oauth_app | set(member_identity_auth(conn_type)))


def _member_identity_policy(conn_type, config, auth_policy, allowed_user_auth_modes):
    """(config, auth_policy, modes) for a connection whose auth variant signs
    each member in by their own BOW identity (KMS Lighthouse secret key).

    Such a connection has no shared identity, so it is per-user whatever the
    form sent, and its only user mode is the one that needs nothing from the
    member. Leaving that variant drops the mode again, so a connection changed
    to a shared login does not keep answering "signed in by email".
    """
    from app.schemas.data_source_registry import member_identity_auth, get_entry
    from app.services.member_login_identity import MEMBER_EMAIL_MODE
    variants = member_identity_auth(conn_type)
    if not variants:
        return config, auth_policy, allowed_user_auth_modes
    cfg = json.loads(config) if isinstance(config, str) else dict(config or {})
    auth_type = cfg.get("auth_type") or get_entry(conn_type).credentials_auth.default
    if auth_type in variants:
        cfg["auth_type"] = auth_type
        return cfg, "user_required", [MEMBER_EMAIL_MODE]
    if MEMBER_EMAIL_MODE in (allowed_user_auth_modes or []):
        modes = [mode for mode in allowed_user_auth_modes if mode != MEMBER_EMAIL_MODE]
        return config, auth_policy, (modes or None)
    return config, auth_policy, allowed_user_auth_modes


def _sign_in_only_policy(conn_type, config, auth_policy, allowed_user_auth_modes):
    """(config, auth_policy, modes) for a connection configured with an OAuth
    application that only users can sign in through (GitLab).

    Such a connection is per-user by construction, whatever the form's "require
    user authentication" toggle (license-gated in the UI) said: saving it as
    shared would store an OAuth client nobody can call GitLab with. The auth
    method is written into the config so every path that asks "does this
    connection need a user?" (tool discovery, tests) sees it.
    """
    config, auth_policy, allowed_user_auth_modes = _member_identity_policy(
        conn_type, config, auth_policy, allowed_user_auth_modes)
    if conn_type not in _SIGN_IN_ONLY_OAUTH_APP_TYPES:
        return config, auth_policy, allowed_user_auth_modes
    cfg = json.loads(config) if isinstance(config, str) else dict(config or {})
    from app.schemas.data_source_registry import get_entry
    auth_type = cfg.get("auth_type") or get_entry(conn_type).credentials_auth.default
    if auth_type != "oauth_app":
        return config, auth_policy, allowed_user_auth_modes
    cfg["auth_type"] = "oauth_app"
    modes = list(allowed_user_auth_modes or [])
    if "oauth" not in modes:
        modes.append("oauth")
    return cfg, "user_required", modes


def _check_mcp_forwarding(conn_type: Optional[str], config: Any) -> None:
    """400 on a malformed forwarding block before saving: an MCP connection's
    dynamic params, a Custom API connection's user headers."""
    if not isinstance(config, dict):
        return
    from app.errors import AppError, ErrorCode
    if conn_type == "custom_api":
        from app.services.mcp_context_injection import validate_header_forwarding
        try:
            validate_header_forwarding(config)
        except ValueError as e:
            raise AppError.bad_request(ErrorCode.CONNECTION_USER_HEADERS_INVALID, str(e))
        return
    if conn_type != "mcp":
        return
    from app.services.mcp_context_injection import validate_dynamic_params
    try:
        validate_dynamic_params(config)
    except ValueError as e:
        raise AppError.bad_request(ErrorCode.MCP_DYNAMIC_PARAMS_INVALID, str(e))


class ConnectionService:
    """Service for managing database connections."""

    def __init__(self):
        pass

    async def create_connection(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        name: str,
        type: str,
        config: dict,
        credentials: dict = None,
        auth_policy: str = "system_only",
        allowed_user_auth_modes: list = None,
        member_bindings: Optional[dict] = None,
        monitoring_level: Optional[str] = None,
    ) -> Connection:
        """Create a new connection with validation."""
        # The license first: without it, no config would be accepted.
        from app.ee.license import is_datasource_allowed, is_enterprise_licensed
        if not is_datasource_allowed(type):
            raise HTTPException(
                status_code=402,
                detail=f"The {type} connector requires an enterprise license."
            )

        config = normalize_connection_config(type, config)
        config, auth_policy, allowed_user_auth_modes = _sign_in_only_policy(
            type, config, auth_policy, allowed_user_auth_modes
        )
        _reject_unsafe_oauth_urls(config, credentials)
        _require_datasphere_authorize_url(type, config, allowed_user_auth_modes)
        _reject_unsafe_google_keys(credentials)
        _check_network_dir_root(type, config)
        _validate_connection_config(type, config)
        config = _gateway_headers_config(type, config)
        _check_query_tag_label(config)
        credentials = _prepare_auth_credentials(type, config, credentials)

        # Per-user auth is free for integrations (tools/files/objects); Enterprise
        # only for tabular/warehouse OBO. See _user_auth_needs_enterprise.
        if auth_policy == "user_required" and _user_auth_needs_enterprise(type) and not is_enterprise_licensed():
            raise HTTPException(
                status_code=402,
                detail="Per-user authentication for this connector requires an enterprise license."
            )

        # Default allowed_user_auth_modes for user_required connections.
        # Frontend's "Require user auth" toggle doesn't currently let admins pick modes,
        # so null/[] would silently disable both auto-provision and the /authorize route.
        if auth_policy == "user_required" and not allowed_user_auth_modes:
            allowed_user_auth_modes = default_user_auth_modes(type, config, credentials)

        _check_tool_provider_url(type, config)

        _check_mcp_forwarding(type, config)
        member_bindings = check_member_bindings(
            type, config, auth_policy, allowed_user_auth_modes, member_bindings
        )

        # Validate connection before saving (for system_only auth)
        if auth_policy == "system_only":
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(source="connection_test", org_id=getattr(organization, "id", None),
                                    user_id=getattr(current_user, "id", None)):
                validation_result = await self.test_connection_params(
                    data_source_type=type,
                    config=config,
                    credentials=credentials,
                )
            # Hard-block only when the host is genuinely unreachable — the
            # root probe is a heuristic (APIs without a root route answer 404
            # at "/" while their endpoints work; see test_connection).
            if not validation_result.get("success") and not validation_result.get("reachable"):
                raise HTTPException(
                    status_code=400,
                    detail=validation_result.get("message", "Connection validation failed")
                )

        # Auto-generate connection name as type-NUMBER if not provided. A
        # user-chosen name is always respected — this used to also rewrite any
        # name starting with "my " (so "My Sales DB" silently became
        # "postgresql-2"), which discarded explicit user input.
        auto_named = not name or name.strip() == ""

        # What Monitoring shows other people about runs on this connection.
        # Unset: a personal connector (a mailbox, chat, drive or MCP preset each
        # person signs in to) starts at "metadata", everything else at "full".
        # Choosing anything else is a full admin's decision.
        default_level = private_content.default_monitoring_level(type, auth_policy)
        chosen_level = private_content.validate_level(monitoring_level) if monitoring_level else default_level
        if chosen_level != default_level:
            await private_content.require_level_change(db, organization, current_user, type, auth_policy, chosen_level)

        connection = Connection(
            name=name,
            type=type,
            config=json.dumps(config) if isinstance(config, dict) else config,
            auth_policy=auth_policy,
            allowed_user_auth_modes=allowed_user_auth_modes,
            member_bindings=member_bindings or None,
            monitoring_level=chosen_level,
            organization_id=organization.id,
            is_active=True,
        )

        if credentials:
            connection.encrypt_credentials(credentials)

        if auto_named:
            await add_auto_named_connection(db, connection)
        else:
            db.add(connection)

        try:
            await db.commit()
            await db.refresh(connection)
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"A connection named '{name}' already exists in this organization."
            )

        # Grant the creator full per-connection control (manage config + manage
        # all agents on it, which implies create) so a non-admin who creates a
        # connection can use and manage it — mirrors agent ownership.
        await grant_connection_owner(db, str(organization.id), str(connection.id), str(current_user.id))

        # Schema discovery is pushed to a background indexing job so POST
        # returns in ~ms even for slow sources (QVD/PBIRS/large warehouses).
        # Tool providers (MCP/custom_api) stay synchronous — they're fast.
        # For user_required, the saved admin creds still drive the initial
        # catalog; runtime queries flow through per-user OBO tokens separately.
        # Tools a connector defines in code exist from the start, so the agent has
        # them before anyone opens the Tools tab. No network, no-op otherwise.
        await self.sync_native_actions(db, connection)
        if type in self._TOOL_PROVIDER_TYPES:
            from app.data_sources.clients.connector_actions import NATIVE_TOOL_PROVIDER_TYPES
            if auth_policy == "system_only" or type in NATIVE_TOOL_PROVIDER_TYPES:
                await self.refresh_tools(db=db, connection=connection)
        elif not self._is_per_user_catalog(type, config):
            # Kick off background indexing for any shared-catalog source. Don't
            # gate on `credentials` truthiness — credential-less but indexable
            # sources (SQLite, DuckDB, …) pass `credentials={}` and must still
            # be indexed. Per-user catalogs (OneDrive, personal Drive) have no
            # admin-side catalog, so they're skipped here and fetched per user
            # after sign-in. refresh_schema applies its own guards (e.g.
            # user_required without available credentials no-ops cleanly).
            from app.services.connection_indexing_service import (
                ConnectionIndexingService,
            )
            await ConnectionIndexingService().start(
                db=db, connection=connection, trigger="created", triggered_by=getattr(current_user, "id", None),
            )

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="connection.created",
                user_id=str(current_user.id),
                resource_type="connection",
                resource_id=str(connection.id),
                details={"name": connection.name, "type": type, "auth_policy": auth_policy,
                         "monitoring_level": connection.monitoring_level},
            )
        except Exception:
            pass

        # Re-fetch with eager loading to avoid lazy load issues in async context
        return await self.get_connection(db, str(connection.id), organization)

    async def get_connection(
        self,
        db: AsyncSession,
        connection_id: str,
        organization: Organization,
        *,
        with_tables: bool = False,
    ) -> Connection:
        """Get a connection by ID.

        `connection_tables` is NOT loaded unless `with_tables=True`. That
        collection is the whole source catalog — on a 50k-table warehouse it is
        50k ORM objects, each carrying its columns/pks/fks JSON — and almost
        every caller wants nothing from it but a count. Eager-loading it made a
        1 KB detail response take >3s (measured: 3.2s median, 7s p95 at 50k
        tables). Use `count_catalog_rows` for counts; pass `with_tables=True`
        only when the rows themselves are actually iterated.
        """
        from app.models.data_source import DataSource
        options = [
            selectinload(Connection.connection_tools),
            selectinload(Connection.data_sources).selectinload(DataSource.connections),
        ]
        if with_tables:
            options.insert(0, selectinload(Connection.connection_tables))
        result = await db.execute(
            select(Connection)
            .options(*options)
            .filter(
                Connection.id == connection_id,
                Connection.organization_id == organization.id
            )
        )
        connection = result.scalar_one_or_none()

        if not connection:
            raise HTTPException(status_code=404, detail="Connection not found")

        return connection

    async def count_catalog_rows(
        self,
        db: AsyncSession,
        connection_id: str,
    ) -> tuple[int, int]:
        """Return (introspected table count, BOW custom-query count) for a
        connection in ONE grouped aggregate, instead of materializing the whole
        catalog to call len() on it. Soft-deleted rows are excluded from both:
        the relationship is unfiltered, so a deleted custom table would
        otherwise keep inflating the count after the admin removed it."""
        rows = (await db.execute(
            select(ConnectionTable.kind, func.count(ConnectionTable.id))
            .where(
                ConnectionTable.connection_id == str(connection_id),
                ConnectionTable.deleted_at.is_(None),
            )
            .group_by(ConnectionTable.kind)
        )).all()
        tables = sum(n for kind, n in rows if kind != KIND_BOW)
        custom_queries = sum(n for kind, n in rows if kind == KIND_BOW)
        return tables, custom_queries

    async def get_connections(
        self,
        db: AsyncSession,
        organization: Organization,
    ) -> List[Connection]:
        """Get all connections for an organization."""
        # The list route never reads connection_tables; it uses a COUNT(*) query
        # instead. Eager-loading the relationship hydrates every row (25K+ on
        # large connections) just to discard it.
        #
        # lazyload("*") suppresses DataSource's model-level lazy="selectin"
        # cascade (reports → widgets/queries/completions/…) that would
        # otherwise fire when Connection.data_sources is loaded — the route
        # only reads ds.id and ds.name for the access filter and agent_names.
        result = await db.execute(
            select(Connection)
            .filter(Connection.organization_id == organization.id)
            .options(
                lazyload("*"),
                selectinload(Connection.data_sources).options(lazyload("*")),
            )
            .order_by(Connection.name)
        )
        return result.scalars().all()

    async def update_connection(
        self,
        db: AsyncSession,
        connection_id: str,
        organization: Organization,
        current_user: User,
        **updates,
    ) -> Connection:
        """Update a connection."""
        _reject_unsafe_oauth_urls(updates.get("config"), updates.get("credentials"))
        _reject_unsafe_google_keys(updates.get("credentials"))
        connection = await self.get_connection(db, connection_id, organization)
        if updates.get("name") is not None and updates["name"] != connection.name:
            if not updates["name"].strip():
                raise HTTPException(status_code=400, detail="Connection name cannot be empty")
            clash = await db.execute(select(Connection.id).where(
                Connection.organization_id == str(organization.id),
                Connection.name == updates["name"],
                Connection.id != connection.id,
            ))
            if clash.first() is not None:
                raise HTTPException(status_code=409, detail=_NAME_TAKEN)
        previous_monitoring_level = connection.monitoring_level
        was_private = private_content.connection_level(
            connection, await private_content.connectors_enforced(db, organization.id),
        ) == private_content.MONITORING_METADATA
        if "monitoring_level" in updates:
            if updates["monitoring_level"] is None:
                updates.pop("monitoring_level")
            else:
                updates["monitoring_level"] = private_content.validate_level(updates["monitoring_level"])
                _to_policy = updates.get("auth_policy") or connection.auth_policy
                _to_type = updates.get("type", connection.type)
                # Not a choice: the level this update would give it anyway, by
                # making it a personal connector (see the default below).
                _the_default = (
                    updates["monitoring_level"] == private_content.MONITORING_METADATA
                    and private_content.is_personal_connector(_to_type, _to_policy)
                    and not private_content.is_personal_connector(connection.type, connection.auth_policy)
                )
                if updates["monitoring_level"] != connection.monitoring_level and not _the_default:
                    # Who reads these runs in Monitoring: a full admin's decision,
                    # not one that comes with managing the connection.
                    await private_content.require_level_change(
                        db, organization, current_user, updates.get("type", connection.type),
                        updates.get("auth_policy") or connection.auth_policy, updates["monitoring_level"])
        if connection.active_company_policy is not None and {"config", "auth_policy"}.intersection(updates):
            raise HTTPException(409, "The destination and authentication mode of a protected connection are fixed")
        from app.services.fabric_company_policy import POLICY_CONNECTORS
        if connection.type.lower() in POLICY_CONNECTORS and {"config", "auth_policy"}.intersection(updates):
            # Serialize destination changes against activation, including on SQLite.
            reserved = await db.execute(update(Connection).where(
                Connection.id == connection.id, Connection.updated_at == connection.updated_at,
            ).values(updated_at=datetime.utcnow()))
            if reserved.rowcount != 1:
                raise HTTPException(409, "Reload the connection before updating it")
        if updates.get("config") is not None:
            updates["config"] = normalize_connection_config(connection.type, updates["config"])
        _validate_connection_config(connection.type, updates.get("config"))
        _reject_athena_mode_switch(connection, updates.get("config"))

        from app.schemas.data_source_registry import member_identity_auth
        signs_members_in = bool(member_identity_auth(connection.type))
        if (connection.type in _SIGN_IN_ONLY_OAUTH_APP_TYPES or signs_members_in) and (
            "config" in updates or "auth_policy" in updates or "allowed_user_auth_modes" in updates
        ):
            current_cfg = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
            target_cfg = updates.get("config") if updates.get("config") is not None else current_cfg
            cfg, policy, modes = _sign_in_only_policy(
                connection.type, target_cfg,
                updates.get("auth_policy") or connection.auth_policy,
                updates.get("allowed_user_auth_modes") or connection.allowed_user_auth_modes,
            )
            if policy == "user_required":
                if "config" in updates:
                    updates["config"] = cfg
                updates["auth_policy"] = policy
                updates["allowed_user_auth_modes"] = modes
            elif signs_members_in and list(modes or []) != list(connection.allowed_user_auth_modes or []):
                # The connection left the sign-in-by-email variant for a shared
                # login: its per-user mode must not outlive it.
                updates["allowed_user_auth_modes"] = list(modes or [])

        if "config" in updates or "allowed_user_auth_modes" in updates:
            _require_datasphere_authorize_url(
                connection.type,
                updates.get("config") if "config" in updates else connection.config,
                updates.get("allowed_user_auth_modes") if "allowed_user_auth_modes" in updates
                else connection.allowed_user_auth_modes,
            )

        # Check enterprise license if switching to user_required auth policy
        new_auth_policy = updates.get("auth_policy")
        if new_auth_policy == "user_required" and connection.auth_policy != "user_required":
            from app.ee.license import is_enterprise_licensed
            if _user_auth_needs_enterprise(connection.type) and not is_enterprise_licensed():
                raise HTTPException(
                    status_code=402,
                    detail="Per-user authentication for this connector requires an enterprise license."
                )

        # Scheduled auto-reindex is an enterprise feature. Gate any attempt to
        # customize the cadence / toggle so community installs can't configure a
        # job the sweeper will never run for them (the sweeper itself also checks
        # the license — this just rejects the write with a clear 402).
        _REINDEX_FIELDS = (
            "auto_reindex_enabled",
            "reindex_interval_hours",
            "reindex_schedule_mode",
            "reindex_interval_minutes",
            "reindex_at_time",
        )
        if any(f in updates for f in _REINDEX_FIELDS):
            from app.ee.license import has_feature
            if not has_feature("scheduled_reindex"):
                raise HTTPException(
                    status_code=402,
                    detail="Scheduled schema reindexing requires an enterprise license.",
                )
            # Sanity-bound the legacy hours interval (1 hour .. 7 days).
            ivl = updates.get("reindex_interval_hours")
            if ivl is not None and (ivl < 1 or ivl > 24 * 7):
                raise HTTPException(
                    status_code=400,
                    detail="reindex_interval_hours must be between 1 and 168.",
                )
            # Interval minutes: 1 minute floor .. 7 days.
            mins = updates.get("reindex_interval_minutes")
            if mins is not None and (mins < 1 or mins > 24 * 7 * 60):
                raise HTTPException(
                    status_code=400,
                    detail="reindex_interval_minutes must be between 1 and 10080.",
                )
            mode = updates.get("reindex_schedule_mode")
            if mode is not None and mode not in ("interval", "time"):
                raise HTTPException(
                    status_code=400,
                    detail="reindex_schedule_mode must be 'interval' or 'time'.",
                )

        # Per-connection request rate limit is an enterprise feature. Gate any
        # attempt to toggle it or set a per-window cap. Handled explicitly (not
        # via the generic setattr loop below) so a value of 0 / None correctly
        # persists as "no limit" — the generic loop skips None.
        _RATE_LIMIT_FIELDS = (
            "rate_limit_enabled",
            "rate_limit_per_minute",
            "rate_limit_per_hour",
            "rate_limit_per_day",
        )
        if any(f in updates for f in _RATE_LIMIT_FIELDS):
            from app.ee.license import has_feature
            if not has_feature("connection_rate_limit"):
                raise HTTPException(
                    status_code=402,
                    detail="Per-connection rate limiting requires an enterprise license.",
                )
            _MAX_RATE_LIMIT = 10_000_000  # sanity ceiling; guards against absurd values
            for field in ("rate_limit_per_minute", "rate_limit_per_hour", "rate_limit_per_day"):
                if field in updates:
                    val = updates.pop(field)
                    if val is not None and (val < 0 or val > _MAX_RATE_LIMIT):
                        raise HTTPException(
                            status_code=400,
                            detail=f"{field} must be between 0 and {_MAX_RATE_LIMIT} (0 means no limit).",
                        )
                    # Persist explicitly so 0 / None (unlimited) is honored.
                    setattr(connection, field, val)
            if "rate_limit_enabled" in updates:
                setattr(connection, "rate_limit_enabled", bool(updates.pop("rate_limit_enabled")))

        # Default allowed_user_auth_modes when switching to user_required (see create_connection)
        if new_auth_policy == "user_required" and not updates.get("allowed_user_auth_modes") \
                and not (connection.allowed_user_auth_modes or []):
            target_type = updates.get("type", connection.type)
            creds = updates.get("credentials")
            if not creds:
                try:
                    creds = connection.decrypt_credentials() or {}
                except Exception:
                    creds = {}
            cfg = updates.get("config")
            if cfg is None:
                cfg = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
            defaulted = default_user_auth_modes(target_type, cfg, creds)
            if defaulted:
                updates["allowed_user_auth_modes"] = defaulted

        # Member bindings: validated against the resulting state whenever the
        # update touches them or the policy/modes they depend on.
        if any(k in updates for k in ("member_bindings", "auth_policy", "allowed_user_auth_modes", "config")):
            cfg = updates.get("config")
            if cfg is None:
                cfg = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
            bindings = updates.pop("member_bindings", None) if "member_bindings" in updates else connection.member_bindings
            connection.member_bindings = check_member_bindings(
                updates.get("type", connection.type),
                cfg,
                updates.get("auth_policy") or connection.auth_policy,
                updates.get("allowed_user_auth_modes") or connection.allowed_user_auth_modes,
                bindings,
            ) or None

        # Track if connection-relevant fields changed
        connection_changed = False

        current_config = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
        if not isinstance(current_config, dict):
            current_config = {}
        previous_config = current_config

        if "config" in updates:
            new_config = updates.pop("config")
            _check_mcp_forwarding(updates.get("type", connection.type), new_config)
            if isinstance(new_config, dict):
                # The connection form edits the type's own fields only; keep
                # the runtime query limits it does not render.
                for key in RUNTIME_CONFIG_KEYS:
                    if key not in new_config and key in current_config:
                        new_config = {**new_config, key: current_config[key]}
                # Server-managed: the scopes the connection's enabled write
                # actions need (see _refresh_action_scopes). Never taken from
                # the request, never dropped by a form save.
                new_config = {k: v for k, v in new_config.items() if k != "action_scopes"}
                if isinstance(current_config, dict) and current_config.get("action_scopes"):
                    new_config["action_scopes"] = current_config["action_scopes"]
                # Gateway header values are write-only: the form sends a blank
                # for one it did not change, which keeps the saved value.
                new_config = _gateway_headers_config(updates.get("type", connection.type), new_config, current_config)
                current_config = new_config
            connection.config = json.dumps(new_config) if isinstance(new_config, dict) else new_config
            connection_changed = True

        # Per-connection query limits live in `config` (read when the client is
        # built) but are not connection parameters: changing one must not
        # re-test the connection or re-index its schema. 0 / null clears the
        # override so the org default applies.
        limit_updates = {k: updates.pop(k) for k in RUNTIME_CONFIG_KEYS if k in updates}
        if limit_updates and isinstance(current_config, dict):
            merged = dict(current_config)
            for key, value in limit_updates.items():
                if value:
                    merged[key] = int(value)
                else:
                    merged.pop(key, None)
            connection.config = json.dumps(merged)

        auth_method_changed = _config_auth_type(current_config) != _config_auth_type(previous_config)
        credential_changes = {}
        new_credentials = updates.pop("credentials", None) if "credentials" in updates else None
        if new_credentials:
            # Credential edits are partial updates, like test overrides:
            # omitted/blank values keep the saved value. Never replace the
            # entire blob when rotating a single secret or identifier.
            credential_changes = {k: v for k, v in new_credentials.items() if v is not None and v != ""}
        target_type = updates.get("type", connection.type)
        # A change of method alone only matters where methods are exclusive;
        # elsewhere the stored credentials are left exactly as they were.
        if new_credentials or (auth_method_changed and _auth_methods_exclusive(target_type)):
            existing = connection.decrypt_credentials() or {}
            # Merge, then keep only what the (possibly new) auth method owns:
            # switching method must not leave the previous method's key or
            # marker in the stored credentials.
            merged = _prepare_auth_credentials(
                target_type, current_config, _merge_credential_changes(target_type, existing, new_credentials),
            )
            if credential_changes or merged != existing:
                connection.encrypt_credentials(merged)
                connection_changed = True

        if target_type == "appdynamics" and (current_config is not previous_config or new_credentials):
            if await _rebind_appdynamics_analytics_key(
                db, connection, previous_config, current_config, new_credentials,
            ):
                connection_changed = True

        if connection_changed:
            # Drop pooled engines for the PREVIOUS config while it is still on
            # the row — after the setattr loop the old URI is unrecoverable and
            # a pool pointed at the old host/credentials would keep serving.
            _invalidate_engine_pool(connection)

        # A connector that becomes a personal one (its sign-in moved to each
        # person) starts private, as a new one would. Keeping it open is a
        # choice of its own, judged against the policy it ends up with: sending
        # back the level it already had is not a way around the full-admin rule.
        final_type = updates.get("type", connection.type)
        final_policy = updates.get("auth_policy") or connection.auth_policy
        if (private_content.is_personal_connector(final_type, final_policy)
                and not private_content.is_personal_connector(connection.type, connection.auth_policy)):
            if "monitoring_level" not in updates:
                updates["monitoring_level"] = private_content.MONITORING_METADATA
            elif updates["monitoring_level"] != private_content.MONITORING_METADATA:
                await private_content.require_level_change(
                    db, organization, current_user, final_type, final_policy, updates["monitoring_level"])

        if connection.type == "custom_api" and updates.get("config") is not None:
            await _note_authored_policies(db, connection)

        for field, value in updates.items():
            if value is not None and hasattr(connection, field):
                setattr(connection, field, value)

        if connection_changed:
            _check_tool_provider_url(connection.type, connection.config)
            _check_network_dir_root(connection.type, connection.config)
            _check_query_tag_label(connection.config)

        # Revalidate if connection fields changed
        if connection_changed and connection.auth_policy == "system_only":
            current_config = json.loads(connection.config) if isinstance(connection.config, str) else connection.config
            current_credentials = connection.decrypt_credentials()
            
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(source="connection_test", connection_id=connection.id,
                                    org_id=getattr(organization, "id", None),
                                    user_id=getattr(current_user, "id", None)):
                validation_result = await self.test_connection_params(
                    data_source_type=connection.type,
                    config=current_config,
                    credentials=current_credentials,
                )
            
            # Block the save only when the host is genuinely unreachable. The
            # probe is a heuristic — an API whose root answers 404 while its
            # endpoints work fine (FastAPI, SAP service roots) must still be
            # savable; the Test buttons exist for the admin to judge the rest.
            if not validation_result.get("success") and not validation_result.get("reachable"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Updated configuration is invalid: {validation_result.get('message')}"
                )
            if validation_result.get("success"):
                # The saved settings were just seen working: a connection that
                # was down is back now, not at the next health sweep.
                connection.last_connection_status = "success"
                connection.last_connection_checked_at = datetime.utcnow()
                self._record_probe_outcome(connection, True)
                self._sync_agents_with_connection(connection)

        # Written before the reads below would do it: two renames at once can
        # both pass the name check above.
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail=_NAME_TAKEN)

        # It is private now and was not: the runs that already used it close
        # too, in the same transaction, so the level is never saved without
        # them. A failure here saves nothing and the admin can try again.
        if not was_private and private_content.connection_level(
            connection, await private_content.connectors_enforced(db, organization.id),
        ) == private_content.MONITORING_METADATA:
            try:
                await db.flush()
                await private_content.backfill_private_runs(db, organization.id, [str(connection_id)], commit=False)
            except Exception:
                logger.exception("stamping past runs of connection %s failed; nothing saved", connection_id)
                await db.rollback()
                raise HTTPException(
                    status_code=503,
                    detail="Earlier conversations on this connection could not be made private, so nothing was saved. Try again.",
                )

        try:
            await db.commit()

            # Refresh tables/tools if connection changed.
            # Schema refresh is backgrounded; tool refresh stays synchronous.
            if connection_changed:
                if connection.type in self._TOOL_PROVIDER_TYPES:
                    from app.data_sources.clients.connector_actions import NATIVE_TOOL_PROVIDER_TYPES
                    if connection.auth_policy == "system_only" or connection.type in NATIVE_TOOL_PROVIDER_TYPES:
                        await self.refresh_tools(db=db, connection=connection)
                elif not self._is_per_user_catalog(connection.type, connection.config):
                    # See create_connection: index shared-catalog sources
                    # regardless of credential truthiness; skip per-user catalogs.
                    from app.services.connection_indexing_service import (
                        ConnectionIndexingService,
                    )
                    await ConnectionIndexingService().start(
                        db=db, connection=connection, trigger="edited", triggered_by=getattr(current_user, "id", None),
                    )

            # Audit log
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="connection.updated",
                    user_id=str(current_user.id),
                    resource_type="connection",
                    resource_id=str(connection_id),
                    details={"name": connection.name},
                )
            except Exception:
                pass
            # Who can read these runs in Monitoring changed: its own entry.
            if connection.monitoring_level != previous_monitoring_level:
                try:
                    await audit_service.log(
                        db=db,
                        organization_id=str(organization.id),
                        action=private_content.AUDIT_LEVEL_CHANGED,
                        user_id=str(current_user.id),
                        resource_type="connection",
                        resource_id=str(connection_id),
                        details={"name": connection.name, "from": previous_monitoring_level,
                                 "to": connection.monitoring_level},
                    )
                except Exception:
                    pass

            # Re-fetch with eager loading to avoid lazy load issues in async context
            return await self.get_connection(db, connection_id, organization)
        except IntegrityError:
            await db.rollback()
            raise HTTPException(
                status_code=409,
                detail=_NAME_TAKEN,
            )

    async def delete_connection(
        self,
        db: AsyncSession,
        connection_id: str,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Delete a connection and all related data.

        This will cascade delete:
        - ConnectionTable records (schema cache)
        - DataSourceTable records linked to those ConnectionTables
        - UserConnectionCredentials (per-user auth)
        - UserConnectionTable/Column (user overlays)
        - domain_connection junction records (DB-level cascade)

        Agents are never deleted with a connection: every agent linked to it is
        unlinked first (the same cleanup as removing a connection from an
        agent), and one that had no other connection is kept, connectionless,
        with its instructions, queries, files and description. A connector
        (someone's own mailbox, an MCP preset) with no other connection is the
        exception: it is deleted with the connection.
        """
        # Capture the org id as a plain string up front. The retry path below
        # rolls back on a concurrent-write FK violation, and a rollback expires
        # every ORM instance — so touching `organization.id` afterwards would
        # fire implicit (sync) lazy IO and raise MissingGreenlet under asyncpg.
        organization_id = str(organization.id)
        current_user_id = str(current_user.id)

        # Drain any in-flight schema indexing for this connection before we
        # delete. The indexer runs on a background loop with its own session
        # and inserts `connection_tables` rows asynchronously (see
        # ConnectionIndexingService). If it commits a row after our ORM has
        # snapshotted the (delete-orphan) collection, the parent DELETE leaves
        # an orphan child and Postgres rejects it with a foreign-key violation
        # ("connection_tables_connection_id_fkey"). SQLite doesn't enforce the
        # FK so it silently passed there — this was the flaky e2e failure.
        # Waiting for the writer to reach a terminal state means the eager load
        # below sees every committed child, so the cascade deletes them all.
        from app.services.connection_indexing_service import ConnectionIndexingService
        indexing_service = ConnectionIndexingService()

        async def _drain() -> None:
            try:
                await indexing_service.wait_for_active(db, connection_id, timeout_s=120.0)
            except TimeoutError:
                logger.warning(
                    "delete_connection: indexing still active after wait; proceeding",
                    extra={"connection_id": str(connection_id)},
                )

        async def _load_and_delete(org: Organization) -> str:
            connection = await self.get_connection(db, connection_id, org)
            connection_name = connection.name
            nonlocal deleted_config
            deleted_config = connection.config

            # Drop this connection's pooled engines while the row is still
            # readable — building the pool key needs its config and
            # credentials, and after the delete they are gone. Without this a
            # live pool keeps a handful of authenticated sessions open against
            # a source the user believes they disconnected, until it ages out.
            # Idempotent, which matters because the caller retries this whole
            # function on a concurrent-write FK violation.
            _invalidate_engine_pool(connection)

            # The connection's full-text index goes with it. Removed here
            # rather than left to the foreign key: SQLite does not enforce
            # cascades in this app, and its FTS rows hang off no key at all.
            from app.services.file_index_store import FileIndexStore
            await FileIndexStore(db).clear(str(connection.id))

            # Agents' per-connection settings (their Slack channels) go too —
            # same reason: SQLite doesn't enforce the FK cascade here.
            from sqlalchemy import delete as _delete
            from app.models.data_source_connection_setting import DataSourceConnectionSetting
            await db.execute(_delete(DataSourceConnectionSetting).where(
                DataSourceConnectionSetting.connection_id == str(connection.id)))

            # Who may use this connection: polymorphic rows, no foreign key.
            from app.services.rbac_service import delete_grants_on
            await delete_grants_on(db, organization_id, "connection", str(connection.id))

            # Every agent was unlinked above; the domain_connection cascade
            # only catches a link added concurrently since.
            await db.delete(connection)
            await db.commit()
            return connection_name

        deleted_config = None
        await _drain()

        # Unlink every agent first, through the same cleanup as removing a
        # connection from an agent (its tables and what hangs off them —
        # stats, usage, feedback, instruction references, overlays, tool
        # policies, per-connection settings). The ORM cascade on the delete
        # below misses the references that carry no foreign key. An agent
        # left with no connection is kept: its instructions, queries, lists,
        # files and description stay, and a connection can be linked again.
        #
        # The exception is a *connector* (someone's Gmail, Outlook, an MCP
        # preset — app/services/data_source_kind.py) with no other connection:
        # it is nothing but a line into this connection, so it goes with it,
        # through the full agent delete.
        from app.services.data_source_service import DataSourceService
        ds_service = DataSourceService()
        connection = await self.get_connection(db, connection_id, organization)
        has_file_table_cache = connection.type == "network_dir"
        linked = [
            (str(ds.id), ds.name, len(ds.connections or []))
            for ds in (connection.data_sources or [])
        ]
        agent_count = len(linked)
        if agent_count:
            logger.info(
                f"Deleting connection {connection.name} ({connection_id}) which is linked to "
                f"{agent_count} agent(s): {[name for _, name, _ in linked]}"
            )
        sole_connectors = await connectors_deleted_with(db, connection)
        # Every connector to delete is checked first, so one that cannot be
        # deleted stops the connection delete before anything is removed.
        for ds_id, ds_name in sole_connectors:
            await ds_service._assert_nothing_blocks_agent_delete(db, ds_id, ds_name)
        # The dashboards that use it through a connector deleted with it:
        # found now, told once the delete is done. (Those that use it through
        # an agent that is kept are told by the unlink below.)
        from app.services import connection_dependencies as conn_deps
        connection_label = connection.name
        through_connectors = [
            (ds_name, await conn_deps.dashboards_using_connection(db, organization_id, ds_id, str(connection_id)))
            for ds_id, ds_name in sole_connectors
        ]
        deleted_connector_names: list = []
        # The unlinks below find their dashboards; told after the delete.
        deferred_notices: list = []
        for ds_id, ds_name in sole_connectors:
            await ds_service.delete_data_source(db, ds_id, organization, current_user)
            deleted_connector_names.append(ds_name)
        if sole_connectors:
            db.expire_all()
            organization = await db.get(Organization, organization_id)
        connectionless_agent_names: list = []
        deleted_ids = {ds_id for ds_id, _ in sole_connectors}
        for ds_id, ds_name, n_connections in linked:
            if ds_id in deleted_ids:
                continue
            await ds_service.remove_connection_from_domain(
                db=db, data_source_id=ds_id, connection_id=str(connection_id),
                organization=organization, current_user=current_user,
                notice_kind=conn_deps.DELETED, deferred_notices=deferred_notices,
            )
            if n_connections <= 1:
                connectionless_agent_names.append(ds_name)
        # Start the delete below from a clean session. The loaded connection
        # still lists the agents just unlinked, and the unlink's bulk deletes
        # leave any table rows this session already held in a deleted state —
        # the connection's ORM cascade would try to delete them a second time.
        if linked:
            db.expunge_all()
        else:
            db.expire_all()
        organization = await db.get(Organization, organization_id)

        try:
            connection_name = await _load_and_delete(organization)
        except IntegrityError:
            # Safety net for the (now narrow) window where a concurrent writer
            # committed a child row after our eager load. Roll back, drain the
            # indexer again, then re-fetch so the eager load picks up the
            # straggler children and the ORM cascade deletes the full chain.
            # The rollback expired `organization`, so re-load it (by id) before
            # reusing it — see the MissingGreenlet note above.
            await db.rollback()
            logger.warning(
                "delete_connection: FK violation on delete; draining indexer "
                "and retrying",
                extra={"connection_id": str(connection_id)},
            )
            organization = await db.get(Organization, organization_id)
            await _drain()
            connection_name = await _load_and_delete(organization)

        if has_file_table_cache:
            from app.data_sources.clients._network_dir_tables import clear_cache
            await asyncio.to_thread(clear_cache, connection_id)

        # A generated demo dataset's SQLite file belongs to its connection.
        from app.services.demo_data.installer import remove_generated_file
        remove_generated_file(deleted_config)

        # Told only now that the connection is gone: a delete that fails
        # above leaves nobody holding a "deleted" notice.
        for ds_name, found in through_connectors:
            if found["sure"]:
                await conn_deps.tell_owners(
                    db, organization_id, found["sure"], kind=conn_deps.DELETED, agent_name=ds_name,
                    connection_name=connection_label, remaining=[], actor_id=current_user_id)
        for notice in deferred_notices:
            await conn_deps.tell_owners(db, organization_id, **notice)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=organization_id,
                action="connection.deleted",
                user_id=current_user_id,
                resource_type="connection",
                resource_id=str(connection_id),
                details={"name": connection_name, "impacted_agents": agent_count,
                         "agents_without_connections": connectionless_agent_names,
                         "deleted_connectors": deleted_connector_names},
            )
        except Exception:
            pass

        return {
            "message": "Connection deleted successfully",
            "impacted_agents": agent_count,
            # Agents that had only this connection: kept, now connectionless.
            "agents_without_connections": connectionless_agent_names,
            # Connectors that had only this connection: deleted with it.
            "deleted_connectors": deleted_connector_names,
        }

    async def test_tool_params(
        self,
        data_source_type: str,
        config: dict,
        credentials: dict,
        tool_name: str,
        arguments: Optional[dict] = None,
    ) -> dict:
        """Invoke ONE tool with sample arguments against the given (possibly
        unsaved) connection parameters — powers the per-tool "Test" button in
        the Custom API authoring modal. Returns a truncated preview rather
        than the full payload; the point is "does this endpoint work", not
        data transfer."""
        if data_source_type not in self._TOOL_PROVIDER_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Connection type '{data_source_type}' does not support tools",
            )
        try:
            client = self._resolve_client_by_type(
                data_source_type=data_source_type,
                config=config,
                credentials=credentials,
            )
            result = await client.acall_tool(tool_name, arguments or {})
            data = result.get("data")
            preview = data if isinstance(data, str) else json.dumps(
                data, ensure_ascii=False, default=str, indent=2
            )
            preview = preview or ""
            return {
                "success": bool(result.get("success")),
                "error": result.get("error"),
                "content_type": result.get("content_type"),
                "data_preview": preview[:4000],
                "truncated": len(preview) > 4000,
            }
        except HTTPException:
            raise
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "content_type": "text",
                "data_preview": "",
                "truncated": False,
            }

    async def _verify_dcr_discovery(self, config: dict, credentials: dict, result: dict) -> dict:
        """Run OAuth discovery for a DCR connection at Verify time.

        Reachability alone used to pass Verify for DCR — the server answering
        401 *is* the healthy state — and then Sign in failed on discovery, the
        one step that could have said what was wrong. Discovery is a few GETs,
        so run it here: report what a sign-in will actually request (so the
        admin sees it before anyone clicks Sign in), or fail now with the reason.
        """
        from app.services.mcp_dcr_service import discover_mcp_oauth

        server_url = (config or {}).get("server_url") or ""
        try:
            meta = await discover_mcp_oauth(server_url, verify_ssl=(config or {}).get("verify_ssl", True))
        except Exception as e:
            return {
                **result,
                "success": False,
                "message": f"Server reachable, but OAuth discovery failed: {e}",
            }
        if not meta.get("registration_endpoint"):
            return {
                **result,
                "success": False,
                "message": (
                    f"Server reachable, but its authorization server ({meta.get('issuer')}) does "
                    "not advertise a registration_endpoint, so a client cannot be registered "
                    "automatically. Choose the admin-registered OAuth app option and supply a client ID."
                ),
            }
        override = (credentials or {}).get("scopes") or ""
        effective = override or meta.get("scopes") or ""
        detected = {
            "authorize_url": meta["authorize_url"],
            "token_url": meta["token_url"],
            "registration_endpoint": meta["registration_endpoint"],
            "resource": meta.get("resource"),
            "scopes": meta.get("scopes") or "",
            "scopes_source": meta.get("scopes_source"),
            "effective_scopes": effective,
        }
        if effective:
            message = (
                "Server reachable — sign-in required (as configured). "
                f"Sign-in will request: {effective}."
            )
        else:
            message = (
                "Server reachable — sign-in required (as configured). "
                "The server advertises no scopes; sign-in will request none."
            )
        return {**result, "message": message, "detected": detected}

    async def test_connection_params(
        self,
        data_source_type: str,
        config: dict,
        credentials: dict,
        shared_credentials: bool = True,
        form_config: bool = False,
        current_user: User = None,
    ) -> dict:
        """Test connection with given parameters (before saving).

        `current_user` is who runs the test. An auth variant that signs each
        member in by their own BOW identity (KMS Lighthouse secret key) has no
        account of its own to test with, so the test runs as that person.

        `form_config` is True when `config` comes straight from a request and
        not from a saved connection: a gateway header value must then be one
        the caller typed, never a stored (encrypted) one.

        `shared_credentials` is False when the credentials are one member's own
        (or the connection is per-user), where an optional capability the
        member has no secret for is a note rather than a failure.
        """
        _validate_connection_config(data_source_type, config)
        # Per-user OAuth MCP connectors (oauth_app / DCR) have NO token at
        # admin-config time — the admin only registers the OAuth client; each
        # user signs in later. So an authenticated tools/list is impossible here,
        # and the server answering the unauthenticated probe with an auth
        # challenge (401/403/WWW-Authenticate) is the *expected* healthy response.
        # Treat "reachable but requires sign-in" as a pass; the real per-user auth
        # is validated at the OAuth callback (test_user_connection).
        try:
            _check_tool_provider_url(data_source_type, config)
            _check_network_dir_root(data_source_type, config)
            _reject_unsafe_google_keys(credentials)
            _check_query_tag_label(config)
            if form_config:
                config = _gateway_headers_config(data_source_type, config, seal=False)
            credentials = _prepare_auth_credentials(data_source_type, config, credentials)
            from app.services.member_login_identity import credentials_for_test
            credentials = credentials_for_test(data_source_type, config, credentials, current_user)
        except HTTPException as e:
            return {"success": False, "message": e.detail, "connectivity": False}
        except AppError as e:
            return {"success": False, "message": e.message, "connectivity": False}
        oauth_user_mode = (
            data_source_type == "mcp"
            and (config or {}).get("auth_type") in ("oauth_app", "dcr")
        )
        try:
            client = self._resolve_client_by_type(
                data_source_type=data_source_type,
                config=config,
                credentials=credentials,
            )

            # Test basic connectivity
            connection_status = await client.atest_connection()
            if not connection_status.get("success"):
                if oauth_user_mode and _looks_like_auth_challenge(connection_status.get("message")):
                    result = {
                        "success": True,
                        "message": "Server reachable — sign-in required (as configured). Tools load after each user signs in.",
                        "connectivity": True,
                        "schema_access": False,
                        "requires_user_auth": True,
                    }
                    if (config or {}).get("auth_type") == "dcr":
                        result = await self._verify_dcr_discovery(config, credentials, result)
                    return result
                from app.errors.redact import connection_secrets
                return self._safe_status(connection_status, connection_secrets(config, credentials))

            # These are the shared credentials: Analytics enabled without a
            # key is a failed test here, not a note.
            keyless = _require_appdynamics_analytics(
                data_source_type, connection_status, require_key=shared_credentials)
            if keyless is not connection_status:
                return {**keyless, "schema_access": False}

            # Built-in tool providers (GitLab): the tools are defined in code, so
            # the client's own check (who it connects as, which version) is the
            # whole answer; a tool count would only echo the code back.
            from app.data_sources.clients.connector_actions import NATIVE_TOOL_PROVIDER_TYPES
            if data_source_type in NATIVE_TOOL_PROVIDER_TYPES:
                result = {
                    "success": True,
                    "message": connection_status.get("message") or "Connected successfully.",
                    "connectivity": True,
                    "schema_access": True,
                }
                if (config or {}).get("auth_type") in ("oauth_app", "dcr"):
                    result["requires_user_auth"] = True
                return result

            # For tool providers (MCP/API), list tools instead of schema access
            if data_source_type in self._TOOL_PROVIDER_TYPES:
                try:
                    tools = await client.alist_tools()
                    tool_count = len(tools) if tools else 0
                    # "Found N tool(s)" is only meaningful when the tools were
                    # actually discovered from the server (MCP). For custom_api
                    # the list is the admin's own endpoint definitions, so a
                    # count would just echo the form back with false authority.
                    if data_source_type == "custom_api":
                        message = "Connected successfully."
                    else:
                        message = f"Connected successfully. Found {tool_count} tool(s)."
                    return {
                        "success": True,
                        "message": message,
                        "connectivity": True,
                        "schema_access": True,
                        "table_count": tool_count,
                    }
                except Exception as e:
                    from app.errors.redact import connection_secrets, user_facing_error
                    return {
                        "success": False,
                        "message": "Connected but failed to list tools: "
                                   + user_facing_error(e, connection_secrets(config, credentials)),
                        "connectivity": True,
                        "schema_access": False,
                    }

            # Validate schema access
            # Warehouse query tag: this catalog read is part of a connection
            # check, not indexing (app/data_sources/query_tag.py).
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(source="connection_test"):
                schema_status = await self._avalidate_schema_access(client)

            if not schema_status.get("success"):
                from app.errors.redact import connection_secrets, sanitize_user_message
                return {
                    "success": False,
                    "message": sanitize_user_message(
                        schema_status.get("message") or "Schema validation failed",
                        connection_secrets(config, credentials),
                    ),
                    "connectivity": True,
                    "schema_access": False,
                }

            table_count = schema_status.get("table_count", 0)
            message = _connected_message(
                data_source_type, table_count,
                approximate=bool(schema_status.get("table_count_approximate")),
                config=config,
            ) + unreadable_note(schema_status.get("unreadable"))
            # A client can connect fine and still have something the admin
            # must know (SQL Server: the login cannot stop its own timed-out
            # queries). Its success message is replaced above, so carry the
            # warnings over rather than drop them.
            warnings = [
                w for w in (connection_status.get("warnings") or [])
                if isinstance(w, str) and w.strip()
            ]
            if warnings:
                message = message.rstrip() + " " + " ".join(warnings)
            message = message.rstrip() + status_notes(connection_status)
            result = {
                "success": True,
                "message": message,
                "connectivity": True,
                "schema_access": True,
                "table_count": table_count,
            }
            if warnings:
                result["warnings"] = warnings
            return result
        except Exception as e:
            from app.errors.redact import connection_secrets, user_facing_error
            return {
                "success": False,
                "message": user_facing_error(e, connection_secrets(config, credentials)),
                "connectivity": False,
                "schema_access": False,
            }

    async def test_connection(
        self,
        db: AsyncSession,
        connection_id: str,
        organization: Organization,
        current_user: User = None,
        config_overrides: dict = None,
        credential_overrides: dict = None,
        persist: bool = True,
        test_as_email: str = None,
        data_source_id: str = None,
    ) -> dict:
        """Test an existing connection, optionally with override config/credentials.

        ``data_source_id``: test it as that agent uses it, with the login the
        caller saved there.

        ``persist=False`` runs the probe and returns the result without writing
        any cached status or ``is_active`` change: read-only callers (view-level
        agent members) may check connectivity but not flip org-wide state.

        The response is always augmented with a `timings.total_ms` field and a
        non-None `details` dict (may be empty). Clients that fill in richer
        timings/details have them preserved.
        """
        import time as _time
        connection = await self.get_connection(db, connection_id, organization)
        # Read before the probe: a failure can leave the session unusable, and
        # then even reading an attribute of `connection` raises.
        secrets = self._error_secrets(connection, config_overrides, credential_overrides)

        # Unsaved AppDynamics settings are a rehearsal of Save, not a health
        # check: they get Save's strictness about Analytics, and whatever they
        # show says nothing about the saved connection, so it is not recorded.
        rehearsal = connection.type == "appdynamics" and bool(config_overrides or credential_overrides)
        # Nor does any other test of settings that are not saved: a failed try
        # must not take the live connection down, nor a good one bring it up.
        if rehearsal or _overrides_change_settings(connection, config_overrides, credential_overrides):
            persist = False

        t0 = _time.perf_counter()
        try:
            # A probe needs the connection, never rows: on a protected
            # connection this tests the saved destination and credentials
            # (overrides are still refused in construct_client).
            client = await self.construct_client(
                db, connection, current_user,
                config_overrides=config_overrides,
                credential_overrides=credential_overrides,
                catalog_only=True, allow_anonymous_probe=True, test_as_email=test_as_email,
                data_source_id=data_source_id,
            )
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(source="connection_test", connection_id=connection.id,
                                    org_id=getattr(organization, "id", None),
                                    user_id=getattr(current_user, "id", None)):
                connection_status = await client.atest_connection()

            # No Analytics strictness for the saved settings: this is the
            # health check of a saved connection (it feeds is_active and the
            # down alerts), and an Events Service outage must not take
            # Controller queries down with it. The client reports Analytics
            # in the message instead.
            if rehearsal:
                connection_status = _require_appdynamics_analytics(
                    connection.type, connection_status,
                    require_key=connection.auth_policy != "user_required")
            success = bool(connection_status.get("success")) if isinstance(connection_status, dict) else bool(connection_status)
            if (not success and isinstance(connection_status, dict) and connection.auth_policy == "user_required"
                    and connection_status.get("requires_user_auth") and connection_status.get("connectivity")):
                # A per-user connection with no shared account (Exchange
                # Server): the server answering with a sign-in request is the
                # whole health check, not a failure.
                connection_status = {**connection_status, "success": True}
                success = True
            if (not success and isinstance(connection_status, dict) and connection.type == "custom_api"
                    and connection_status.get("reachable")):
                # A custom API is probed at its base URL, which often has no
                # resource of its own: the host answers 401/404 there while
                # every tool path works. Saving already accepts that answer, so
                # the health check must too, or the connection saves fine and
                # is taken down by the next sweeps. Only an API that does not
                # answer (network error, timeout, 5xx) counts as down. The
                # probe's own message is kept and flagged as a warning.
                connection_status = {**connection_status, "success": True, "warning": True}
                success = True

            connection_status = self._safe_status(connection_status, secrets)

            if success and data_source_id and current_user is not None and connection.auth_policy == "user_required":
                # The caller's own login was just seen working: theirs to
                # record, whatever ``persist`` says about org-wide state.
                from app.services.connection_identity import get_user_agent_login_row
                login = await get_user_agent_login_row(db, connection, current_user, data_source_id)
                if login is not None:
                    login.last_used_at = datetime.utcnow()
                    await db.commit()

            if not persist:
                return self._finish_status(connection_status, t0)

            # Cache the test result
            if current_user is None:
                connection.last_connection_status = "success" if success else "not_connected"
                connection.last_connection_checked_at = datetime.utcnow()

            # Update is_active for system_only connections
            if connection.auth_policy == "system_only":
                self._record_probe_outcome(connection, success)
                self._sync_agents_with_connection(connection)

            await db.commit()
            await self._alert_on_health_transition(db, connection, current_user)
            return self._finish_status(connection_status, t0)

        except Exception as e:
            from app.errors.redact import describe_for_log, user_facing_error
            logger.warning("connection test failed for %s: %s", connection_id, describe_for_log(e))
            message = user_facing_error(e, secrets)
            if persist:
                # A failure inside the client or the DB (a dropped connection,
                # a failed flush) can leave the session unusable: committing on
                # it raised and turned a readable probe failure into a bare
                # "Internal server error". Retry once on a clean session, and
                # never let recording the outcome hide the outcome itself.
                async def _record_failure(conn: Connection) -> None:
                    if current_user is None:
                        conn.last_connection_status = "not_connected"
                        conn.last_connection_checked_at = datetime.utcnow()
                    if conn.auth_policy == "system_only":
                        self._record_probe_outcome(conn, False)
                        self._sync_agents_with_connection(conn)
                    await db.commit()
                    await self._alert_on_health_transition(db, conn, current_user)

                for attempt in range(2):
                    try:
                        if attempt:
                            await db.rollback()
                            # Rollback expired every loaded object (the org
                            # too): reload by the id already authorized above,
                            # overwriting the expired instance in place.
                            from app.models.data_source import DataSource
                            connection = (await db.execute(
                                select(Connection)
                                .options(selectinload(Connection.data_sources)
                                         .selectinload(DataSource.connections))
                                .where(Connection.id == str(connection_id))
                                .execution_options(populate_existing=True)
                            )).scalar_one()
                        await _record_failure(connection)
                        break
                    except Exception as persist_exc:
                        if attempt:
                            logger.warning(
                                "could not record failed connection test for %s: %s",
                                connection_id, describe_for_log(persist_exc),
                            )
                            try:
                                await db.rollback()
                            except Exception:
                                pass
            return {
                "success": False,
                "message": message,
                "timings": {"total_ms": round((_time.perf_counter() - t0) * 1000, 1)},
                "details": {},
            }

    @staticmethod
    def _error_secrets(connection: Connection, config_overrides: dict = None,
                       credential_overrides: dict = None) -> list:
        """Secret values to mask out of a test/indexing error shown to the
        admin: the connection's passwords, tokens and keys, stored and as
        overridden by the form. Best-effort; patterns still apply when a
        blob can't be read."""
        import json as _json
        from app.errors.redact import connection_secrets

        try:
            config = connection.config
            if isinstance(config, str):
                config = _json.loads(config or "{}")
        except Exception:
            config = {}
        try:
            credentials = connection.decrypt_credentials() if connection.credentials else {}
        except Exception:
            credentials = {}
        merged_config = {**(config or {}), **(config_overrides or {})}
        merged_creds = {**(credentials or {}), **(credential_overrides or {})}
        try:
            # The form sends a blank for a gateway header it did not change, so
            # the saved values are read from the stored config as well.
            from app.data_sources.gateway_headers import gateway_header_secrets
            secrets = set(connection_secrets(merged_config, merged_creds)) | set(gateway_header_secrets(config))
            return sorted(secrets, key=len, reverse=True)
        except Exception:
            return []

    @staticmethod
    def _safe_status(connection_status, secrets) -> dict:
        """Redact a client's failure message before it reaches the UI.

        Clients put the driver's own text in ``message`` (that's what makes it
        actionable), and drivers echo connection strings and tokens.
        Success messages are ours ("Connected. Found N tables") and kept."""
        from app.errors.redact import sanitize_user_message

        if not isinstance(connection_status, dict):
            return {"success": bool(connection_status), "message": ""}
        if not connection_status.get("success") and connection_status.get("message"):
            connection_status = dict(connection_status)
            connection_status["message"] = sanitize_user_message(
                connection_status["message"], secrets,
            )
        return connection_status

    @staticmethod
    def _record_probe_outcome(connection: Connection, success: bool) -> None:
        """Apply one probe result to a shared connection's ``is_active``.

        A success reactivates at once. A failure deactivates only after
        ``BOW_CONN_DEACTIVATE_AFTER_FAILURES`` (default 3) failures in a row:
        an inactive connection drops out of every agent's context, so a single
        slow or busy moment on the source (a BI server mid-reload, a network
        blip) must not make the agent report it as disconnected.
        """
        if success:
            connection.consecutive_test_failures = 0
            if not connection.is_active:
                connection.is_active = True
            connection.unreachable_since = None
            return
        failures = (connection.consecutive_test_failures or 0) + 1
        connection.consecutive_test_failures = failures
        try:
            threshold = max(1, int(os.environ.get("BOW_CONN_DEACTIVATE_AFTER_FAILURES", 3)))
        except (TypeError, ValueError):
            threshold = 3
        if failures >= threshold and connection.is_active:
            connection.is_active = False
            # Kept for the whole outage (later failed probes do not move it),
            # so the agent can say since when the source has been unreachable.
            connection.unreachable_since = datetime.utcnow()

    @staticmethod
    def _sync_agents_with_connection(connection: Connection) -> None:
        """Make each agent's ``is_active`` follow its shared connections.

        The agent flag is what the agents list and the sidebar show, but it was
        only refreshed by the agent-level "Test connection" — so a connection
        the background sweep had taken down still showed its agents as healthy.
        Same rule as that agent-level test: only agents whose connections are
        all shared (``system_only``) follow them; a per-user connection's probe
        says nothing about the agent for everybody else.
        """
        for ds in (connection.data_sources or []):
            conns = list(ds.connections or [])
            if not conns or any(
                (getattr(c, "auth_policy", None) or "system_only") != "system_only"
                for c in conns
            ):
                continue
            up = all(bool(c.is_active) for c in conns)
            if bool(ds.is_active) != up:
                ds.is_active = up

    @staticmethod
    async def _alert_on_health_transition(
        db: AsyncSession,
        connection: Connection,
        current_user: User = None,
    ) -> None:
        """Send any down/restored alert a shared connection still owes.

        Only automated probes (``current_user is None``) alert: a human clicking
        "Test connection" is diagnosing and must not spray the admins with
        mail. Alerts follow what was last *announced*
        (``Connection.health_alert_state``), not this probe's edge, so an
        outage a manual test flipped is still announced by the next sweep.
        Best-effort — a failed alert can never break the probe that triggered
        it, which has already committed.
        """
        if current_user is not None or connection.auth_policy != "system_only":
            return
        try:
            from app.services.connection_alerts import notify_connection_health
            await notify_connection_health(db, connection)
        except Exception:  # noqa: BLE001
            logger.warning(
                "connection health alert failed for %s", getattr(connection, "id", "?"),
                exc_info=True,
            )
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _finish_status(connection_status, t0):
        import time as _time
        if isinstance(connection_status, dict):
            timings = dict(connection_status.get("timings") or {})
            timings.setdefault("total_ms", round((_time.perf_counter() - t0) * 1000, 1))
            connection_status["timings"] = timings
            if connection_status.get("details") is None:
                connection_status["details"] = {}
        return connection_status

    async def list_kerberos_access(self, db: AsyncSession, connection: Connection) -> list[dict]:
        """Per-member Kerberos SSO verification roster for a connection.

        Reads the status-only marker rows (no secrets). ``verified`` is True once
        a member's delegated access has been confirmed (a successful verify or
        query stamped ``last_used_at``); ``last_error`` carries the last failure.
        """
        from app.services.connection_identity import KERBEROS_SSO_MODE
        rows = (await db.execute(
            select(UserConnectionCredentials).where(
                UserConnectionCredentials.connection_id == str(connection.id),
                UserConnectionCredentials.auth_mode == KERBEROS_SSO_MODE,
                UserConnectionCredentials.is_active == True,  # noqa: E712
            )
        )).scalars().all()
        roster = []
        for r in rows:
            md = getattr(r, "metadata_json", None) or {}
            roster.append({
                "user_id": r.user_id,
                "principal": md.get("principal"),
                "verified": bool(r.last_used_at and not md.get("last_error")),
                "last_verified_at": r.last_used_at,
                "last_error": md.get("last_error"),
            })
        return roster

    async def test_user_connection(
        self,
        db: AsyncSession,
        connection_id: str,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Test a connection using the current user's saved credentials."""
        connection = await self.get_connection(db, connection_id, organization)

        from app.services.connection_identity import (
            get_user_agent_login_row, get_user_conn_cred_row,
            supports_user_kerberos_sso, record_kerberos_verification,
        )
        from app.services.member_login_identity import member_email, record_member_email_check
        signing_in = False
        try:
            if member_email(connection):
                # Their own press of Sign in (or Check access): it ends a sign-out.
                from app.services.member_login_identity import is_signed_out, sign_in_member
                signing_in = await is_signed_out(db, connection, current_user)
                if signing_in:
                    await sign_in_member(db, connection, current_user)
            # Their login may be saved on an agent instead of the connection.
            login = None
            if await get_user_conn_cred_row(db, connection, current_user) is None:
                login = await get_user_agent_login_row(db, connection, current_user)
            client = await self.construct_client(
                db, connection, current_user, catalog_only=True,
                data_source_id=str(login.data_source_id) if login is not None else None)
            connection_status = await client.atest_connection()
            connection_status = self._safe_status(connection_status, self._error_secrets(connection))
            success = bool(connection_status.get("success")) if isinstance(connection_status, dict) else bool(connection_status)

            # Kerberos SSO has no stored credential — record a status-only marker
            # row so the badge shows "verified" and the admin roster is populated.
            if supports_user_kerberos_sso(connection):
                await record_kerberos_verification(
                    db, connection, current_user, success,
                    error=None if success else (connection_status.get("message") if isinstance(connection_status, dict) else None),
                )
            elif member_email(connection):
                # Signed in by email: nothing is stored for the member, only
                # what the source answered, so the UI can say "Connected" or
                # "no account for your email".
                await record_member_email_check(
                    db, connection, current_user, success,
                    error=None if success else (connection_status.get("message") if isinstance(connection_status, dict) else None),
                    sign_in=True,
                )
                if success:
                    # No sign-in starts this member's file list: an access check does.
                    from app.services.member_file_lists import ensure_member_file_list
                    await ensure_member_file_list(db, connection, current_user, triggered_by=str(current_user.id))
            elif success:
                # Update the user's credential last_used_at on success
                from app.models.user_connection_credentials import UserConnectionCredentials
                result = await db.execute(
                    select(UserConnectionCredentials).where(
                        UserConnectionCredentials.connection_id == str(connection.id),
                        UserConnectionCredentials.user_id == str(current_user.id),
                        UserConnectionCredentials.is_active == True,
                    )
                )
                user_cred = login or result.scalars().first()
                if user_cred:
                    user_cred.last_used_at = datetime.utcnow()
                    await db.commit()

            return connection_status
        except Exception as e:
            from app.errors.redact import user_facing_error
            message = user_facing_error(e, self._error_secrets(connection))
            if supports_user_kerberos_sso(connection):
                try:
                    await record_kerberos_verification(db, connection, current_user, False, error=message)
                except Exception:
                    pass
            elif member_email(connection):
                try:
                    await record_member_email_check(db, connection, current_user, False, error=message)
                except Exception:
                    pass
            return {"success": False, "message": message}

    @staticmethod
    def _kms_credentials_error(exc: ValueError):
        """The 422 for a rejected KMS Lighthouse member login: the token-format rule
        gets its own code; anything else lists `field: message` pairs."""
        from app.errors import AppError, ErrorCode
        from app.errors.redact import credentials_error_detail, validation_reasons
        from app.schemas.data_sources.configs import KMS_TOKEN_FORMAT_MESSAGE
        if any(message == KMS_TOKEN_FORMAT_MESSAGE for _, message in validation_reasons(exc)):
            return AppError(ErrorCode.CONNECTION_KMS_TOKEN_FORMAT, KMS_TOKEN_FORMAT_MESSAGE, status_code=422)
        return AppError(ErrorCode.VALIDATION, credentials_error_detail(exc), status_code=422)

    async def save_windows_user_credentials(self, db, connection, user, payload) -> dict:
        """Canonical per-user credential storage for user-required connections
        whose members supply their own identity (SharePoint Server NTLM,
        Documentum user/password or OTDS impersonation).

        Writes the connection-scoped row that runtime resolution reads
        (`resolve_credentials`), so a member's saved identity applies to every
        path — file listing, agent tools, schema overlay. Overlay variants keep
        only the user's identity fields; the connection's system credentials are
        merged underneath at resolve time. OAuth and legacy datasource
        credential flows are unchanged. Callers must authorize read access to
        the connection before invoking this.
        """
        from app.errors import AppError, ErrorCode
        from app.models.user_connection_credentials import UserConnectionCredentials
        from app.schemas.data_source_registry import REGISTRY
        from app.services.connection_identity import KERBEROS_SSO_MODE, get_user_conn_cred_row
        entry = REGISTRY.get(connection.type)
        variant = (entry.credentials_auth.by_auth or {}).get(payload.auth_mode) if entry else None
        manual = (
            variant is not None and "user" in (variant.scopes or [])
            and payload.auth_mode not in ("oauth", "kerberos", KERBEROS_SSO_MODE)
            and connection.type in ("sharepoint_onprem", "sharepoint_onprem_lists", "exchange_onprem", "documentum", "kms_lighthouse",
                                    "confluence_dc", "jira_dc", "teamcenter", "freshdesk", "solidworks_pdm")
        )
        if connection.auth_policy != "user_required" or not manual:
            raise AppError.bad_request(ErrorCode.VALIDATION, "This connection does not accept manual user credentials")
        if connection.allowed_user_auth_modes and payload.auth_mode not in connection.allowed_user_auth_modes:
            raise AppError.bad_request(ErrorCode.VALIDATION, "Authentication mode is not permitted by this connection")
        try:
            credentials = variant.schema(**(payload.credentials or {})).model_dump()
        except ValueError as e:
            if connection.type == "kms_lighthouse":
                raise self._kms_credentials_error(e)
            raise AppError(ErrorCode.VALIDATION, "The required credential fields are missing or invalid", status_code=422)
        checked = None
        if connection.type == "kms_lighthouse":
            # Raises when KMS refuses the login, before anything is stored.
            checked = await self._check_kms_member_login(connection, payload.auth_mode, credentials)
        elif connection.type in ("confluence_dc", "jira_dc", "teamcenter", "freshdesk", "solidworks_pdm"):
            # Raises when Confluence / Jira / Teamcenter / Freshdesk / SOLIDWORKS PDM refuses the token or login, before anything is stored.
            checked = await self._check_confluence_member_login(connection, payload.auth_mode, credentials)
        row = await get_user_conn_cred_row(db, connection, user)
        if row is None:
            row = UserConnectionCredentials(connection_id=str(connection.id), user_id=str(user.id),
                organization_id=str(connection.organization_id), auth_mode=payload.auth_mode, is_active=True, is_primary=True)
        row.auth_mode = payload.auth_mode
        row.last_used_at = None
        row.encrypt_credentials(credentials)
        result = {"success": True, "auth_mode": payload.auth_mode}
        if connection.type in ("kms_lighthouse", "confluence_dc", "jira_dc", "teamcenter", "freshdesk", "solidworks_pdm"):
            # The identity belongs to this login only: a new login drops the old one.
            metadata = {k: v for k, v in (row.metadata_json or {}).items() if k != "verified_identity"}
            identity = checked.get("identity") if checked else None
            if identity:
                metadata["verified_identity"] = identity
            row.metadata_json = metadata
            if checked is not None:
                row.last_used_at = datetime.utcnow()
            result.update(verified=checked is not None, identity=identity)
        db.add(row)
        await db.commit()
        result["indexing_started"] = await self._start_member_catalog_sync(db, connection, user)
        return result

    async def _start_member_catalog_sync(self, db, connection, user) -> bool:
        """Index the member's own catalog right after they save their identity.

        On a user_required connection the agent reads only the member's
        per-user overlay, never the service catalog. Saving a token used to
        write the credential and stop there, so the member's first questions
        found an agent with zero tables until they pressed Re-index in the
        connection settings. OAuth sign-in already starts this same run
        (`connection_oauth` callback); a manual token or login now does too.
        Best-effort: the credential is saved either way, and the schema
        context warms an empty overlay on first prompt as a backstop.

        Table catalogs only (Jira DC, Teamcenter, …). A file source's per-user
        index is a walk of everything the member can read, which they start
        themselves from the connection; until then they are refused rather
        than shown the shared index (`list_files`).
        """
        try:
            from app.ai.tools.implementations.connection_catalog_common import FILE_SOURCE_TYPES
            from app.schemas.data_source_registry import tool_provider_types
            if (connection.type in FILE_SOURCE_TYPES or connection.type in tool_provider_types()
                    or not (connection.data_sources or [])):
                return False
            from app.services.connection_indexing_service import ConnectionIndexingService
            await ConnectionIndexingService().start(
                db=db, connection=connection, user_id=str(user.id),
                trigger="sign_in", triggered_by=str(user.id),
            )
            return True
        except Exception:
            logger.warning(
                "Per-user catalog sync after saving credentials failed for connection %s user %s",
                connection.id, getattr(user, "id", None), exc_info=True,
            )
            return False

    async def _check_confluence_member_login(self, connection, auth_mode: str, credentials: dict) -> dict | None:
        """Check a member's Confluence or Jira Data Center token or login once before it is saved.

        (Confluence: GET /rest/api/user/current; Jira: GET /rest/api/2/myself — each client's test_connection.)

        Returns ``{"identity": ...}`` when Confluence accepted it, and None when it
        could not decide (unreachable, a server error, a space setting the admin
        must fix): that login is saved unchecked. Raises a typed 422 when Confluence
        refused it (401 or an anonymous answer), or when the account is behind a
        CAPTCHA, so a wrong token never reads as "Connected".
        """
        import json
        from app.core.egress import acheck_connection_params
        from app.errors import AppError, ErrorCode
        from app.schemas.data_source_registry import overlay_system_credentials
        config = connection.config
        if isinstance(config, str):
            config = json.loads(config or "{}")
        config = config or {}
        creds = overlay_system_credentials(connection, credentials, auth_mode)
        try:
            await acheck_connection_params(connection.type, {**config, **creds})
            client = self._resolve_client_by_type(data_source_type=connection.type, config=config,
                                                  credentials={**creds, "auth_type": auth_mode})
            outcome = await client.atest_connection()
        except Exception as exc:
            # The class name only: the text may hold a URL or a secret.
            logger.info("%s member login not checked: %s", connection.type, type(exc).__name__)
            return None
        outcome = outcome if isinstance(outcome, dict) else {}
        refused = outcome.get("login_refused")
        if refused:
            jira = connection.type == "jira_dc"
            if connection.type == "teamcenter":
                raise AppError(ErrorCode.CONNECTION_TEAMCENTER_LOGIN_REJECTED,
                               outcome.get("message") or "Teamcenter did not accept this login.", status_code=422)
            if connection.type == "freshdesk":
                raise AppError(ErrorCode.CONNECTION_FRESHDESK_KEY_REJECTED,
                               outcome.get("message") or "Freshdesk did not accept this API key.", status_code=422)
            if connection.type == "solidworks_pdm":
                raise AppError(ErrorCode.CONNECTION_SOLIDWORKS_PDM_LOGIN_REJECTED,
                               outcome.get("message") or "SOLIDWORKS PDM did not accept this login.", status_code=422)
            if refused == "captcha":
                code = ErrorCode.CONNECTION_JIRA_LOGIN_CAPTCHA if jira else ErrorCode.CONNECTION_CONFLUENCE_LOGIN_CAPTCHA
            else:
                code = ErrorCode.CONNECTION_JIRA_LOGIN_REJECTED if jira else ErrorCode.CONNECTION_CONFLUENCE_LOGIN_REJECTED
            raise AppError(code, outcome.get("message") or "The server did not accept this login.", status_code=422)
        if outcome.get("success"):
            return {"identity": (outcome.get("details") or {}).get("identity")}
        if outcome.get("reachable"):
            # Confluence accepted the login; only the connection's space list is off (an admin fix).
            return None
        return None

    async def _check_kms_member_login(self, connection, auth_mode: str, credentials: dict) -> dict | None:
        """Log in to KMS once with a member's login before it is saved.

        Returns ``{"identity": ...}`` when KMS accepted it, and None when KMS could
        not decide (unreachable, an error, an admin-side setting): that login is
        saved unchecked, as every login was before. Raises a typed 422 when KMS
        refused it, when it accepted it but refused its session (a KMS-side account
        setting, not a wrong password), or when a refusal of the same login is still
        held (the client sends no login then), so a retried Save cannot lock the KMS
        account.
        """
        import json
        from app.core.egress import acheck_connection_params
        from app.errors import AppError, ErrorCode
        from app.schemas.data_source_registry import overlay_system_credentials
        config = connection.config
        if isinstance(config, str):
            config = json.loads(config or "{}")
        config = config or {}
        creds = overlay_system_credentials(connection, credentials, auth_mode)
        try:
            await acheck_connection_params(connection.type, {**config, **creds})
            client = self._resolve_client_by_type(data_source_type=connection.type, config=config, credentials=creds)
            outcome = await client.atest_connection()
        except Exception as exc:
            # The class name only: the text may hold a URL or a secret.
            logger.info("kms_lighthouse member login not checked: %s", type(exc).__name__)
            return None
        outcome = outcome if isinstance(outcome, dict) else {}
        refused = outcome.get("login_refused")
        if refused:
            code = {"held": ErrorCode.CONNECTION_KMS_LOGIN_PAUSED,
                    "session_refused": ErrorCode.CONNECTION_KMS_SESSION_REFUSED}.get(
                        refused, ErrorCode.CONNECTION_KMS_LOGIN_REJECTED)
            raise AppError(code, outcome.get("message") or "KMS Lighthouse did not accept this login.", status_code=422)
        if not outcome.get("success"):
            return None
        return {"identity": (outcome.get("details") or {}).get("identity")}

    async def delete_user_credentials(
        self,
        db: AsyncSession,
        connection_id: str,
        organization: Organization,
        current_user: User,
    ) -> dict:
        """Disconnect: clear the current user's per-user credentials for a
        connection (retaining an inactive opt-out for automatic OBO recovery).
        Per-user OAuth/basic creds live at the CONNECTION level
        (user_connection_credentials), so this is what 'Disconnect' must clear —
        the data-source-level table is a separate, legacy store.
        """
        connection = await self.get_connection(db, connection_id, organization)
        from app.services.member_login_identity import member_email, sign_out_member
        if member_email(connection):
            # Nothing is stored for the member: signing out records the choice.
            await sign_out_member(db, connection, current_user)
            return {"success": True, "message": "Signed out"}
        from app.services.credential_coordination import lock_credential_writes
        await lock_credential_writes(db, str(current_user.id))
        result = await db.execute(
            select(UserConnectionCredentials).where(
                UserConnectionCredentials.connection_id == str(connection.id),
                UserConnectionCredentials.user_id == str(current_user.id),
            )
        )
        rows = result.scalars().all()
        from app.services.connection_oauth_service import ENTRA_OBO_CONNECTION_TYPES
        if connection.type in ENTRA_OBO_CONNECTION_TYPES and connection.auth_policy == "user_required":
            # Missing credentials now trigger stored-login recovery. Retain a
            # token-free inactive marker so an explicit Disconnect opts out.
            marker = rows[0] if rows else UserConnectionCredentials(
                user_id=str(current_user.id), connection_id=str(connection.id),
                organization_id=str(organization.id), auth_mode="oauth",
            )
            marker.encrypt_credentials({})
            marker.is_active = False
            marker.is_primary = False
            marker.expires_at = None
            marker.metadata_json = {"auto_recovery_disabled": True}
            db.add(marker)
            for row in rows[1:]:
                await db.delete(row)
        else:
            for row in rows:
                await db.delete(row)

        # Invalidate this user's per-user schema overlay too — it records the
        # tables they could see while connected. Leaving it accessible would let
        # a disconnected user keep seeing (and the agent keep listing) tables
        # they can no longer reach.
        #
        # We MARK the rows revoked (is_accessible=False, status='revoked')
        # rather than delete them: the read surfaces already filter on
        # is_accessible == True, so this immediately hides the tables while
        # preserving audit history. The overlay is repopulated on the next
        # connect/fetch via _upsert_user_overlay. (We can't rely on a re-sync to
        # revoke these — a disconnected user can never re-sync — so we flip them
        # here, at the moment access is lost.)
        from sqlalchemy import update as sql_update
        from app.models.user_data_source_overlay import UserDataSourceTable

        ds_ids = [str(ds.id) for ds in (connection.data_sources or [])]
        if ds_ids:
            await db.execute(
                sql_update(UserDataSourceTable)
                .where(
                    UserDataSourceTable.user_id == str(current_user.id),
                    UserDataSourceTable.data_source_id.in_(ds_ids),
                )
                .values(is_accessible=False, status="revoked")
            )
        await db.execute(
            sql_update(UserConnectionTable)
            .where(
                UserConnectionTable.user_id == str(current_user.id),
                UserConnectionTable.connection_id == str(connection.id),
            )
            .values(is_accessible=False, status="revoked")
        )

        await db.commit()
        return {"deleted": len(rows)}

    async def _user_visible_table_names(
        self,
        db: AsyncSession,
        connection_id: str,
        candidate_names: list[str],
    ) -> set[str]:
        """Of ``candidate_names``, which are still visible to at least one user?

        Used to protect user-contributed / user-granted tables from being pruned
        out of the shared catalog when the org identity cannot see them (per-user
        grants can be a superset of the service account's).

        Reads BOTH per-user overlays, because different connectors populate
        different ones: the connection-level ``user_connection_tables`` and the
        data-source-level ``user_data_source_tables`` (what
        ``get_user_data_source_schema`` writes for Fabric/Power BI and friends).
        """
        if not candidate_names:
            return set()
        from app.models.user_data_source_overlay import UserDataSourceTable
        from app.models.domain_connection import domain_connection

        visible: set[str] = set()

        # Chunked: `candidate_names` is every canonical table the org identity
        # just failed to see, which on a large source (or a permissions change
        # that hides thousands at once) would blow past the driver's
        # bind-parameter ceiling — SQLite's default is 999 — and turn a prune
        # check into a hard error. Same chunk size as the overlay sync.
        _CHUNK = 500

        ds_ids = (await db.execute(
            select(domain_connection.c.data_source_id).where(
                domain_connection.c.connection_id == connection_id
            )
        )).scalars().all()
        ds_id_strs = [str(x) for x in ds_ids]

        for i in range(0, len(candidate_names), _CHUNK):
            chunk = candidate_names[i:i + _CHUNK]

            rows = (await db.execute(
                select(UserConnectionTable.table_name).where(
                    UserConnectionTable.connection_id == connection_id,
                    UserConnectionTable.table_name.in_(chunk),
                    UserConnectionTable.is_accessible == True,  # noqa: E712
                    UserConnectionTable.deleted_at.is_(None),
                )
            )).scalars().all()
            visible.update(r for r in rows if r)

            if ds_id_strs:
                rows = (await db.execute(
                    select(UserDataSourceTable.table_name).where(
                        UserDataSourceTable.data_source_id.in_(ds_id_strs),
                        UserDataSourceTable.table_name.in_(chunk),
                        UserDataSourceTable.is_accessible == True,  # noqa: E712
                        UserDataSourceTable.deleted_at.is_(None),
                    )
                )).scalars().all()
                visible.update(r for r in rows if r)

        return visible

    async def _open_fulltext_sink(self, db: AsyncSession, client, connection_id: str):
        """A sink for the client's full-text sections, or None when the
        connection is not on the full-text tier (any index left over from an
        earlier setting is removed then)."""
        from sqlalchemy.ext.asyncio import async_sessionmaker

        from app.data_sources.clients._file_source_common import INDEX_FULLTEXT
        from app.data_sources.clients.base import _accepts_kwarg
        from app.services.file_index_store import FileIndexSink, FileIndexStore

        store = FileIndexStore(db)
        # Index writes get their own short transactions, never this refresh's
        # session: on SQLite a write held open here for the whole crawl would
        # block every progress update.
        factory = async_sessionmaker(db.bind, class_=AsyncSession, expire_on_commit=False)
        wants = (
            getattr(client, "index_mode", None) == INDEX_FULLTEXT
            and _accepts_kwarg(client.get_schemas, "section_sink")
        )
        if not wants:
            if hasattr(client, "index_mode") and await store.has_index(connection_id):
                async with factory() as own:
                    removed = await FileIndexStore(own).clear(connection_id)
                    await own.commit()
                logger.info(
                    "refresh_schema: connection %s is no longer on the full-text tier — "
                    "removed its index (%d files)", connection_id, removed,
                )
            return None
        prior = await store.prior_versions(connection_id)
        return FileIndexSink(asyncio.get_running_loop(), factory, connection_id, prior)

    async def _rename_user_overlays(self, db: AsyncSession, connection_id: str, renamed) -> None:
        """Carry table renames to the per-user visibility rows, which store the
        name too, so a user's schema shows the new name before their next sync.
        A user who already has a row under the new name keeps that one."""
        from sqlalchemy import exists, update
        from sqlalchemy.orm import aliased

        from app.models.user_connection_overlay import UserConnectionTable as UCT
        from app.models.user_data_source_overlay import UserDataSourceTable as UDT

        has_rows = (await db.execute(select(UCT.id).where(UCT.connection_id == connection_id).limit(1))).first() \
            or (await db.execute(select(UDT.id).where(UDT.connection_id == connection_id).limit(1))).first()
        if not has_rows:
            return
        other_uct, other_udt = aliased(UCT), aliased(UDT)
        for old, new in renamed:
            await db.execute(
                update(UCT)
                .where(
                    UCT.connection_id == connection_id,
                    UCT.table_name == old,
                    ~exists().where(
                        other_uct.connection_id == UCT.connection_id,
                        other_uct.user_id == UCT.user_id,
                        other_uct.table_name == new,
                    ),
                )
                .values(table_name=new)
                .execution_options(synchronize_session=False)
            )
            await db.execute(
                update(UDT)
                .where(
                    UDT.connection_id == connection_id,
                    UDT.table_name == old,
                    ~exists().where(
                        other_udt.data_source_id == UDT.data_source_id,
                        other_udt.user_id == UDT.user_id,
                        other_udt.connection_id == UDT.connection_id,
                        other_udt.table_name == new,
                    ),
                )
                .values(table_name=new)
                .execution_options(synchronize_session=False)
            )

    async def _active_tables_by_agent(self, db: AsyncSession, connection: Connection) -> dict:
        """``{agent_id: {table_name: columns}}`` for the tables each linked agent
        has active on this connection. Read-only; feeds the schema-change diff.
        (No try/except: a failed statement would poison the refresh transaction
        on Postgres anyway, so let it surface like any other refresh error.)"""
        import copy
        from app.models.datasource_table import DataSourceTable
        rows = (await db.execute(
            select(DataSourceTable.datasource_id, DataSourceTable.name, DataSourceTable.columns)
            .join(ConnectionTable, ConnectionTable.id == DataSourceTable.connection_table_id)
            .where(
                ConnectionTable.connection_id == str(connection.id),
                DataSourceTable.is_active == True,  # noqa: E712
            )
        )).all()
        out: dict = {}
        for ds_id, name, columns in rows:
            out.setdefault(str(ds_id), {})[name] = copy.deepcopy(list(columns or []))
        return out

    async def refresh_schema(self, db: AsyncSession, connection: Connection, current_user: User = None,
                             progress_callback=None, introspection: str = "full",
                             keep_fresh_tables: bool = True, diagnostics_hook=None, defer_file_conversion=False,
                             unit_sink=None, before_publish=None, event_sink=None) -> List[ConnectionTable]:
        """Publish a complete connection catalog and all linked agents atomically.

        Discovery does no catalog writes. Reconciliation and agent sync only
        flush; this method owns the single commit. Failure/cancellation rolls
        back even when the caller catches the exception and later commits.

        `unit_sink` (services/indexing_units.py) is handed to clients that read
        in units, so a tracked run's progress survives an interruption.
        `before_publish`, if given, is awaited right before the commit and may
        raise to abandon the publish — the indexing runner uses it to re-check
        that the run was not stopped from another worker.
        `event_sink(level, message)` receives what a client that retries or
        skips parts of the catalog did along the way, for the run's log.
        """
        self.last_synced_domains = 0
        self._catalog_discovery_complete = False
        self._catalog_authoritative = False
        notifications = []
        published = False
        try:
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(
                source="indexing",
                connection_id=getattr(connection, "id", None),
                org_id=getattr(connection, "organization_id", None),
                user_id=getattr(current_user, "id", None),
            ):
                # What each linked agent actively uses BEFORE discovery: a table
                # dropped upstream is pruned (with its agent rows) inside
                # _refresh_schema, so the per-agent sync below could otherwise
                # never report it as removed.
                prior_active = await self._active_tables_by_agent(db, connection)
                from app.services.new_table_policy import tables_off_by_agent
                prior_off = await tables_off_by_agent(db, str(connection.id))
                tables = await self._refresh_schema(
                    db, connection, current_user, progress_callback, introspection,
                    keep_fresh_tables, diagnostics_hook, **({"defer_file_conversion": True} if defer_file_conversion else {}),
                    **({"unit_sink": unit_sink} if unit_sink is not None else {}),
                    **({"event_sink": event_sink} if event_sink is not None else {}),
                )
            if self._catalog_discovery_complete:
                from app.models.data_source import DataSource
                from app.models.domain_connection import domain_connection
                from app.services.data_source_service import DataSourceService
                agents = (await db.execute(
                    select(DataSource).join(domain_connection,
                        domain_connection.c.data_source_id == DataSource.id).where(
                        domain_connection.c.connection_id == str(connection.id),
                        DataSource.deleted_at.is_(None),
                    ).order_by(DataSource.id)
                )).scalars().all()
                for agent in agents:
                    if progress_callback:
                        progress_callback("syncing_agents", None, None, None)
                    # Refresh preserves opt-in selections; onboarding selection
                    # must not be rerun across an existing agent catalog.
                    await DataSourceService().sync_domain_tables_from_connection(
                        db, agent, connection, max_auto_select=None,
                        commit=False, after_commit=notifications,
                        prior_active_tables=prior_active.get(str(agent.id)),
                        prior_inactive_names=prior_off.get(str(agent.id)),
                        activate_new_tables=self._catalog_authoritative,
                    )
                    self.last_synced_domains += 1
                if progress_callback:
                    progress_callback("saving", None, None, None)
                if before_publish is not None:
                    await before_publish()
                await db.commit()
                published = True
        except BaseException:
            self.last_refresh_fresh_tables = None
            self.last_synced_domains = 0
            await db.rollback()
            raise
        if not keep_fresh_tables:
            self.last_refresh_fresh_tables = None
        if published:
            try:
                await audit_service.log(
                    db=db, organization_id=str(connection.organization_id),
                    action="connection.schema_refreshed",
                    user_id=str(current_user.id) if current_user else None,
                    resource_type="connection", resource_id=str(connection.id),
                    details={"table_count": len(tables), **self._last_schema_refresh_counts},
                )
            except Exception:
                logger.debug("schema refresh audit failed", exc_info=True)
        for notify in notifications:
            await notify()
        return tables

    async def _refresh_schema(
        self,
        db: AsyncSession,
        connection: Connection,
        current_user: User = None,
        progress_callback=None,
        introspection: str = "full",
        keep_fresh_tables: bool = True,
        diagnostics_hook=None,
        defer_file_conversion=False,
        unit_sink=None,
        event_sink=None,
    ) -> List[ConnectionTable]:
        """Refresh schema and update ConnectionTable records.

        `progress_callback`, if supplied, is forwarded to the client's
        `aget_schemas` and invoked from inside its existing iteration loops.

        `keep_fresh_tables=False` skips the reuse stash described below. The
        background indexer never reads it, and holding the whole fetched
        catalog through saving, warming and agent sync is a large part of the
        run's memory peak on big catalogs.

        `diagnostics_hook`, if supplied, is awaited as
        `diagnostics_hook(stage, info)` once discovery returns ("discovered")
        and once the catalog is normalized, before any row is written
        ("saving"). The indexer records these on the run so a worker killed
        mid-save (e.g. out of memory) leaves a trace in the event log.

        `introspection` controls how much a catalog-crawling client re-reads:
          - "full" (default): every dataset is introspected — required for
            scheduled/background reindexing to pick up column-level drift.
          - "incremental": already-indexed tables are passed to the client as
            `prior_tables`, so it only introspects NEW datasets. Explicit
            reloads use full discovery; routine sign-in may reuse definitions.

        After a successful run, the freshly fetched schema list and the
        identity it was fetched with are stashed on the instance
        (`last_refresh_fresh_tables` / `last_refresh_identity_user_id`) so
        callers that need the same catalog again in the same request — e.g.
        the per-user overlay sync right after a manual Reload — can reuse it
        instead of re-crawling the source with the same credentials.
        """
        # Reset the reuse stash: it must only ever describe THIS run.
        self.last_refresh_fresh_tables = None
        self.last_refresh_identity_user_id = None
        # Recorded by resolve_credentials when the client is built below; reset
        # per call so a previous refresh on this service instance can never
        # decide whether THIS one is authoritative over the shared catalog.
        self.last_credential_identity = None
        try:
            logger.info(f"refresh_schema: Starting for connection {connection.id} (type={connection.type}, auth_policy={connection.auth_policy})")

            # Per-user-owned catalogs (OneDrive, personal Drive) have no
            # admin-side catalog — each user's catalog is fully independent,
            # not a filtered subset of an admin universe. Admin-time indexing
            # is meaningless; the user's catalog gets fetched on their first
            # sign-in via get_user_data_source_schema. Skip cleanly.
            from app.schemas.data_source_registry import get_entry, requires_no_credentials
            try:
                from app.schemas.data_source_registry import connection_catalog_ownership, has_shared_mail_index
                get_entry(connection.type)  # unknown type → ValueError, fall through
                # A mailbox connection with a search index is the exception:
                # its index holds one shared mailbox for everyone, so it is
                # built here like any shared catalog.
                if connection_catalog_ownership(connection) == "per_user" and not has_shared_mail_index(connection):
                    logger.info(
                        f"refresh_schema: connection {connection.id} has per-user catalog "
                        "ownership — admin-side indexing skipped; per-user catalogs are "
                        "fetched after each user signs in."
                    )
                    return []
            except ValueError:
                pass  # unknown type, fall through

            # For shared catalogs with user_required auth, indexing needs
            # credentials. Two sources can satisfy that:
            #   1. The current user's saved per-user credentials.
            #   2. The connection's saved admin/system credentials, which (per
            #      create_connection) drive the *initial* catalog — runtime
            #      queries still flow through each user's own creds at query time.
            #      For OBO connectors (e.g. ms_fabric) these admin creds are the
            #      service-principal client_id/secret; MsFabricClient falls back
            #      to ClientSecretCredential when no delegated token is present,
            #      so the SP seeds the shared catalog.
            # Only skip when neither is available (e.g. a delegated-only OBO setup
            # where the admin stored no creds and no user has signed in yet), so we
            # don't 403 out of resolve_credentials.
            #
            # Credential-less sources (SQLite/DuckDB/QVD — registry default auth
            # "none") are exempt from the skip: their catalog is indexed from
            # `config` (the DB path / file location), so they need no creds even
            # under user_required. Without this exemption a refresh of a
            # user_required SQLite domain would skip indexing and return zero
            # tables, since both `credentials` and per-user creds are empty.
            index_user = current_user
            if connection.auth_policy == "user_required":
                from app.models.user_connection_credentials import UserConnectionCredentials
                from sqlalchemy import select as _select

                has_creds = False
                if current_user is not None:
                    row = (await db.execute(
                        _select(UserConnectionCredentials).where(
                            UserConnectionCredentials.connection_id == str(connection.id),
                            UserConnectionCredentials.user_id == str(current_user.id),
                            UserConnectionCredentials.is_active == True,
                        ).limit(1)
                    )).scalars().first()
                    has_creds = row is not None

                has_system_creds = bool(connection.credentials)
                if not has_creds and not has_system_creds and not requires_no_credentials(connection.type):
                    logger.info(
                        f"refresh_schema: connection {connection.id} is user_required and "
                        "no user or admin credentials are available yet — skipping schema indexing."
                    )
                    return []

                from app.services.connection_identity import takes_no_login
                if not has_creds and (not requires_no_credentials(connection.type) or takes_no_login(connection)):
                    # Caller has no per-user token, but the connection has
                    # admin/system creds. Index the SHARED canonical catalog with
                    # the same identity the background indexer uses
                    # (current_user=None → system-creds fallback) instead of
                    # letting resolve_credentials 403 on "Connect required" —
                    # a manual Reload before first sign-in must behave like the
                    # create-time indexing it re-runs. A credential-less type
                    # with a stored secret stays with the caller: the resolver
                    # decides, as it always has for those types.
                    logger.info(
                        f"refresh_schema: connection {connection.id} — caller has no "
                        "per-user credentials; indexing with the connection's system creds."
                    )
                    index_user = None

            # Schema discovery reads the catalog only. A protected connection's
            # shared catalog is read with the organization's credentials and no
            # viewer; per-viewer column rules apply when the catalog is read.
            client = await self.construct_client(db, connection, index_user, catalog_only=True)
            if defer_file_conversion:
                client.defer_file_conversion = True
            self._mark_index_identity(client, connection)

            # Load the existing catalog up front: it powers BOTH the upsert diff
            # below AND incremental indexing — file-source clients whose
            # get_schemas accepts `prior_catalog` reuse stored keywords/hashes
            # for unchanged files instead of re-extracting every document
            # (base.aget_schemas only forwards the kwarg to clients that take it).
            connection_id_str = str(connection.id)
            # Introspected rows ONLY. BOW-managed custom tables (kind='bow')
            # must be invisible to this whole upsert/diff/delete pass: they have
            # no counterpart in the source catalog, so they would show up in the
            # `missing` set on every run and get deleted — silently destroying
            # every custom table on the next scheduled reindex.
            existing_q = await db.execute(
                select(ConnectionTable)
                .filter(
                    ConnectionTable.connection_id == connection_id_str,
                    ConnectionTable.kind == KIND_TABLE,
                )
            )
            existing_tables = {t.name: t for t in existing_q.scalars().all()}
            prior_catalog = {
                name: t.metadata_json for name, t in existing_tables.items()
                if t.metadata_json
            }

            prior_tables_arg = None
            if (introspection == "incremental" or connection.type == "powerbi") and existing_tables:
                prior_tables_arg = {
                    name: {
                        "columns": t.columns or [],
                        "pks": t.pks or [],
                        "fks": t.fks or [],
                        "metadata_json": t.metadata_json,
                    }
                    for name, t in existing_tables.items()
                }

            logger.info(f"refresh_schema: Client constructed successfully, calling get_schemas()...")
            # `prior_tables` is passed only when set AND accepted — test doubles
            # (and older client shims) override aget_schemas without it.
            from app.data_sources.clients.base import _accepts_kwarg
            _extra = {}
            if prior_tables_arg and _accepts_kwarg(client.aget_schemas, "prior_tables"):
                _extra["prior_tables"] = prior_tables_arg
            if introspection == "full" and _accepts_kwarg(client.aget_schemas, "force_refresh"):
                _extra["force_refresh"] = True
            # Full-text index tier: the client streams each file's sections to
            # a sink while it walks, committed in small batches on their own
            # sessions — an interrupted run keeps what it finished and the
            # next one resumes. Other tiers drop any index left from before.
            section_sink = await self._open_fulltext_sink(db, client, connection_id_str)
            if section_sink is not None:
                _extra["section_sink"] = section_sink
            if unit_sink is not None and _accepts_kwarg(client.aget_schemas, "unit_sink"):
                _extra["unit_sink"] = unit_sink
            if event_sink is not None and _accepts_kwarg(client.aget_schemas, "event_sink"):
                _extra["event_sink"] = event_sink
            # This session already read the catalog, so on Postgres it sits
            # idle inside a transaction for as long as discovery takes. The
            # server drops such a session after its idle-in-transaction limit
            # (5 minutes on the request engine), which failed the save of any
            # crawl longer than that. A trivial statement now and then keeps
            # it alive; nothing else touches `db` while discovery runs.
            keepalive = _SessionKeepalive(db)
            keepalive.start()
            try:
                fresh_tables = await client.aget_schemas(
                    progress_callback=progress_callback,
                    prior_catalog=prior_catalog,
                    **_extra,
                )
                if (
                    section_sink is not None and index_user is None
                    and not getattr(client, "catalog_identity_available", True)
                ):
                    # The connection's own identity may not open the indexed
                    # mailbox (delegated-only app). The index is still shared:
                    # build it with the sign-in of the person who asked for
                    # this run, who is checked by the mail server like anyone.
                    stand_in = await self._mail_index_stand_in(db, connection, current_user)
                    if stand_in is not None:
                        client = await self.construct_client(db, connection, stand_in, catalog_only=True)
                        self._mark_index_identity(client, connection)
                        fresh_tables = await client.aget_schemas(
                            progress_callback=progress_callback, section_sink=section_sink,
                        )
                        index_user = stand_in
            finally:
                await keepalive.stop()
                if section_sink is not None:
                    await section_sink.aflush()
            from app.data_sources.clients.discovery import require_complete_discovery
            fresh_tables = require_complete_discovery(client, fresh_tables)
            self.pending_file_conversions = defer_file_conversion and getattr(client, "pending_file_conversions", False)
            self.last_index_identity_missing = False
            if not getattr(client, "catalog_identity_available", True):
                # Told to the run's log by the indexer: nothing was read, and
                # nothing stored was touched.
                self.last_index_identity_missing = section_sink is not None
                return []
            # Parts of the catalog the client could not read on this run (a
            # BI app that was busy or mid-reload) and entry types it could not
            # read (routine discovery failed while the tables were read). Their
            # existing entries, and the agents' selection of them, are kept
            # below rather than pruned; everything else still refreshes.
            unread_prefixes = _unread_prefixes(client)
            prefix_sep = getattr(client, "unindexed_table_prefix_separator", "/") or "/"
            try:
                unread_types = frozenset(client.unindexed_entry_types() or ())
            except Exception:
                unread_types = frozenset()
            if unread_types:
                logger.warning(
                    "refresh_schema: connection %s could not read its %s entries on this run; "
                    "the existing ones are kept",
                    connection.id, ", ".join(sorted(unread_types)),
                )
            if unread_prefixes:
                logger.warning(
                    "refresh_schema: connection %s could not read %d part(s) of its catalog "
                    "on this run; their existing tables are kept: %s",
                    connection.id, len(unread_prefixes),
                    ", ".join(p.rstrip(prefix_sep) for p in unread_prefixes[:10]),
                )
            # Only needed to pass to the client; release them before saving.
            # `_extra` holds the same `prior_tables` dict (Power BI /
            # incremental), and it outlives this block, so clearing it is what
            # actually frees that copy before the save.
            _extra.clear()
            del prior_catalog, prior_tables_arg

            # Stash for same-request reuse (see docstring). Recorded even when
            # empty — an empty result is still this identity's live catalog.
            self._catalog_discovery_complete = True
            if keep_fresh_tables:
                self.last_refresh_fresh_tables = fresh_tables
            self.last_refresh_identity_user_id = str(index_user.id) if index_user is not None else None

            if diagnostics_hook is not None and fresh_tables:
                await diagnostics_hook("discovered", {
                    "tables": len(fresh_tables),
                    "columns": sum(len(_table_columns(t)) for t in fresh_tables),
                })

            # Did this crawl run as the ORG identity (connection service creds)
            # or as ONE user? `resolve_credentials` recorded it while building
            # the client above. A per-user crawl returns that identity's slice
            # of the catalog — bigger OR smaller than the org's — so it may only
            # ADD to the shared catalog, never rewrite or prune it.
            #
            # Strict check: only an explicit "system" resolve is authoritative.
            # If the identity is somehow unknown we bias to the union (add-only),
            # because wrongly pruning the shared catalog is destructive while
            # wrongly keeping a stale row is self-correcting on the next refresh.
            authoritative = getattr(self, "last_credential_identity", None) == "system"
            # A delegated-only source (OneNote — Microsoft retired app-only
            # access to it entirely) crawled without a signed-in user returns an
            # EMPTY catalog. That empty result means "no identity to ask with",
            # not "the source has no pages", so it must never prune: the rows in
            # the catalog were contributed by users who CAN see them, and a
            # scheduled reindex running as the system identity would otherwise
            # delete every one of them.
            if authoritative and not getattr(client, "catalog_identity_available", True):
                authoritative = False
                logger.info(
                    "refresh_schema: connection %s has no delegated identity to crawl "
                    "with (this source has no app-only mode) — result treated as "
                    "non-authoritative; nothing is pruned.",
                    connection.id,
                )
            self._catalog_authoritative = authoritative
            self.last_fulltext_stats = None
            if section_sink is not None:
                # Only a complete crawl as the connection's own identity may
                # remove index entries for files it did not see.
                # A mailbox index names its mailboxes: whoever can open one
                # sees all of it, so their complete crawl may prune too (the
                # client marks the run truncated when it saw only part).
                shared_scope = bool(getattr(client, "fulltext_scope_is_shared", False)) and getattr(
                    client, "catalog_identity_available", True)
                self.last_fulltext_stats = await section_sink.finish(prune=authoritative or shared_scope)
                run = getattr(client, "last_index_run", None)
                if isinstance(run, dict):
                    self.last_fulltext_stats.update({k: run[k] for k in ("seen", "failed") if k in run})
                logger.info(
                    "refresh_schema: full-text index for connection %s — %s",
                    connection.id, self.last_fulltext_stats,
                )
            if not authoritative:
                logger.info(
                    "refresh_schema: connection %s crawled with the CALLER's own "
                    "credentials — treating the result as a per-user view: new "
                    "tables are unioned into the shared catalog, existing rows "
                    "are left untouched and nothing is pruned.",
                    connection.id,
                )

            logger.info(f"refresh_schema: Got {len(fresh_tables) if fresh_tables else 0} tables from database")
            if fresh_tables and len(fresh_tables) > 0:
                logger.info(f"refresh_schema: First table name: {getattr(fresh_tables[0], 'name', 'N/A')}")

            # Discovery diagnostics: semantic models/tables that were listed but
            # could not be introspected (e.g. Power BI datasets with no Build
            # permission / RLS / DirectLake). Surface them on the indexing job
            # (stashed on this service instance, read by the indexing runner)
            # and in the logs, instead of letting them vanish without a trace.
            self.last_discovery_diagnostics = []
            try:
                _stats = client.index_stats() if hasattr(client, "index_stats") else {}
                unreadable = (_stats or {}).get("unreadable_datasets") or []
                if unreadable:
                    self.last_discovery_diagnostics = unreadable
                    def _describe(d):
                        scope = d.get('workspaceName') or d.get('workspaceId')
                        return (
                            f"{d.get('datasetName') or d.get('name')}"
                            f"{f' ({scope})' if scope else ''}: {d.get('reason')}"
                        )
                    _summary = "; ".join(_describe(d) for d in unreadable[:10])
                    logger.warning(
                        "refresh_schema: %d source(s) on connection %s were "
                        "not found or not readable and were not indexed: %s",
                        len(unreadable), connection.id, _summary,
                    )
            except Exception:
                # Diagnostics are best-effort — never fail a refresh over them.
                pass


            # Normalize incoming tables
            from app.schemas.datasource_table_schema import normalize_indexed_columns as normalize_columns

            def normalize_fks(fks):
                result = []
                for fk in fks or []:
                    if isinstance(fk, dict):
                        result.append(fk)
                    elif hasattr(fk, "model_dump"):
                        result.append(fk.model_dump())
                    elif hasattr(fk, "dict"):
                        result.append(fk.dict())
                    else:
                        result.append(fk)
                return result

            incoming = {}
            for i, t in enumerate(fresh_tables):
                # This and the upsert below run on the indexing loop with no
                # other await. Yield now and then so the heartbeat and progress
                # flushes keep running on a large catalog.
                if i % _SAVE_YIELD_EVERY == 0:
                    await asyncio.sleep(0)
                if isinstance(t, dict):
                    name = t.get("name")
                    payload = {
                        "columns": normalize_columns(t.get("columns", [])),
                        "pks": normalize_columns(t.get("pks", [])),
                        "fks": normalize_fks(t.get("fks", []) or []),
                        "metadata_json": t.get("metadata_json"),
                    }
                else:
                    name = getattr(t, "name", None)
                    payload = {
                        "columns": normalize_columns(getattr(t, "columns", [])),
                        "pks": normalize_columns(getattr(t, "pks", [])),
                        "fks": normalize_fks(getattr(t, "fks", []) or []),
                        "metadata_json": getattr(t, "metadata_json", None),
                    }
                # Clean here as well as at flush (app/models/text_sanitize.py):
                # the name is matched against the stored rows below, and a stored
                # name was cleaned when it was written, so matching on the raw
                # name would re-create the table on every refresh.
                name = sanitize_utf8(name) if isinstance(name, str) else name
                if not name:
                    logger.warning("refresh_schema: skipping a catalog entry with no name")
                    continue
                incoming[name] = sanitize_json_strings(payload)
            empty_discovery = fresh_tables if not fresh_tables else None

            # Normalized into `incoming`: drop the fetched objects so they can
            # be freed before the ORM objects are built (unless the reuse stash
            # above still holds them).
            fresh_tables = t = None

            if progress_callback is not None:
                # Discovery is done; upsert + commit report nothing of their
                # own, so mark the stage for the indexing log and UI.
                # None counts: keep discovery's done/total on the run.
                progress_callback("saving", None, None, None)
            if diagnostics_hook is not None:
                await diagnostics_hook("saving", {"tables": len(incoming)})

            # Discovery may be slow. Serialize only the catalog write phase,
            # then re-read: another identity may have indexed while we crawled.
            # Normalizing (above) needs neither, and runs first so the events
            # recorded so far are written before SQLite's writer lock is held.
            from app.services.catalog_refresh_service import lock_connection_catalog
            from app.services.powerbi_catalog_service import prepare_powerbi_catalog
            if connection.type == "powerbi":
                await prepare_powerbi_catalog(db, connection)
            else:
                await lock_connection_catalog(db, connection)
            existing_q = await db.execute(
                select(ConnectionTable).where(
                    ConnectionTable.connection_id == connection_id_str,
                    ConnectionTable.kind == KIND_TABLE,
                ).execution_options(populate_existing=True)
            )
            existing_tables = {t.name: t for t in existing_q.scalars().all()}
            from app.data_sources.clients.discovery import reject_unconfirmed_empty
            reject_unconfirmed_empty(empty_discovery,
                                     has_existing=not incoming and bool(existing_tables) and authoritative)

            # Existing tables were loaded before schema discovery (they also
            # feed `prior_catalog` for incremental file indexing).
            logger.info(f"refresh_schema: Found {len(existing_tables)} existing ConnectionTable records")

            from app.utils.powerbi_catalog import powerbi_identity, reconcile_powerbi_names
            incoming = reconcile_powerbi_names(incoming, existing_tables)
            by_identity = {
                powerbi_identity(t.metadata_json): t for t in existing_tables.values()
                if powerbi_identity(t.metadata_json) is not None
            }
            for name, payload in incoming.items():
                row = by_identity.get(powerbi_identity(payload.get("metadata_json")))
                if row is not None and row.name != name:
                    if authoritative:
                        existing_tables.pop(row.name, None)
                        row.name = name
                    existing_tables[name] = row

            # A client whose table naming follows its config (Snowflake: one
            # database names tables SCHEMA.TABLE, several name them
            # DATABASE.SCHEMA.TABLE) reports the name a table had in the other
            # style. Rename that row in place instead of creating a new one and
            # pruning the old: agents keep their selection, instructions and
            # history, which all point at the row, not the name.
            _aliases = getattr(client, "table_name_aliases", None)
            renamed: list[tuple[str, str]] = []
            if callable(_aliases):
                for name in list(incoming):
                    if name in existing_tables:
                        continue
                    try:
                        candidates = _aliases(name)
                    except Exception:
                        candidates = []
                    for alias in candidates if isinstance(candidates, (list, tuple)) else []:
                        row = existing_tables.get(alias)
                        if row is not None and alias not in incoming:
                            existing_tables.pop(alias)
                            row.name = name
                            existing_tables[name] = row
                            renamed.append((alias, name))
                            break
            if renamed:
                await self._rename_user_overlays(db, connection_id_str, renamed)

            # An unread part that already has tables keeps them, so its
            # error/empty placeholder row (named after the part itself) is not
            # added next to them.
            for prefix in unread_prefixes:
                placeholder = prefix.rstrip(prefix_sep)
                if placeholder in incoming and placeholder not in existing_tables and any(
                    n.startswith(prefix) for n in existing_tables
                ):
                    incoming.pop(placeholder, None)

            # Upsert tables
            created_count = 0
            updated_count = 0
            skipped_count = 0
            for i, (name, payload) in enumerate(incoming.items()):
                if i % _SAVE_YIELD_EVERY == 0:
                    await asyncio.sleep(0)
                if name in existing_tables:
                    if not authoritative:
                        # Per-user crawl: the shared row stays as the org
                        # identity last saw it. The caller's own column/table
                        # visibility is recorded in their overlay
                        # (user_connection_tables / user_data_source_tables),
                        # which is refreshed right after this by
                        # DataSourceService._reloaded_schema_for.
                        skipped_count += 1
                        continue
                    # Update existing
                    table = existing_tables[name]
                    table.columns = payload["columns"]
                    table.pks = payload["pks"]
                    table.fks = payload["fks"]
                    table.metadata_json = payload.get("metadata_json")
                    updated_count += 1
                else:
                    # Create new
                    table = ConnectionTable(
                        name=name,
                        connection_id=connection_id_str,
                        columns=payload["columns"],
                        pks=payload["pks"],
                        fks=payload["fks"],
                        metadata_json=payload.get("metadata_json"),
                        no_rows=0,
                    )
                    db.add(table)
                    created_count += 1

            logger.info(
                f"refresh_schema: Created {created_count}, updated {updated_count}, "
                f"left-untouched {skipped_count} ConnectionTable records"
            )

            # Prune tables that genuinely disappeared upstream.
            #
            # The canonical catalog is the UNION of every identity's view, so a
            # table is only "gone" when the ORG identity can no longer see it AND
            # no user's overlay still lists it. Two guards:
            #
            #   1. A per-user crawl never prunes. It only proves what THAT user
            #      can see; a restricted user reloading would otherwise delete
            #      everyone else's tables (and silently drop the agent's table
            #      selection with them).
            #   2. Even an org-identity crawl keeps rows that some user can still
            #      see. On sources where users may be granted MORE than the
            #      service account (per-user DB logins, delegated tokens), those
            #      rows were contributed by the users and are still queryable by
            #      them — pruning them would break their agents.
            #
            # A table that is truly dropped upstream vanishes from every identity's
            # view, so the next org-identity refresh (scheduled reindex or an
            # admin reload) removes it once the overlays stop listing it.
            deleted_count = 0
            if authoritative:
                missing = [
                    (name, tbl) for name, tbl in existing_tables.items()
                    if name not in incoming and not name.startswith(unread_prefixes)
                    and not (
                        unread_types
                        and isinstance(tbl.metadata_json, dict)
                        and tbl.metadata_json.get("type") in unread_types
                    )
                ]
                if missing:
                    user_visible_names = await self._user_visible_table_names(
                        db, connection_id_str, [name for name, _ in missing]
                    )
                    # A conversation's usage history goes with a dropped table,
                    # as the ORM cascade did before; a published dashboard's
                    # rows (report_id NULL) outlive it, their link cleared by
                    # the cascade, so a schema change still names the
                    # dashboards that read it (app/services/dashboard_usage.py).
                    dropping = [t.id for n, t in missing if n not in user_visible_names]
                    if dropping:
                        from sqlalchemy import select as _select
                        from app.models.datasource_table import DataSourceTable
                        from app.models.table_usage_event import TableUsageEvent
                        await db.execute(
                            delete(TableUsageEvent)
                            .where(TableUsageEvent.report_id.isnot(None),
                                   TableUsageEvent.datasource_table_id.in_(
                                       _select(DataSourceTable.id)
                                       .where(DataSourceTable.connection_table_id.in_(dropping))))
                            .execution_options(synchronize_session=False)
                        )
                    for existing_name, existing_table in missing:
                        if existing_name in user_visible_names:
                            continue
                        await db.delete(existing_table)
                        deleted_count += 1
                    retained = len(missing) - deleted_count
                    if retained > 0:
                        logger.info(
                            "refresh_schema: kept %d ConnectionTable record(s) not visible "
                            "to the org identity but still visible to at least one user "
                            "(per-user grants — shared catalog stays the union)",
                            retained,
                        )
            if deleted_count > 0:
                logger.info(f"refresh_schema: Deleted {deleted_count} ConnectionTable records for tables no longer in database")

            self._last_schema_refresh_counts = {"created": created_count, "updated": updated_count, "deleted": deleted_count}

            # Update last_synced_at
            # NOTE: our SQLAlchemy DateTime columns are stored as TIMESTAMP WITHOUT TIME ZONE,
            # so we must write naive UTC datetimes (asyncpg will error on tz-aware datetimes).
            connection.last_synced_at = datetime.utcnow()
            # A successful index clears any scheduled-reindex failure backoff so
            # the staleness gate alone governs the next auto-reload.
            connection.next_retry_at = None
            connection.last_reindex_error = None
            logger.info(f"refresh_schema: Committing {created_count} new tables to database...")
            await db.flush()

            # Return all tables
            result = await db.execute(
                select(ConnectionTable)
                .filter(ConnectionTable.connection_id == connection_id_str)
            )
            final_tables = result.scalars().all()
            logger.info(f"refresh_schema: Final query returned {len(final_tables)} ConnectionTable records")

            return final_tables

        except IndexingCancelled:
            # Cancellation is control flow, not a failure: let it reach the
            # indexing runner so the run is finalized as `cancelled` — wrapping
            # it in the generic 500 below would mark the run failed instead.
            raise
        except (HTTPException, AppError):
            # Deliberate API errors (e.g. resolve_credentials' 403 "Connect
            # required") must reach the client with their real status and
            # message — wrapping them in the generic 500 below hid the reason
            # the UI needed to show.
            raise
        except Exception as e:
            logger.error(f"Error refreshing schema for connection {connection.id}: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"Failed to refresh schema: {redact_error(e)}")

    async def construct_client(
        self,
        db: AsyncSession,
        connection: Connection,
        current_user: User = None,
        config_overrides: dict = None,
        credential_overrides: dict = None,
        *, policy_preview=None, catalog_only: bool = False, allow_anonymous_probe: bool = False,
        test_as_email: str = None, data_source_id: str = None,
    ):
        """Construct a database client for this connection.

        ``data_source_id``: the agent it is for (see resolve_credentials).

        ``test_as_email`` is for an admin's connection test only: on a connection
        that signs each member in by their own email, that one client signs in
        as this email instead of the caller's. It is never stored.

        ``catalog_only`` is for server paths that need connectivity and the
        catalog, never rows (connection tests, schema refresh, cache warm). On a
        connection with live access rules it binds a catalog reader on the saved
        organization credentials instead of a viewer; elsewhere it is a no-op.
        """
        logger.info(f"construct_client: Building client for connection {connection.id} (type={connection.type})")
        ClientClass = resolve_client_class(connection.type)
        logger.info(f"construct_client: Resolved ClientClass={ClientClass.__name__}")

        config = json.loads(connection.config) if isinstance(connection.config, str) else dict(connection.config or {})
        if getattr(connection, "active_company_policy", None) is not None and (config_overrides or credential_overrides):
            raise ValueError("Protected connections require saved credentials and destination")
        # Merge config overrides (non-empty values win)
        if config_overrides:
            # A blank gateway header value in the form means "the saved one".
            config_overrides = _gateway_headers_config(connection.type, config_overrides, config, seal=False)
            for k, v in config_overrides.items():
                if v is not None and v != "":
                    config[k] = v
        logger.info(f"construct_client: Config keys={list(config.keys()) if config else []}")

        from app.services.access_errors import CredentialsRequiredError
        from app.services.connection_identity import requires_personal_login
        try:
            from app.services.member_login_identity import member_email, resolve_member_email_credentials, test_identity
            if member_email(connection) and test_identity(test_as_email):
                creds = resolve_member_email_credentials(connection, current_user, test_as_email)
                self.last_credential_identity = "user"
            else:
                creds = await self.resolve_credentials(db, connection, current_user, data_source_id)
        except CredentialsRequiredError:
            # A management test before sign-in can still check the server's
            # Windows challenge. No mailbox or shared credentials are used.
            if not allow_anonymous_probe or not requires_personal_login(connection):
                raise
            creds = {}
        # Merge credential overrides (non-empty values win, blank keeps saved)
        if credential_overrides and not requires_personal_login(connection):
            creds = _merge_credential_changes(connection.type, creds, credential_overrides)
        if getattr(self, "last_credential_identity", "system") == "system":
            # The (possibly overridden) auth method decides which system
            # fields count: an edit form testing a switch of method sends the
            # new method's fields on top of the saved ones.
            from app.schemas.data_source_registry import credentials_for_auth_method
            creds = credentials_for_auth_method(connection.type, _config_auth_type(config), creds)
        logger.info(f"construct_client: Credentials resolved, keys={list(creds.keys()) if creds else []}")

        params = {**(config or {}), **(creds or {})}

        # Strip meta keys and oauth override keys (but keep auth_type — needed by custom_api/mcp clients)
        meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
        params = {k: v for k, v in params.items() if v is not None and k not in meta_keys and not k.startswith("oauth_")}

        # Narrow to constructor signature
        try:
            import inspect
            sig = inspect.signature(ClientClass.__init__)
            # If the constructor accepts **kwargs, it'll happily eat anything
            # we pass — narrowing would actively drop legitimate parameters.
            # OnedriveClient / SharepointClient are thin subclasses that just
            # do `__init__(self, **kwargs)` then forward to the parent; their
            # signature reports only `self` + `kwargs`, so the narrowing would
            # strip access_token and every other real arg.
            accepts_var_kwargs = any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if accepts_var_kwargs:
                allowed = params
            else:
                allowed = {k: v for k, v in params.items() if k in sig.parameters and k != "self"}
        except Exception:
            allowed = params

        logger.info(f"construct_client: Final param keys={list(allowed.keys())}")
        # Re-validate the effective destination (config + overrides) at use
        # time — every test, index, query and tool call builds through here.
        from app.core.egress import acheck_connection_params
        await acheck_connection_params(connection.type, params)
        from app.data_sources.clients._duckdb_lockdown import bind_organization
        client = bind_organization(ClientClass(**allowed), getattr(connection, "organization_id", None))
        from app.services.fabric_company_policy import bind_catalog_reader, bind_company_reader
        if catalog_only and policy_preview is None:
            bind_catalog_reader(connection, client)
        elif policy_preview is None:
            await bind_company_reader(db, connection, client, current_user)
        else:
            # Only the privileged draft-preview service supplies this server-resolved tuple.
            client._policy_audit_scope = (str(connection.id), str(connection.organization_id), str(current_user.id))
            client.bind_company_reader(*policy_preview)
        from app.data_sources.clients.connector_actions import ConnectorActionsMixin
        if isinstance(client, ConnectorActionsMixin):
            # Actions that act as a person refuse the connection's shared credentials.
            client.credential_identity = getattr(self, "last_credential_identity", "system")
        if connection.type in ("network_dir", "postgresql_multi"):
            client._bow_connection_id = str(connection.id)
        if connection.type in ("remote_ssh", "remote_smb"):
            client.pool_scope = f"{connection.organization_id}:{connection.id}:{getattr(current_user, 'id', 'system')}"
        await self._attach_connection_table_metadata(db, client, connection)
        return client

    async def _attach_connection_table_metadata(self, db: AsyncSession, client, connection) -> None:
        """Give the client the connection's indexed table metadata.

        Clients that address queries by opaque IDs (Power BI's dataset GUIDs)
        need it to resolve targets without re-crawling; the connection test also
        uses it to check query access against models the caller can reach
        item-level, which no workspace listing would reveal. Opt-in via
        `attach_table_metadata`; a no-op for every other client.
        """
        if not hasattr(client, "attach_table_metadata"):
            return
        try:
            from app.models.connection_table import ConnectionTable
            from app.models.datasource_table import DataSourceTable

            rows = (await db.execute(
                select(ConnectionTable.name, ConnectionTable.metadata_json).where(
                    ConnectionTable.connection_id == str(connection.id)
                )
            )).all()
            # The service-principal catalog can be EMPTY and the connection still
            # perfectly usable: an SP gets 401 on every RLS-protected model, so in
            # a fully RLS tenant it indexes nothing and ConnectionTable stays bare.
            # Models contributed by users' own discovery live on DataSourceTable
            # instead — include them so the connect test has something to probe
            # and does not reject a member who can genuinely query.
            # Do not touch ``connection.data_sources`` here: after credential
            # resolution/commits the relationship may be expired, and async
            # lazy-loading it raises MissingGreenlet. Read the junction table
            # explicitly through the active AsyncSession instead.
            ds_ids = [str(row[0]) for row in (await db.execute(
                select(domain_connection.c.data_source_id).where(
                    domain_connection.c.connection_id == str(connection.id)
                )
            )).all()]
            if ds_ids:
                rows += (await db.execute(
                    select(DataSourceTable.name, DataSourceTable.metadata_json).where(
                        DataSourceTable.datasource_id.in_(ds_ids),
                        DataSourceTable.connection_table_id.is_(None),
                    )
                )).all()
            client.attach_table_metadata(
                [{"name": name, "metadata_json": metadata_json} for name, metadata_json in rows]
            )
        except Exception:
            logger.debug("attach_connection_table_metadata failed", exc_info=True)

    async def resolve_credentials(
        self,
        db: AsyncSession,
        connection: Connection,
        current_user: User = None,
        data_source_id: str = None,
    ) -> dict:
        """Resolve credentials for a connection based on auth policy.

        ``data_source_id``: the agent this is for. The login the user saved on
        that agent then comes first, as it does when the agent runs.

        Side effect: records which identity class the returned credentials
        belong to in ``self.last_credential_identity`` — ``"system"`` (the
        connection's shared service credentials) or ``"user"`` (the caller's
        own delegated token / login / Kerberos principal).

        Callers that write ORG-SHARED state — above all the canonical
        ``ConnectionTable`` catalog — must treat only a ``"system"`` resolve as
        authoritative. A ``"user"`` resolve sees an identity-scoped SUBSET (or
        superset) of the catalog, so letting it rewrite shared rows makes one
        user's grants overwrite everybody's view.
        """
        self.last_credential_identity = "system"
        if connection.auth_policy == "system_only":
            return connection.decrypt_credentials()

        # user_required - need per-user credentials
        if not current_user:
            # System/indexing path (no user in context): fall back to the saved
            # admin/system credentials so the initial catalog can be built. This
            # only runs for admin-side operations (schema/tool indexing, warm-up)
            # that always pass current_user=None — per-user runtime queries pass a
            # real user and resolve their own credentials below.
            if connection.credentials:
                try:
                    return connection.decrypt_credentials() or {}
                except Exception:
                    pass
            from app.schemas.data_source_registry import (
                requires_no_credentials, user_auth_without_system_credentials,
            )
            if requires_no_credentials(connection.type):
                return {}
            if user_auth_without_system_credentials(connection.type):
                # No shared account by design: the client is built without an
                # identity, so Test connection can still check the server and
                # anything that needs to read mail is refused by the client.
                return {}
            from app.services.access_errors import CredentialsRequiredError

            raise CredentialsRequiredError("User credentials required")

        # --- Admin-mapped identity (member_mapped) ---
        # The connection's secret + identity fields taken from the member's
        # admin-set attributes. No stored per-user row is consulted (legacy
        # member-typed identities are ignored) and there is no owner/admin
        # fallback: a member without the attributes is blocked.
        from app.services.member_identity import member_mapped, resolve_member_credentials
        if member_mapped(connection):
            credentials = await resolve_member_credentials(db, connection, current_user)
            self.last_credential_identity = "user"
            return credentials

        # --- Identity from the member's own login (member_email) ---
        # The connection's secret + the caller's verified BOW login email. No
        # per-user row is consulted and there is no owner/admin fallback: the
        # connection has no shared identity to fall back to.
        from app.services.member_login_identity import member_email, resolve_member_email_credentials
        if member_email(connection):
            from app.services.member_login_identity import require_signed_in
            await require_signed_in(db, connection, current_user)
            credentials = resolve_member_email_credentials(connection, current_user)
            self.last_credential_identity = "user"
            return credentials

        from app.services.connection_identity import (
            supports_user_token,
            identity_pref_from_row,
            row_has_token,
            get_user_agent_login_row,
            get_user_conn_cred_row,
            can_use_system_credentials,
            is_admin_or_owner,
            member_row_credentials,
            QUERY_IDENTITY_SERVICE,
            management_requires_user_auth,
            requires_personal_login,
        )

        row = await get_user_conn_cred_row(db, connection, current_user)
        if requires_personal_login(connection) and not row_has_token(row):
            from app.services.access_errors import CredentialsRequiredError
            raise CredentialsRequiredError()

        # A login saved on an agent (another table than ``row``): the asked
        # agent's own, or any when the user has nothing on the connection.
        # Admins keep the system credentials for connection-level work.
        login = None
        if data_source_id or row is None:
            login = await get_user_agent_login_row(db, connection, current_user, data_source_id)
        if login is not None and (
            data_source_id
            or not await can_use_system_credentials(db, current_user, connection.organization_id)
        ):
            from app.schemas.data_source_registry import overlay_system_credentials
            self.last_credential_identity = "user"
            return overlay_system_credentials(
                connection, member_row_credentials(connection, login), login.auth_mode)

        # Delegated/OBO connections honor the admin query-identity toggle:
        #   - "service_account" (admin/owner only) → connection system creds
        #   - "self" (default) → the user's own token; NO silent SP fallback —
        #     if they have no token, block so the UI prompts Connect.
        if supports_user_token(connection):
            admin_or_owner = await is_admin_or_owner(db, connection, current_user)
            pref = identity_pref_from_row(row)

            if pref == QUERY_IDENTITY_SERVICE and admin_or_owner and not management_requires_user_auth(connection):
                return connection.decrypt_credentials() or {}

            if row_has_token(row):
                self.last_credential_identity = "user"
                if row.auth_mode == "oauth":
                    try:
                        from app.services.connection_oauth_service import maybe_refresh_oauth_credentials
                        return await maybe_refresh_oauth_credentials(db, connection, row)
                    except Exception as e:
                        logger.warning(f"OAuth token refresh check failed: {e}")
                        return row.decrypt_credentials()
                # A connection may offer BOTH a delegated sign-in and a manual
                # identity overlay (Documentum: OTDS sign-in or OTDS
                # impersonation). A non-OAuth row is such an overlay: merge it
                # over the system credentials so the connection's OAuth client
                # backs the user's identity instead of being dropped.
                from app.schemas.data_source_registry import overlay_system_credentials
                return overlay_system_credentials(connection, row.decrypt_credentials() or {}, row.auth_mode)

            if row is None:
                from app.services.obo_recovery_service import schedule_stored_login_recovery
                schedule_stored_login_recovery(str(current_user.id), connection)
            # Typed: a reader who has access and must sign in (the viewer
            # gate's "connect" state), not a refusal or a broken connection.
            from app.services.access_errors import CredentialsRequiredError

            # Only point at the service account when one can actually be used:
            # a per-user OAuth connection (e.g. Google Drive on an OAuth client)
            # stores no service identity, so the only way forward is Connect.
            service_hint = (
                "" if management_requires_user_auth(connection)
                else " or switch to the service account"
            )
            raise CredentialsRequiredError(
                "Connect required: this connection runs queries with your own "
                f"credentials. Connect your account{service_hint}."
            )

        # --- Kerberos SSO (per-user constrained delegation) ---
        # No stored secret is involved: the app impersonates the user's AD
        # principal via S4U at connect time, so a missing credential row is not
        # an error — the principal comes only from the verified directory object.
        kerberos_creds = self._kerberos_delegated_credentials(connection, current_user, row)
        if kerberos_creds is not None:
            import asyncio
            from app.ee.ldap.connection import LDAPConnectionManager
            from app.settings.config import settings
            identity = current_user.ldap_identity
            try:
                fresh = await asyncio.to_thread(LDAPConnectionManager(settings.bow_config.ldap).read_identity, identity["dn"])
                if any(fresh.get(k) != identity.get(k) for k in ("provider", "guid", "sid_hex", "principal")):
                    raise ValueError("Directory identity changed")
            except Exception:
                raise HTTPException(status_code=403, detail="Directory identity verification failed")
            self.last_credential_identity = "user"
            return kerberos_creds

        # --- Legacy path: non-delegated user_required connections (e.g. user/pass) ---
        if not row:
            # Admin fallback: only an org-level admin may use system creds. Owning
            # a data source grants nothing here: a non-admin owner connects with
            # their own login, like any member.
            if await can_use_system_credentials(db, current_user, connection.organization_id):
                if connection.credentials:
                    try:
                        return connection.decrypt_credentials() or {}
                    except Exception:
                        pass
                return {}

            raise HTTPException(
                status_code=403,
                detail="User credentials required for this connection"
            )

        # A stored per-user credential row: this resolve is the CALLER's identity.
        self.last_credential_identity = "user"

        # For OAuth credentials, check if token needs refresh
        if row.auth_mode == "oauth":
            try:
                from app.services.connection_oauth_service import maybe_refresh_oauth_credentials
                return await maybe_refresh_oauth_credentials(db, connection, row)
            except Exception as e:
                logger.warning(f"OAuth token refresh check failed: {e}")
                return row.decrypt_credentials()

        # Overlay variants (e.g. Qlik on-prem "identity") carry only the user's
        # identity fields — merge them over the connection's system credentials.
        from app.schemas.data_source_registry import overlay_system_credentials
        credentials = member_row_credentials(connection, row)
        return overlay_system_credentials(connection, credentials, row.auth_mode)

    @staticmethod
    def _kerberos_delegated_credentials(connection: Connection, user: User, row) -> Optional[dict]:
        """Per-user Kerberos SSO credentials, or None when it doesn't apply.

        Applies when the connection allows the ``kerberos_delegated`` user auth
        mode and the user hasn't connected with a different real auth mode. The
        returned dict feeds the MSSQL client's constrained-delegation path.
        """
        from app.services.connection_identity import (
            supports_user_kerberos_sso, resolve_kerberos_principal,
            KERBEROS_SSO_MODE, SERVICE_ACCOUNT_MARKER_MODE,
        )
        if not supports_user_kerberos_sso(connection):
            return None

        # The user connected with a different real auth mode (e.g. a personal
        # SQL login) — honor that instead of impersonation. A Kerberos marker
        # row or a bare service-account marker do NOT count as "different".
        if row is not None and row.auth_mode not in (KERBEROS_SSO_MODE, SERVICE_ACCOUNT_MARKER_MODE):
            return None

        marker = row if (row is not None and row.auth_mode == KERBEROS_SSO_MODE) else None
        principal = resolve_kerberos_principal(user, marker)
        if not principal:
            from app.errors import AppError, ErrorCode
            raise AppError.forbidden(
                ErrorCode.ACCESS_DENIED,
                "Kerberos SSO requires a verified directory identity. "
                "Sign in with your directory account.",
            )
        if (user.ldap_identity.get("organization_id") != str(connection.organization_id)):
            raise HTTPException(status_code=403, detail="Directory identity scope mismatch")
        return {"use_kerberos": True, "kerberos_impersonate": principal,
                "kerberos_expected_sid": user.ldap_identity["sid_hex"]}

    def _resolve_client_by_type(
        self,
        data_source_type: str,
        config: dict,
        credentials: dict,
    ):
        """Dynamically import and construct the client for a given type."""
        if not data_source_type:
            raise ValueError("Data source type is required")
            
        try:
            # Resolve via the registry so an explicit client_path wins over the
            # naming convention (e.g. servicenow -> ServiceNowClient, not
            # ServicenowClient).
            from app.schemas.data_source_registry import resolve_client_class
            ClientClass = resolve_client_class(data_source_type)

            client_params = (config or {}).copy()
            if credentials:
                client_params.update(credentials)

            # Strip meta keys, empty values, and oauth override keys (stored in credentials but not used by clients).
            # Keep auth_type — the tool-provider clients (custom_api/mcp) switch on
            # it (e.g. custom_api's per-user OAuth Bearer + its reachability test).
            # This mirrors construct_client, which also keeps auth_type; stripping
            # it here made the pre-save "Test Connection" build the client as
            # auth_type="none", so an oauth_app API root 404 looked like a failure.
            # Clients that don't accept auth_type drop it via the signature narrowing below.
            meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
            client_params = {k: v for k, v in client_params.items()
                             if v is not None and (v != "" or (data_source_type == "sharepoint_onprem" and k == "drive_name"))
                             and k not in meta_keys and not k.startswith("oauth_")}

            # Narrow to constructor signature — but skip narrowing when the
            # constructor accepts **kwargs. Thin subclasses like OnedriveClient /
            # SharepointClient / GraphMailClient are just `__init__(self, **kwargs)`
            # forwarding to the parent, so their signature reports only `self` +
            # `kwargs`; narrowing would strip tenant_id/client_id/client_secret and
            # every other real arg, making the pre-save "Test credentials" fail with
            # "No access_token and no service-principal credentials configured".
            # (Mirrors construct_client's accepts_var_kwargs guard.)
            try:
                import inspect
                sig = inspect.signature(ClientClass.__init__)
                accepts_var_kwargs = any(
                    p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                if not accepts_var_kwargs:
                    client_params = {k: v for k, v in client_params.items() if k in sig.parameters and k != "self"}
            except Exception:
                pass

            # Pre-save test / create / update validation: check the
            # destination before the client can connect anywhere.
            from app.core.egress import check_connection_params
            check_connection_params(data_source_type, {**(config or {}), **(credentials or {})})
            return ClientClass(**client_params)
        except (ImportError, AttributeError) as e:
            raise ValueError(f"Unable to load client for {data_source_type}: {str(e)}")

    async def _avalidate_schema_access(self, client) -> dict:
        """Validate that we can read schema metadata (async, offloads to thread)."""
        try:
            # File sources: count via a metadata-only listing instead of
            # get_schemas(), which would content-extract every document just to
            # be len()'d here. Bounded by VALIDATION_FILE_CAP — a test proves
            # access, it does not inventory the source. An empty-but-readable
            # directory is a valid file connection (files can arrive later), so
            # zero is a pass.
            file_count = await _acount_files_for_validation(
                client, limit=VALIDATION_FILE_CAP
            )
            if file_count is not None:
                return {
                    "success": True,
                    "table_count": file_count,
                    "table_count_approximate": file_count >= VALIDATION_FILE_CAP,
                }

            # Tabular sources that can count from a catalog view skip the full
            # column introspection — the test only needs the count.
            table_count = await _acount_tables_for_validation(client)
            unreadable = _unreadable_after_count(client) if table_count is not None else []
            if table_count is None:
                tables = None
                if hasattr(client, "aget_schemas"):
                    tables = await client.aget_schemas()
                elif hasattr(client, "get_tables"):
                    import asyncio
                    tables = await asyncio.to_thread(client.get_tables)

                if tables is None:
                    return {
                        "success": False,
                        "message": "Client does not support schema introspection",
                        "table_count": 0,
                    }

                table_count = len(tables) if tables else 0

            if table_count == 0 and await _ahybrid_has_files(client):
                # A hybrid source (QVD paths that matched only Qlik apps)
                # serves files and no tables yet: readable, so a pass.
                return {"success": True, "table_count": 0}
            if table_count == 0:
                return {
                    "success": False,
                    "message": "Connected but no tables found. Check schema name or permissions.",
                    "table_count": 0,
                }

            return {
                "success": True,
                "table_count": table_count,
                "unreadable": unreadable,
            }
        except Exception as e:
            return {
                "success": False,
                "message": f"Connected but cannot read schema: {str(e)}",
                "table_count": 0,
            }

    # ── MCP / Custom API tool management ──────────────────────────────

    @property
    def _TOOL_PROVIDER_TYPES(self) -> set[str]:
        from app.schemas.data_source_registry import tool_provider_types
        return tool_provider_types()

    @staticmethod
    def _mark_index_identity(client, connection) -> None:
        """Tell a mail client whether its own mailbox may go in the shared
        index: only when everyone reads through the connection's one account."""
        if hasattr(client, "index_own_mailbox"):
            client.index_own_mailbox = getattr(connection, "auth_policy", None) == "system_only"

    async def _mail_index_stand_in(self, db: AsyncSession, connection: Connection, current_user):
        """The user whose sign-in builds a mailbox index when the connection's
        own identity cannot open the mailbox, or None.

        The person who asked for the run, else whoever last asked for one. Only
        someone with a saved sign-in on this connection qualifies.
        """
        from app.models.connection_indexing import ConnectionIndexing
        from app.models.user import User
        from app.models.user_connection_credentials import UserConnectionCredentials
        from app.schemas.data_source_registry import has_shared_mail_index

        if not has_shared_mail_index(connection) or not self._is_per_user_identity_type(connection):
            return None
        candidates = [str(current_user.id)] if current_user is not None else []
        rows = (await db.execute(
            select(ConnectionIndexing.triggered_by_user_id)
            .where(
                ConnectionIndexing.connection_id == str(connection.id),
                ConnectionIndexing.triggered_by_user_id.isnot(None),
            )
            .order_by(ConnectionIndexing.created_at.desc())
            .limit(20)
        )).scalars().all()
        candidates += [str(r) for r in rows if r]
        for user_id in dict.fromkeys(candidates):
            has = (await db.execute(
                select(UserConnectionCredentials.id).where(
                    UserConnectionCredentials.connection_id == str(connection.id),
                    UserConnectionCredentials.user_id == user_id,
                    UserConnectionCredentials.is_active == True,  # noqa: E712
                ).limit(1)
            )).scalar_one_or_none()
            if has is not None:
                user = await db.get(User, user_id)
                if user is not None:
                    return user
        return None

    @staticmethod
    def _is_per_user_identity_type(connection) -> bool:
        from app.schemas.data_source_registry import catalog_ownership_for
        return catalog_ownership_for(connection.type, connection.config) == "per_user"

    @staticmethod
    def _is_per_user_catalog(connection_type: str, config=None) -> bool:
        """True for sources whose catalog is owned per-user (OneDrive, personal
        Drive). These have no admin-side catalog to index — each user's catalog
        is fetched after they sign in — so create/update skip background
        indexing for them. Unknown types default to False (treat as shared).
        """
        from app.schemas.data_source_registry import get_entry, catalog_ownership_for
        try:
            get_entry(connection_type)
        except ValueError:
            return False
        if catalog_ownership_for(connection_type, config) != "per_user":
            return False
        # A mailbox with a search index has a shared index to build.
        from app.schemas.data_source_registry import has_shared_mail_index_for
        return not has_shared_mail_index_for(connection_type, config)

    async def sync_native_actions(self, db: AsyncSession, connection: Connection) -> bool:
        """Make a built-in connector's write actions exist as tool rows.

        The actions are defined in code (``ConnectorAction``); this keeps the
        connection's ConnectionTool rows in step: a new action is added with
        its effect's safe default (off — write tools never start on), an
        existing row keeps the admin's settings while its description and
        schema follow the code, and an action the code no longer has is
        switched off and marked stale rather than deleted (agents' settings
        and history keep pointing at it). No network. Returns True on change.
        """
        from app.data_sources.clients.connector_actions import actions_for_type

        actions = actions_for_type(connection.type)
        if not actions:
            return False
        rows = (await db.execute(
            select(ConnectionTool).where(ConnectionTool.connection_id == str(connection.id))
        )).scalars().all()
        existing = {t.name: t for t in rows}
        changed = False
        for action in actions:
            spec = action.to_tool()
            row = existing.pop(action.name, None)
            if row is None:
                enabled, policy = action.defaults()
                insert = _dialect_insert(db)
                await db.execute(insert(ConnectionTool).values(
                    id=str(uuid.uuid4()), connection_id=str(connection.id), name=action.name,
                    description=action.description, input_schema=action.input_schema,
                    is_enabled=enabled, policy=policy, policy_locked=False,
                    effect=action.effect, source="native", metadata_json=spec["metadata"],
                ).on_conflict_do_nothing(index_elements=["connection_id", "name"]))
                changed = True
                continue
            if (row.description != action.description or row.input_schema != action.input_schema
                    or row.effect != action.effect or row.source != "native"
                    or row.metadata_json != spec["metadata"]):
                row.description = action.description
                row.input_schema = action.input_schema
                row.effect = action.effect
                row.source = "native"
                row.metadata_json = spec["metadata"]
                changed = True
        for row in existing.values():
            if row.source == "native" and not (row.metadata_json or {}).get("stale"):
                row.is_enabled = False
                row.metadata_json = {**(row.metadata_json or {}), "stale": True}
                changed = True
        if changed:
            await db.commit()
        return changed

    async def refresh_tools(
        self,
        db: AsyncSession,
        connection: Connection,
        current_user: User = None,
    ) -> List[ConnectionTool]:
        """
        Refresh tools for an MCP or Custom API connection.
        Parallel to refresh_schema() but for tool discovery.
        """
        if connection.type not in self._TOOL_PROVIDER_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Connection type '{connection.type}' does not support tool discovery",
            )

        # Built-in tool providers (GitLab) define their tools in code: keep the
        # rows in step with it — no network, no sign-in needed — so an admin
        # can set policies before anyone connects, and reads work at once.
        from app.data_sources.clients.connector_actions import NATIVE_TOOL_PROVIDER_TYPES
        if connection.type in NATIVE_TOOL_PROVIDER_TYPES:
            self.last_tools_awaiting_sign_in = False
            await self.sync_native_actions(db, connection)
            connection.last_synced_at = datetime.utcnow()
            await db.commit()
            return (await db.execute(
                select(ConnectionTool).filter(ConnectionTool.connection_id == str(connection.id))
            )).scalars().all()

        # No user in context and nothing to authenticate with: a per-user OAuth
        # connector (DCR / admin OAuth app) stores an OAuth client, not a token,
        # so construct_client would build a client with no Authorization header
        # and the provider would answer 401 — every time, forever. Tools are
        # discovered when a user signs in; skip cleanly instead of failing.
        from app.services.connection_identity import catalog_requires_user_sign_in

        if current_user is None and catalog_requires_user_sign_in(connection):
            logger.info(
                f"refresh_tools: connection {connection.id} authenticates per user and has no "
                "system credentials — skipping tool discovery until a user signs in."
            )
            self.last_tools_awaiting_sign_in = True
            return []
        self.last_tools_awaiting_sign_in = False

        refreshed_id = str(connection.id)
        try:
            logger.info(f"refresh_tools: Starting for connection {connection.id} (type={connection.type})")
            client = await self.construct_client(db, connection, current_user)
            fresh_tools = await client.alist_tools()
            from app.data_sources.clients.discovery import require_complete_discovery
            fresh_tools = require_complete_discovery(client, fresh_tools)

            logger.info(f"refresh_tools: Got {len(fresh_tools) if fresh_tools else 0} tools from provider")

            if not fresh_tools:
                logger.info(f"refresh_tools: No tools returned from provider")

            # Build incoming dict keyed by name
            incoming = {}
            for t in fresh_tools:
                name = t.get("name") if isinstance(t, dict) else getattr(t, "name", None)
                if not name:
                    logger.warning(f"refresh_tools: skipping a tool with no name for connection {connection.id}")
                    continue
                incoming[name] = {
                    "description": t.get("description", ""),
                    "input_schema": t.get("input_schema"),
                    "output_schema": t.get("output_schema"),
                    # Provider-specific extras (e.g. custom_api's HTTP
                    # method/path) — persisted so the UI can show what the
                    # tool actually calls.
                    "metadata": t.get("metadata") if isinstance(t, dict) else None,
                    # Providers can hint the policy a newly-discovered tool
                    # should default to (e.g. custom_api write endpoints → "ask"
                    # so a post/delete requires confirmation). Absent → "allow".
                    "default_policy": t.get("default_policy") if isinstance(t, dict) else None,
                    # An explicitly-authored policy. A custom_api endpoint's
                    # (confirm: true/false) writes through when it changed
                    # (see _AUTHORED_POLICY); other providers' on every refresh.
                    "explicit_policy": t.get("explicit_policy") if isinstance(t, dict) else None,
                }

            from app.services.catalog_refresh_service import lock_connection_catalog
            await lock_connection_catalog(db, connection)

            # Get existing tools
            connection_id_str = str(connection.id)
            existing_q = await db.execute(
                select(ConnectionTool)
                .filter(ConnectionTool.connection_id == connection_id_str)
            )
            existing_tools = {t.name: t for t in existing_q.scalars().all()}
            from app.data_sources.clients.discovery import reject_unconfirmed_empty
            # Only nameless entries is not a confirmed empty catalog: never prune on it.
            reject_unconfirmed_empty(fresh_tools if incoming or not fresh_tools else [],
                                     has_existing=bool(existing_tools))
            logger.info(f"refresh_tools: Found {len(existing_tools)} existing ConnectionTool records")

            # A renamed custom API tool keeps its row, and with it every
            # agent's and person's rules, which hang off the row's id. As a
            # removal plus an addition it would come back on, with defaults.
            if connection.type == "custom_api":
                for payload in incoming.values():
                    payload["metadata"] = {**(payload["metadata"] or {}), _AUTHORED_POLICY: payload["explicit_policy"]}
                for old_name, new_name in _renamed_custom_api_tools(existing_tools, incoming).items():
                    tool = existing_tools.pop(old_name)
                    tool.name = new_name
                    existing_tools[new_name] = tool
                    await db.execute(update(UserConnectionTool).where(
                        UserConnectionTool.connection_tool_id == str(tool.id)).values(tool_name=new_name))

            # Upsert tools
            created_count = 0
            updated_count = 0
            new_tools = []
            for name, payload in incoming.items():
                if name in existing_tools:
                    tool = existing_tools[name]
                    tool.description = payload["description"]
                    tool.input_schema = payload["input_schema"]
                    tool.output_schema = payload["output_schema"]
                    unchanged = connection.type == "custom_api" and payload["explicit_policy"] == (
                        tool.metadata_json or {}).get(_AUTHORED_POLICY, payload["explicit_policy"])
                    if payload.get("metadata") is not None:
                        tool.metadata_json = payload["metadata"]
                    if payload.get("explicit_policy") and not unchanged:
                        tool.policy = payload["explicit_policy"]
                    tool.effect = effect_from_hints(payload.get("metadata")) or tool.effect
                    tool.source = _tool_source(connection.type)
                    updated_count += 1
                else:
                    new_tools.append(dict(
                        name=name,
                        connection_id=connection_id_str,
                        description=payload["description"],
                        input_schema=payload["input_schema"],
                        output_schema=payload["output_schema"],
                        metadata_json=payload.get("metadata"),
                        is_enabled=True,
                        # An explicitly-authored policy wins; then a provider-
                        # supplied default (write endpoints → "ask"); otherwise
                        # allow. Auto-policied tools keep whatever an admin
                        # sets later (only new rows are seeded).
                        policy=payload.get("explicit_policy") or payload.get("default_policy") or "allow",
                        effect=effect_from_hints(payload.get("metadata")),
                        source=_tool_source(connection.type),
                    ))
                    created_count += 1

            # Two discoveries of one connection can overlap: agent create runs
            # one in the request and one in background indexing, and a manual
            # refresh can meet a scheduled reindex. Both see a new tool as
            # missing, so a plain INSERT made the later one fail on
            # uq_connection_tool_name. The first to land wins; the rows match.
            if new_tools:
                insert = _dialect_insert(db)
                for values in new_tools:
                    await db.execute(
                        insert(ConnectionTool).values(**values)
                        .on_conflict_do_nothing(index_elements=["connection_id", "name"])
                    )

            # Completeness was established before any writes. A successful
            # empty list is a genuine empty catalog; partial discovery raises.
            deleted_count = 0
            stale = [t for n, t in existing_tools.items() if n not in incoming]
            if stale:
                stale_ids = [str(t.id) for t in stale]
                await db.execute(delete(UserConnectionTool).where(
                    UserConnectionTool.connection_tool_id.in_(stale_ids)))
                await db.execute(delete(ConnectionTool).where(ConnectionTool.id.in_(stale_ids)))
                for t in stale:
                    db.expunge(t)
                deleted_count = len(stale_ids)
            if deleted_count > 0:
                logger.info(f"refresh_tools: Deleted {deleted_count} ConnectionTool records for tools no longer available")

            connection.last_synced_at = datetime.utcnow()
            await db.commit()
            logger.info(f"refresh_tools: Created {created_count}, updated {updated_count}, deleted {deleted_count}")

            # Return all tools
            result = await db.execute(
                select(ConnectionTool)
                .filter(ConnectionTool.connection_id == connection_id_str)
            )
            final_tools = result.scalars().all()

            # Audit log
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(connection.organization_id),
                    action="connection.tools_refreshed",
                    user_id=str(current_user.id) if current_user else None,
                    resource_type="connection",
                    resource_id=str(connection.id),
                    details={
                        "tool_count": len(final_tools),
                        "created": created_count,
                        "updated": updated_count,
                        "deleted": deleted_count,
                    },
                )
            except Exception:
                pass

            return final_tools

        except (HTTPException, AppError, IndexingCancelled, asyncio.CancelledError):
            await db.rollback()
            raise
        except Exception as e:
            await db.rollback()
            # `connection` expired with the rollback: reading connection.id here
            # loads it outside a greenlet, and that error replaced the real one
            # (a bare 500 for a server that simply did not answer).
            logger.error(f"Error refreshing tools for connection {refreshed_id}: {e}", exc_info=True)
            raise HTTPException(
                status_code=502,
                detail=f"Could not get the tools from the server: {redact_error(e)}. The tools saved earlier were kept.",
            )

    async def get_connection_tools(
        self,
        db: AsyncSession,
        connection_id: str,
    ) -> List[ConnectionTool]:
        """Get all tools for a connection (built-in actions synced first)."""
        connection = await db.get(Connection, str(connection_id))
        if connection is not None:
            await self.sync_native_actions(db, connection)
        result = await db.execute(
            select(ConnectionTool)
            .filter(ConnectionTool.connection_id == connection_id)
            .order_by(ConnectionTool.name)
        )
        return result.scalars().all()

    async def update_connection_tool(
        self,
        db: AsyncSession,
        tool_id: str,
        is_enabled: bool = None,
        policy: str = None,
        connection_id: Optional[str] = None,
        policy_locked: Optional[bool] = None,
    ) -> ConnectionTool:
        """Update a single tool's enabled state or policy.

        ``connection_id`` scopes the lookup to that connection's tools — the
        route authorizes the connection in the URL, so a tool from any other
        connection must read as not found."""
        stmt = select(ConnectionTool).filter(ConnectionTool.id == tool_id)
        if connection_id is not None:
            stmt = stmt.filter(ConnectionTool.connection_id == str(connection_id))
        result = await db.execute(stmt)
        tool = result.scalar_one_or_none()
        if not tool:
            raise HTTPException(status_code=404, detail="Tool not found")

        if is_enabled is not None:
            tool.is_enabled = is_enabled
        if policy is not None:
            from app.services.tool_policy_service import normalize_tool_policy, VALID_TOOL_POLICIES
            normalized = normalize_tool_policy(policy, default=None)
            if normalized is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"policy must be one of {sorted(VALID_TOOL_POLICIES)}",
                )
            from app.services.tool_policy_service import policy_not_allowed_for
            reason = policy_not_allowed_for(tool, normalized)
            if reason:
                raise HTTPException(status_code=400, detail=reason)
            tool.policy = normalized
        if policy_locked is not None:
            tool.policy_locked = bool(policy_locked)
        if is_enabled is not None:
            await self._refresh_action_scopes(db, str(tool.connection_id))

        await db.commit()
        await db.refresh(tool)
        return tool

    async def batch_update_tools(
        self,
        db: AsyncSession,
        tool_ids: List[str],
        is_enabled: bool,
        connection_id: Optional[str] = None,
    ) -> List[ConnectionTool]:
        """Batch enable/disable tools.

        ``connection_id`` scopes the update to that connection: if any id is
        not one of its tools, nothing is changed (404)."""
        stmt = select(ConnectionTool).filter(ConnectionTool.id.in_(tool_ids))
        if connection_id is not None:
            stmt = stmt.filter(ConnectionTool.connection_id == str(connection_id))
        result = await db.execute(stmt)
        tools = result.scalars().all()
        if connection_id is not None and len({str(t.id) for t in tools}) != len(set(tool_ids or [])):
            raise HTTPException(status_code=404, detail="Tool not found")
        for tool in tools:
            tool.is_enabled = is_enabled
        if tools:
            await self._refresh_action_scopes(db, str(tools[0].connection_id))
        await db.commit()
        return tools

    async def _refresh_action_scopes(self, db: AsyncSession, connection_id: str) -> None:
        """Record on the connection which extra sign-in scopes its enabled
        write actions need (``config.action_scopes``).

        The Microsoft sign-in, its callback and token refresh all read this
        (``get_oauth_params``), so turning on send_email makes the next sign-in
        ask for Mail.Send, and a refresh never silently drops a granted scope.
        Turning a tool off removes its scope from the next sign-in; the tool is
        blocked by its row either way. Caller commits.
        """
        from app.data_sources.clients.connector_actions import NATIVE_ACTION_TYPES, actions_for_type

        connection = await db.get(Connection, str(connection_id))
        if connection is None or connection.type not in NATIVE_ACTION_TYPES:
            return
        enabled = {t.name for t in (await db.execute(
            select(ConnectionTool).where(ConnectionTool.connection_id == str(connection_id),
                                         ConnectionTool.is_enabled.is_(True))
        )).scalars().all()}
        scopes = sorted({alts[0] for a in actions_for_type(connection.type) if a.name in enabled
                         for alts in a.required_scopes})
        cfg = connection.config
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except Exception:
                cfg = {}
        cfg = dict(cfg or {})
        if cfg.get("action_scopes", []) == scopes:
            return
        if scopes:
            cfg["action_scopes"] = scopes
        else:
            cfg.pop("action_scopes", None)
        connection.config = json.dumps(cfg) if isinstance(connection.config, str) else cfg


def _tool_source(conn_type: Optional[str]) -> Optional[str]:
    if conn_type in ("remote_ssh", "remote_smb"):
        return "remote"
    return conn_type if conn_type in ("mcp", "custom_api") else None


def effect_from_hints(metadata):
    from app.data_sources.clients.connector_actions import effect_from_hints as _f
    return _f(metadata)
