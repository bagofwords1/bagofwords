from __future__ import annotations
from app.data_sources.client_parameters import merge_client_credentials, filter_client_parameters

from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

from app.models.connection import RUNTIME_CONFIG_KEYS
from app.models.user import User
from app.models.data_source import DataSource
from app.models.user_data_source_credentials import UserDataSourceCredentials
from app.errors.redact import credentials_error_detail, redact_error
from app.schemas.user_data_source_credentials_schema import (
    UserDataSourceCredentialsCreate,
    UserDataSourceCredentialsUpdate,
    UserDataSourceCredentialsSchema,
)
from app.schemas.data_source_registry import get_entry
from fastapi import HTTPException
from app.schemas.data_source_schema import DataSourceUserStatus
from app.schemas.data_source_registry import resolve_client_class
import json


class UserDataSourceCredentialsService:
    def _get_connection_info(self, data_source: DataSource) -> tuple:
        """
        Get connection info (type, config, auth_policy, allowed_user_auth_modes) from the first connection.
        Returns (type, config, auth_policy, allowed_user_auth_modes, connection) tuple.
        """
        conn = data_source.connections[0] if data_source.connections else None
        if not conn:
            return (None, {}, "system_only", None, None)
        
        config = conn.config
        if isinstance(config, str):
            config = json.loads(config)
        
        return (
            conn.type,
            config or {},
            conn.auth_policy or "system_only",
            conn.allowed_user_auth_modes,
            conn
        )

    @staticmethod
    def _user_auth_variant(ds_type: str, allowed_user_auth_modes, auth_mode: str):
        """Resolve the registry variant for a per-user ``auth_mode`` and enforce
        the connection's ``allowed_user_auth_modes`` policy.

        Shared by every my-credentials path (save, patch, test) so none of them
        can accept a mode the admin did not allow. Raises 400 otherwise.
        """
        entry = get_entry(ds_type)
        variant = (entry.credentials_auth.by_auth or {}).get(auth_mode)
        if not variant or ("user" not in (variant.scopes or [])):
            raise HTTPException(status_code=400, detail="Authentication mode is not allowed for user credentials")
        allowed = allowed_user_auth_modes or []
        if allowed and auth_mode not in allowed:
            raise HTTPException(status_code=400, detail="Authentication mode not permitted by data source policy")
        return variant

    @staticmethod
    def _require_kerberos_sso(delegated_credentials) -> None:
        """Kerberos SSO is something the connection offers, not something a
        member can opt into: without it there is no identity to delegate, and
        saving the mode would leave a credential row that resolves to nothing."""
        if not delegated_credentials:
            raise HTTPException(status_code=400, detail="Kerberos SSO is not enabled for this connection")

    def _storable_member_credentials(self, ds_type, connection, user, auth_mode, validated, raw) -> dict:
        """What an edit may store, by the same rules as a first save: for the
        Kerberos-capable connectors only the chosen method's own fields (an
        edit must not be a way to add `kerberos_impersonate`), and for
        Kerberos SSO the server-derived identity, never the member's payload."""
        if auth_mode == "kerberos_delegated":
            from app.services.connection_service import ConnectionService
            derived = ConnectionService._kerberos_delegated_credentials(connection, user, None)
            self._require_kerberos_sso(derived)
            return derived
        if (ds_type or "").lower() in ("mssql", "neo4j", "trino", "starburst"):
            return validated.model_dump()
        return raw or {}

    async def get_primary_active_row(self, db: AsyncSession, data_source: DataSource, user: User) -> Optional[UserDataSourceCredentials]:
        stmt = (
            select(UserDataSourceCredentials)
            .where(
                UserDataSourceCredentials.data_source_id == data_source.id,
                UserDataSourceCredentials.user_id == user.id,
                UserDataSourceCredentials.is_active == True,
            )
            .order_by(UserDataSourceCredentials.is_primary.desc(), UserDataSourceCredentials.updated_at.desc())
        )
        return (await db.execute(stmt)).scalars().first()

    async def get_my_credentials(self, db: AsyncSession, data_source: DataSource, user: User) -> Optional[UserDataSourceCredentialsSchema]:
        row = await self.get_primary_active_row(db, data_source, user)
        return UserDataSourceCredentialsSchema.from_orm(row) if row else None

    async def build_user_status(self, db: AsyncSession, data_source: DataSource, user: User, live_test: bool = False) -> DataSourceUserStatus:
        import logging
        logger = logging.getLogger(__name__)
        
        # Get connection info from the first connection
        ds_type, config, auth_policy, allowed_user_auth_modes, connection = self._get_connection_info(data_source)
        
        # Helper to get cached status from connection
        def get_cached_status():
            if connection and connection.last_connection_status:
                return connection.last_connection_status
            return "unknown"
        
        def get_last_checked_at():
            if connection and connection.last_connection_checked_at:
                return connection.last_connection_checked_at
            return None
        
        # For system-only data sources, report system connection status
        if auth_policy != "user_required":
            conn_status = "unknown"
            last_checked = None
            if live_test:
                try:
                    from app.services.connection_service import ConnectionService
                    client = await ConnectionService().construct_client(db, connection, user)
                    ok = await client.atest_connection()
                    success = bool(ok.get("success")) if isinstance(ok, dict) else bool(ok)
                    conn_status = "success" if success else "not_connected"
                    logger.info(f"Connection test for {data_source.name}: {conn_status} (result={ok})")
                except Exception as e:
                    logger.error(f"Connection test failed for {data_source.name}: {e}")
                    conn_status = "not_connected"
            else:
                # Use cached status from connection
                conn_status = get_cached_status()
                last_checked = get_last_checked_at()
            return DataSourceUserStatus(
                has_user_credentials=False, 
                connection=conn_status, 
                effective_auth="system",
                last_checked_at=last_checked
            )

        from app.services.connection_identity import requires_personal_login
        if connection is not None and requires_personal_login(connection):
            return await self.build_user_status_for_connection(db, connection, user)

        # Admin-mapped identity: see build_user_status_for_connection.
        if connection is not None:
            from app.services.member_identity import member_mapped, build_member_mapped_status
            if member_mapped(connection):
                return await build_member_mapped_status(db, connection, user, get_last_checked_at())
            from app.services.member_login_identity import member_email, build_member_email_status
            if member_email(connection):
                return await build_member_email_status(db, connection, user, get_last_checked_at())

        # Delegated/OBO connections: status follows the admin query-identity toggle.
        if connection is not None:
            from app.services.connection_identity import supports_user_token, build_token_identity_status
            if supports_user_token(connection):
                return await build_token_identity_status(
                    db, connection, user, get_cached_status(), get_last_checked_at()
                )

        row = await self.get_primary_active_row(db, data_source, user)
        if not row:
            # Admin fallback possible; an admin can use system creds or empty creds (e.g., SQLite).
            # Owning the data source grants nothing: this must match resolve_credentials.
            from app.services.connection_identity import can_use_system_credentials
            # An admin can use the connection even without stored credentials (e.g., SQLite)
            if await can_use_system_credentials(db, user, getattr(data_source, "organization_id", "")):
                conn = "unknown"
                last_checked = None
                if live_test:
                    try:
                        # Attempt live test using system credentials
                        from app.services.connection_service import ConnectionService
                        # THIS connection, not the data source's first one: a
                        # multi-connection agent was reporting connection A's
                        # reachability as connection B's status.
                        client = await ConnectionService().construct_client(db, connection, user)
                        ok = await client.atest_connection()
                        success = bool(ok.get("success")) if isinstance(ok, dict) else bool(ok)
                        conn = "success" if success else "not_connected"
                    except Exception:
                        conn = "not_connected"
                else:
                    # Use cached status
                    conn = get_cached_status()
                    last_checked = get_last_checked_at()
                return DataSourceUserStatus(
                    has_user_credentials=False, 
                    connection=conn, 
                    effective_auth="system", 
                    uses_fallback=True,
                    last_checked_at=last_checked
                )
            return DataSourceUserStatus(has_user_credentials=False, connection="offline", effective_auth="none")

        conn = "unknown"
        last_checked = None
        if live_test:
            try:
                # Local import to avoid circular
                from app.services.connection_service import ConnectionService
                client = await ConnectionService().construct_client(db, connection, user)
                ok = await client.atest_connection()
                success = bool(ok.get("success")) if isinstance(ok, dict) else bool(ok)
                conn = "success" if success else "not_connected"
            except Exception:
                conn = "not_connected"
        else:
            # Use cached status
            conn = get_cached_status()
            last_checked = get_last_checked_at()

        return DataSourceUserStatus(
            has_user_credentials=True,
            auth_mode=row.auth_mode,
            is_primary=row.is_primary,
            last_used_at=row.last_used_at,
            expires_at=row.expires_at,
            connection=conn,
            effective_auth="user",
            uses_fallback=False,
            credentials_id=str(getattr(row, "id", "")) if getattr(row, "id", None) else None,
            last_checked_at=last_checked,
        )

    async def build_user_status_for_connection(
        self,
        db: AsyncSession,
        connection,  # Connection model
        user: User,
        data_source: DataSource = None,
        live_test: bool = False,
        cred_index=None,  # connection_identity.UserCredentialIndex
    ) -> DataSourceUserStatus:
        """
        Build user status for a specific connection.
        Used for multi-connection support where each connection needs its own status.

        ``cred_index`` is the caller's credential rows, prefetched for a whole
        list of agents (see connection_identity.UserCredentialIndex). Without it
        this issues one query per connection plus one per data source, which is
        what makes the agent-list endpoints scale with the workspace's agent
        count instead of staying flat.
        """

        auth_policy = connection.auth_policy or "system_only"

        # Helper to get cached status from connection
        def get_cached_status():
            if connection and connection.last_connection_status:
                return connection.last_connection_status
            return "unknown"

        def get_last_checked_at():
            if connection and connection.last_connection_checked_at:
                return connection.last_connection_checked_at
            return None

        # For system-only connections, report system connection status
        if auth_policy != "user_required":
            conn_status = get_cached_status()
            last_checked = get_last_checked_at()
            return DataSourceUserStatus(
                has_user_credentials=False,
                connection=conn_status,
                effective_auth="system",
                last_checked_at=last_checked
            )

        # Manual personal logins live on the connection. Neither a legacy
        # data-source credential nor an admin grant supplies an identity.
        from app.services.connection_identity import requires_personal_login, get_user_conn_cred_row, row_has_token
        if requires_personal_login(connection):
            row = (cred_index.connection_row(connection.id) if cred_index is not None
                   else await get_user_conn_cred_row(db, connection, user))
            if not row_has_token(row):
                return DataSourceUserStatus(has_user_credentials=False, connection="offline", effective_auth="none")
            return DataSourceUserStatus(
                has_user_credentials=True, auth_mode=row.auth_mode, is_primary=row.is_primary,
                connection="success" if row.last_used_at else "unknown", effective_auth="user",
                last_used_at=row.last_used_at, last_checked_at=row.last_used_at, expires_at=row.expires_at,
            )

        # Admin-mapped identity: nothing for the member to connect — they have
        # access iff an admin set the attributes the connection is bound to.
        from app.services.member_identity import member_mapped, build_member_mapped_status
        if member_mapped(connection):
            return await build_member_mapped_status(db, connection, user, get_last_checked_at())

        # Signed in by their own login email: nothing for the member to connect.
        from app.services.member_login_identity import member_email, build_member_email_status
        if member_email(connection):
            return await build_member_email_status(
                db, connection, user, get_last_checked_at(), cred_index=cred_index)

        # Delegated/OBO connections: status is driven by the admin query-identity
        # toggle (service account vs self) — handled in one place.
        from app.services.connection_identity import (
            supports_user_token, build_token_identity_status,
            supports_user_kerberos_sso, build_kerberos_sso_status, KERBEROS_SSO_MODE,
        )
        if supports_user_token(connection):
            return await build_token_identity_status(
                db, connection, user, get_cached_status(), get_last_checked_at(),
                cred_index=cred_index,
            )

        # Kerberos SSO: no stored secret — access is derived from the member's AD
        # principal (login UPN or an explicit override), so a resolvable UPN is
        # itself "user" access. This is what lets their per-user overlay build.
        if supports_user_kerberos_sso(connection):
            # A member who saved a login of their own (where the connection
            # also allows one) runs as that login, not through delegation:
            # report the saved credential below instead.
            own = None
            if data_source:
                own = (
                    cred_index.data_source_row(data_source.id) if cred_index is not None
                    else await self.get_primary_active_row(db, data_source, user)
                )
            if own is None or own.auth_mode == KERBEROS_SSO_MODE:
                return await build_kerberos_sso_status(
                    db, connection, user, get_cached_status(), get_last_checked_at(),
                    cred_index=cred_index,
                )

        # For user_required, check if user has credentials
        # First check data-source-level credentials, then connection-level credentials (OAuth)
        row = None
        if data_source:
            row = (
                cred_index.data_source_row(data_source.id) if cred_index is not None
                else await self.get_primary_active_row(db, data_source, user)
            )

        if not row:
            # Check connection-level credentials (stored by OAuth flow)
            from app.models.user_connection_credentials import UserConnectionCredentials
            if cred_index is not None:
                conn_cred = cred_index.connection_row(connection.id)
            else:
                conn_cred_stmt = select(UserConnectionCredentials).where(
                    UserConnectionCredentials.connection_id == str(connection.id),
                    UserConnectionCredentials.user_id == str(user.id),
                    UserConnectionCredentials.is_active == True,
                )
                conn_cred = (await db.execute(conn_cred_stmt)).scalars().first()
            if conn_cred:
                # For user credentials, don't use system-level cached status —
                # it reflects the service principal test, not the user's OAuth token.
                # If user has last_used_at, they've successfully queried before.
                user_conn_status = "success" if conn_cred.last_used_at else "unknown"
                return DataSourceUserStatus(
                    has_user_credentials=True,
                    auth_mode=conn_cred.auth_mode,
                    is_primary=conn_cred.is_primary,
                    last_used_at=conn_cred.last_used_at,
                    expires_at=conn_cred.expires_at,
                    connection=user_conn_status,
                    effective_auth="user",
                    last_checked_at=conn_cred.last_used_at,
                    account_identity=(conn_cred.metadata_json or {}).get("verified_identity") or None,
                )

        if not row:
            # Admin fallback: an admin can use system creds (e.g., SQLite). Owning a
            # data source grants nothing: this must match resolve_credentials. A per-DS
            # `manage` grant does not count either: resolve_credentials refuses it.
            from app.services.connection_identity import can_use_system_credentials
            org_id = getattr(data_source, "organization_id", None) or getattr(connection, "organization_id", None)
            if await can_use_system_credentials(db, user, org_id):
                return DataSourceUserStatus(
                    has_user_credentials=False,
                    connection=get_cached_status(),
                    effective_auth="system",
                    uses_fallback=True,
                    last_checked_at=get_last_checked_at()
                )

            # User has no credentials and no fallback permission
            return DataSourceUserStatus(
                has_user_credentials=False,
                connection="offline",
                effective_auth="none"
            )

        # User has stored credentials — use user-specific status, not system-level
        user_conn_status = "success" if row.last_used_at else "unknown"
        return DataSourceUserStatus(
            has_user_credentials=True,
            auth_mode=row.auth_mode,
            is_primary=row.is_primary,
            last_used_at=row.last_used_at,
            expires_at=row.expires_at,
            connection=user_conn_status,
            effective_auth="user",
            uses_fallback=False,
            credentials_id=str(getattr(row, "id", "")) if getattr(row, "id", None) else None,
            last_checked_at=row.last_used_at,
        )

    async def test_my_credentials(self, db: AsyncSession, data_source: DataSource, user: User, payload: UserDataSourceCredentialsCreate) -> dict:
        # Get connection info
        ds_type, config, auth_policy, allowed_user_auth_modes, connection = self._get_connection_info(data_source)
        
        if not ds_type:
            raise HTTPException(status_code=400, detail="Data source has no connection")
        
        # Validate against registry AND the connection's allowed-modes policy
        # before anything below builds a client and connects out.
        variant = self._user_auth_variant(ds_type, allowed_user_auth_modes, payload.auth_mode)
        schema_cls = variant.schema
        try:
            validated = schema_cls(**(payload.credentials or {}))
            # KMS: only the validated fields reach the client, so a member's
            # extra keys cannot override the connection's config (e.g. base_url).
            if ds_type.lower() in ("mssql", "neo4j", "trino", "starburst", "kms_lighthouse", "confluence_dc", "jira_dc", "teamcenter",
                                   "solidworks_pdm"):
                payload.credentials = validated.model_dump()
        except Exception as e:
            if ds_type == "kms_lighthouse":
                # The token-format rule gets its typed, localized code (as on save).
                from app.errors import ErrorCode
                from app.services.connection_service import ConnectionService
                kms_error = ConnectionService._kms_credentials_error(e)
                if kms_error.error_code == ErrorCode.CONNECTION_KMS_TOKEN_FORMAT.value:
                    raise kms_error
            raise HTTPException(status_code=422, detail=credentials_error_detail(e))

        # Build client with provided creds without persisting. For an overlay
        # variant the user's payload is only their identity fields, so the
        # connection's system credentials (e.g. the Qlik client certificate)
        # go underneath — exactly as the runtime resolver will merge them.
        from app.schemas.data_source_registry import overlay_system_credentials
        creds = overlay_system_credentials(connection, payload.credentials or {}, payload.auth_mode)
        if payload.auth_mode == "kerberos_delegated":
            from app.services.connection_service import ConnectionService
            creds = ConnectionService._kerberos_delegated_credentials(connection, user, None)
            self._require_kerberos_sso(creds)
        ClientClass = resolve_client_class(ds_type)
        params = merge_client_credentials(config, creds)
        # Strip meta keys
        meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
        params = {k: v for k, v in params.items() if v is not None and k not in meta_keys}
        params = filter_client_parameters(ClientClass, params)
        try:
            # Constructing the client can itself fail on bad/missing params or
            # a missing driver; report it as a failed test, not a 500.
            # SSRF guard: the destination is re-checked right before connect
            # (a refusal is reported as a failed test, like any other).
            from app.core.egress import acheck_connection_params
            await acheck_connection_params(ds_type, {**(config or {}), **creds})
            client = ClientClass(**params)
            res = await client.atest_connection()
            # A member entering an Analytics key that does not work is told so
            # here; having no key at all is fine.
            from app.services.connection_service import _require_appdynamics_analytics
            res = _require_appdynamics_analytics(ds_type, res, require_key=False)
            success = bool(res.get("success")) if isinstance(res, dict) else bool(res)
            return {"success": success, "message": (res.get("message") if isinstance(res, dict) else None)}
        except Exception as e:
            return {"success": False, "message": redact_error(e)}

    async def upsert_my_credentials(self, db: AsyncSession, data_source: DataSource, user: User, payload: UserDataSourceCredentialsCreate) -> UserDataSourceCredentialsSchema:
        # Get connection info
        ds_type, config, auth_policy, allowed_user_auth_modes, connection = self._get_connection_info(data_source)
        
        if not ds_type:
            raise HTTPException(status_code=400, detail="Data source has no connection")

        # KMS reads a member's login from the connection-level row only, so a row
        # saved here would show "Connected" while every browse asks to connect.
        if ds_type == "kms_lighthouse":
            from app.errors import AppError, ErrorCode
            raise AppError.bad_request(
                ErrorCode.CONNECTION_KMS_USE_CONNECTION_CREDENTIALS,
                f"KMS Lighthouse credentials are saved on the connection: use POST /api/connections/{connection.id}/my-credentials",
            )

        # Policy: auth_mode must be a user-scope mode the connection allows
        variant = self._user_auth_variant(ds_type, allowed_user_auth_modes, payload.auth_mode)

        # Validate credentials against registry schema
        schema_cls = variant.schema
        try:
            validated = schema_cls(**(payload.credentials or {}))
            if ds_type.lower() in ("mssql", "neo4j", "trino", "starburst"):
                payload.credentials = validated.model_dump()
        except Exception as e:
            raise HTTPException(status_code=422, detail=credentials_error_detail(e))

        # Kerberos SSO rows persist an explicit UPN: fill a blank principal from
        # the login identity at save time so resolvers never see an empty one.
        if payload.auth_mode == "kerberos_delegated":
            from app.services.connection_service import ConnectionService
            payload.credentials = ConnectionService._kerberos_delegated_credentials(connection, user, None)
            self._require_kerberos_sso(payload.credentials)

        # Find existing (active) row
        stmt = (
            select(UserDataSourceCredentials)
            .where(
                UserDataSourceCredentials.data_source_id == data_source.id,
                UserDataSourceCredentials.user_id == user.id,
                UserDataSourceCredentials.is_active == True,
            )
            .order_by(UserDataSourceCredentials.is_primary.desc(), UserDataSourceCredentials.updated_at.desc())
        )
        row = (await db.execute(stmt)).scalars().first()

        if row is None:
            row = UserDataSourceCredentials(
                data_source_id=str(data_source.id),
                user_id=str(user.id),
                organization_id=str(data_source.organization_id),
                auth_mode=payload.auth_mode,
                is_active=True,
                is_primary=bool(payload.is_primary if payload.is_primary is not None else True),
                expires_at=payload.expires_at,
                metadata_json=payload.metadata_json,
            )
        else:
            row.auth_mode = payload.auth_mode
            row.is_primary = bool(payload.is_primary if payload.is_primary is not None else row.is_primary)
            row.expires_at = payload.expires_at
            row.metadata_json = payload.metadata_json

        # Encrypt secret payload
        row.encrypt_credentials(payload.credentials or {})
        db.add(row)
        await db.commit()
        await db.refresh(row)

        # Enforce single primary per user+DS
        if row.is_primary:
            await db.execute(
                update(UserDataSourceCredentials)
                .where(
                    UserDataSourceCredentials.data_source_id == data_source.id,
                    UserDataSourceCredentials.user_id == user.id,
                    UserDataSourceCredentials.id != row.id,
                )
                .values(is_primary=False)
            )
            await db.commit()

        # Refresh per-user schema overlay (best-effort)
        try:
            from app.services.data_source_service import DataSourceService
            ds_service = DataSourceService()
            await ds_service.get_user_data_source_schema(db=db, data_source=data_source, user=user)
        except Exception:
            pass

        return UserDataSourceCredentialsSchema.from_orm(row)

    async def patch_my_credentials(self, db: AsyncSession, data_source: DataSource, user: User, payload: UserDataSourceCredentialsUpdate) -> UserDataSourceCredentialsSchema:
        # Get connection info
        ds_type, config, auth_policy, allowed_user_auth_modes, connection = self._get_connection_info(data_source)
        
        if not ds_type:
            raise HTTPException(status_code=400, detail="Data source has no connection")
        
        stmt = (
            select(UserDataSourceCredentials)
            .where(
                UserDataSourceCredentials.data_source_id == data_source.id,
                UserDataSourceCredentials.user_id == user.id,
                UserDataSourceCredentials.is_active == True,
            )
            .order_by(UserDataSourceCredentials.is_primary.desc(), UserDataSourceCredentials.updated_at.desc())
        )
        row = (await db.execute(stmt)).scalars().first()
        if not row:
            raise HTTPException(status_code=404, detail="User credentials not found")

        # If auth_mode changes, require credentials
        if payload.auth_mode and not payload.credentials:
            raise HTTPException(status_code=400, detail="credentials are required when changing auth_mode")

        # Apply changes
        if payload.auth_mode:
            variant = self._user_auth_variant(ds_type, allowed_user_auth_modes, payload.auth_mode)
            # Validate new credentials
            schema_cls = variant.schema
            try:
                validated = schema_cls(**(payload.credentials or {}))
            except Exception as e:
                raise HTTPException(status_code=422, detail=credentials_error_detail(e))
            row.auth_mode = payload.auth_mode
            row.encrypt_credentials(self._storable_member_credentials(ds_type, connection, user, payload.auth_mode, validated, payload.credentials))

        if payload.credentials and not payload.auth_mode:
            # Validate against current auth_mode
            entry = get_entry(ds_type)
            variant = (entry.credentials_auth.by_auth or {}).get(row.auth_mode)
            schema_cls = variant.schema if variant else None
            if schema_cls is None:
                raise HTTPException(status_code=400, detail="Cannot validate credentials for current auth_mode")
            try:
                validated = schema_cls(**payload.credentials)
            except Exception as e:
                raise HTTPException(status_code=422, detail=credentials_error_detail(e))
            row.encrypt_credentials(self._storable_member_credentials(ds_type, connection, user, row.auth_mode, validated, payload.credentials))

        if payload.is_active is not None:
            row.is_active = bool(payload.is_active)
        if payload.is_primary is not None:
            row.is_primary = bool(payload.is_primary)
        if payload.expires_at is not None:
            row.expires_at = payload.expires_at
        if payload.metadata_json is not None:
            row.metadata_json = payload.metadata_json

        db.add(row)
        await db.commit()
        await db.refresh(row)

        # Enforce single primary if set
        if row.is_primary:
            await db.execute(
                update(UserDataSourceCredentials)
                .where(
                    UserDataSourceCredentials.data_source_id == data_source.id,
                    UserDataSourceCredentials.user_id == user.id,
                    UserDataSourceCredentials.id != row.id,
                )
                .values(is_primary=False)
            )
            await db.commit()

        # Refresh per-user schema overlay (best-effort)
        try:
            from app.services.data_source_service import DataSourceService
            ds_service = DataSourceService()
            await ds_service.get_user_data_source_schema(db=db, data_source=data_source, user=user)
        except Exception:
            pass

        return UserDataSourceCredentialsSchema.from_orm(row)

    async def delete_my_credentials(self, db: AsyncSession, data_source: DataSource, user: User) -> None:
        stmt = (
            select(UserDataSourceCredentials)
            .where(
                UserDataSourceCredentials.data_source_id == data_source.id,
                UserDataSourceCredentials.user_id == user.id,
            )
            .order_by(UserDataSourceCredentials.is_primary.desc(), UserDataSourceCredentials.updated_at.desc())
        )
        row = (await db.execute(stmt)).scalars().first()
        if not row:
            return
        await db.delete(row)
        await db.commit()
