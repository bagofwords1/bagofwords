from pydantic import BaseModel
from typing import Any, Dict, List, Optional, Union, Literal


from app.schemas.agent_icon import (
    _connector_key_from_config,
    resolve_agent_icon_token,
)
from app.schemas.connection_schema import AuthPolicy
from pydantic import Field, model_validator


class AgentIconTokenMixin(BaseModel):
    """Carries the agent's resolved icon as ``icon_token``.

    Any agent-facing schema with ``icon`` and ``connections`` fields gets the
    token for free by mixing this in — which is the point: the resolution lives
    in one place (``app.schemas.agent_icon``) and no construction site can
    forget it or disagree with it. ``icon``/``type``/``connector_key`` stay on
    the payload for the connection-level UI that legitimately needs them.
    """

    # Resolved display icon: "emoji:<grapheme>" | "type:<key>" | None.
    # Clients render this verbatim instead of re-deriving from type/connector_key.
    icon_token: Optional[str] = None

    @model_validator(mode='after')
    def _resolve_icon_token(self):
        if self.icon_token is None:
            self.icon_token = resolve_agent_icon_token(
                getattr(self, 'icon', None),
                getattr(self, 'connections', None),
            )
        return self


class DataSourceSummarySchema(BaseModel):
    """Minimal DataSource schema for summaries."""
    folder_path: Optional[str] = None
    id: str
    name: str
    type: Optional[str] = None  # Computed from connection
    context: Optional[str] = None
    # Manager-set publishing lifecycle: "published" | "draft" | "disabled".
    publish_status: Optional[str] = None
    # Reliability-loop lifecycle: "ok" | "training" | "development". Orthogonal
    # to publish_status — a source can be published (live) while still "training"
    # (being actively improved). Surfaced to the planner to set its clarify posture.
    reliability_status: Optional[str] = None
    # Optional per-agent custom icon override ("emoji:<grapheme>" | "preset:<key>").
    # None = use the default type/connector icon.
    icon: Optional[str] = None

    class Config:
        from_attributes = True

class DataSourceMinimalSchema(AgentIconTokenMixin):
    """Minimal DataSource schema — the agent chip shape used by instructions,
    entities and prompts."""
    id: str
    name: str
    type: Optional[str] = None  # Computed from connection
    description: Optional[str] = None
    # Optional per-agent custom icon override ("emoji:<grapheme>" | "preset:<key>").
    icon: Optional[str] = None

    # Input-only (never serialized): the mixin needs the agent's connections to
    # resolve icon_token, and this shape doesn't otherwise expose them. Same
    # trick ConnectionReportEmbedded uses for `config`. Populated automatically
    # when validating off an ORM DataSource; pass it explicitly when building
    # this schema field-by-field, or icon_token resolves to the override only.
    connections: Optional[Any] = Field(default=None, exclude=True)

    class Config:
        from_attributes = True

from pydantic import BaseModel, Field, validator, field_validator
from typing import Optional, Any
from app.schemas.data_source_registry import credentials_schema_for
import json
from app.schemas.git_repository_schema import GitRepositorySchema
from app.schemas.base import OptionalUTCDatetime, UTCDatetime


class DataSourceMembershipSchema(BaseModel):
    id: str
    data_source_id: str
    principal_type: str  # "user" or "group"
    principal_id: str
    principal_name: Optional[str] = None  # resolved display name
    permissions: Optional[List[str]] = None  # RBAC resource permissions
    config: Optional[Dict[str, Any]] = None  # For future row-level access
    created_at: UTCDatetime
    updated_at: UTCDatetime

    class Config:
        from_attributes = True


class DataSourceInheritedPrincipal(BaseModel):
    """A principal that reaches the agent through a folder or connection grant."""
    principal_type: str  # "user" | "group" | "role"
    principal_id: str
    principal_name: Optional[str] = None
    principal_email: Optional[str] = None
    access: str  # "query" | "manage"
    source_type: str  # "folder" | "connection"
    source_id: str
    source_name: str


class DataSourceInheritedAccess(BaseModel):
    principals: List[DataSourceInheritedPrincipal] = []
    # Inherited access exists that this viewer is not allowed to enumerate.
    hidden: bool = False


class DataSourceMembershipCreate(BaseModel):
    principal_type: Literal["user", "group", "role"] = "user"
    principal_id: str
    config: Optional[Dict[str, Any]] = None


class AgentOwnershipTransferIn(BaseModel):
    """Who should own the agent next: an active member of the organization."""
    user_id: str


class AgentOwnershipTransferOut(BaseModel):
    data_source_id: str
    owner_user_id: str
    previous_owner_user_id: Optional[str] = None
    # False when the agent already belonged to ``owner_user_id``.
    changed: bool


class DataSourceUserStatus(BaseModel):
    has_user_credentials: bool
    auth_mode: Optional[str] = None
    is_primary: Optional[bool] = None
    last_used_at: OptionalUTCDatetime = None
    expires_at: OptionalUTCDatetime = None
    connection: Literal["offline", "not_connected", "success", "unknown"] = "unknown"
    last_checked_at: OptionalUTCDatetime = None
    effective_auth: Literal["user", "system", "none"] = "none"
    uses_fallback: bool = False
    credentials_id: Optional[str] = None
    # The account name the source reported when the member's login was checked
    # (KMS Lighthouse member logins); None when no check named one.
    account_identity: Optional[str] = None
    # Admin query-identity toggle (delegated/OBO connections only).
    # query_identity: which identity the user's queries run under — "self" (their own
    #   delegated token) or "service_account" (the connection's system/principal creds).
    # can_switch_identity: whether this user (admin/owner) may flip the toggle.
    query_identity: Optional[Literal["self", "service_account"]] = None
    can_switch_identity: bool = False


class ConnectionEmbedded(BaseModel):
    """Nested connection info for DataSource responses (Option A architecture)."""
    id: str
    name: str
    type: str
    auth_policy: str = "system_only"
    allowed_user_auth_modes: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None  # For edit flow
    is_active: bool = True
    last_synced_at: OptionalUTCDatetime = None
    user_status: Optional[DataSourceUserStatus] = None  # User's credential status for this connection
    # Number of tables in this connection. None when the endpoint skipped
    # counting (list endpoints whose consumers render no count — counting means
    # an aggregate over the org's whole catalog). None is "not counted"; 0 still
    # means an empty catalog.
    table_count: Optional[int] = 0
    # Number of discovered tools, for tool providers (MCP / Custom API). The
    # connection modal renders this for a `tools` data_shape; without it on the
    # payload the modal read `undefined || 0` and reported "Tools 0" for a
    # connection that had a full tool catalog.
    tool_count: Optional[int] = 0
    # Latest schema indexing run, if any. Frontend derives the "indexing"
    # effective status from this plus user_status.connection.
    indexing: Optional[Dict[str, Any]] = None
    # Catalog key for a known connector (e.g. "notion") so the UI can render the
    # provider icon even though `type` is just "mcp". None otherwise.
    connector_key: Optional[str] = None
    # Registry data_shape (tables | files | objects | tools) so the UI can pick
    # the right noun for the catalog count instead of hardcoding "Tables".
    data_shape: str = "tables"

    @validator('config', 'allowed_user_auth_modes', pre=True)
    def parse_json_fields(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except (json.JSONDecodeError, TypeError):
                return None
        return v

    @validator('connector_key', always=True)
    def derive_connector_key(cls, v, values):
        # connector_key isn't stored on the Connection model — when this schema
        # is built straight from ORM objects (e.g. report responses) fall back
        # to the preset key recorded in config at connection-create time, so
        # the UI can render the provider's brand icon. Mirror the connections
        # route helper: prefer config.catalog_key, else match config.server_url
        # against the MCP presets (a catalog connection like Gmail records the
        # server_url but not always an explicit catalog_key).
        if v:
            return v
        return _connector_key_from_config(values.get('config'))

    class Config:
        from_attributes = True


class ConnectionReportEmbedded(BaseModel):
    """Slim connection info for Report responses — display/auth-state fields only.

    Deliberately excludes ``config``: report responses reach every report
    creator/viewer (including shared-report viewers via /r/{id}), while a
    connection's config can carry internal topology — server URLs, MCP static
    headers, identity header-injection rules. Full config stays on the admin
    data-source endpoints via ConnectionEmbedded.

    ``config`` is still *accepted* here (excluded from serialization) because
    connector_key must be derived from it when validating straight off ORM
    objects, same as ConnectionEmbedded.derive_connector_key.
    """
    id: str
    name: str
    type: str
    auth_policy: str = "system_only"
    allowed_user_auth_modes: Optional[List[str]] = None
    is_active: bool = True
    user_status: Optional[DataSourceUserStatus] = None
    connector_key: Optional[str] = None
    data_shape: str = "tables"

    # Input-only: consumed by the validators below, never serialized.
    config: Optional[Any] = Field(default=None, exclude=True)

    @validator('allowed_user_auth_modes', pre=True)
    def parse_json_fields(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except (json.JSONDecodeError, TypeError):
                return None
        return v

    @validator('connector_key', always=True)
    def derive_connector_key(cls, v, values):
        if v:
            return v
        return _connector_key_from_config(values.get('config'))

    @validator('data_shape', always=True)
    def derive_data_shape(cls, v, values):
        try:
            from app.schemas.data_source_registry import data_shape_for
            return data_shape_for(values.get('type')) if values.get('type') else v
        except Exception:
            return v

    class Config:
        from_attributes = True


class DataSourceReportSchema(AgentIconTokenMixin):
    """DataSource schema used in Report responses.

    Serialized to anyone who can view the report — so no agent-management
    metadata here: no ``context`` (admin-authored prompt injection), no
    connection ``config``. Those stay on the admin data-source endpoints.
    """
    id: str
    name: str
    organization_id: str
    created_at: UTCDatetime
    updated_at: UTCDatetime
    description: Optional[str]
    summary: Optional[str]
    conversation_starters: Optional[list] = None
    is_active: bool
    is_public: bool = False
    owner_user_id: Optional[str] = None
    use_llm_sync: bool = False
    # Optional per-agent custom icon override ("emoji:<grapheme>" | "preset:<key>").
    icon: Optional[str] = None

    # Publishing lifecycle — lets the client badge non-production agents
    # (Development / Training) the same way the data source selector does.
    publish_status: str = "published"
    reliability_status: str = "training"
    # The agent's cap on the run permission mode (ask | auto, None = no cap),
    # so the prompt box shows the mode the run will really use.
    max_permission_mode: Optional[str] = None

    # Connection info (multi-connection support) — slim, config-free view.
    connections: List[ConnectionReportEmbedded] = []

    # Legacy field for backward compatibility - computed from first connection
    type: Optional[str] = None
    # Note: NO memberships field here
    # Note: NO primary_instruction here — report context doesn't eager-load it,
    # and Pydantic from_orm would trigger a greenlet error accessing the lazy relationship.

    class Config:
        from_attributes = True


class DataSourceBase(BaseModel):
    name: str = None


class DataSourceSchema(DataSourceBase, AgentIconTokenMixin):
    """Full DataSource (Domain) schema with nested connection info."""
    # Cap on the run permission mode (ask | auto); null = no cap.
    max_permission_mode: Optional[str] = None
    folder_id: str | None = None
    folder_path: str | None = None
    inherited_folder_name: str | None = None
    inherited_folder_role: str | None = None
    id: str
    organization_id: str
    created_at: UTCDatetime
    updated_at: UTCDatetime
    context: Optional[str]
    description: Optional[str]
    summary: Optional[str]
    conversation_starters: Optional[list] = None
    is_active: bool
    is_public: bool = False
    # Stored agent/connector choice; None = derived from the connections.
    kind: Optional[str] = None
    # Manager-set publishing lifecycle: "published" | "draft" | "disabled".
    # Distinct from is_active (connection health).
    publish_status: str = "published"
    reliability_status: str = "training"
    use_llm_sync: bool = False
    # Optional per-agent custom icon override ("emoji:<grapheme>" | "preset:<key>").
    icon: Optional[str] = None
    # Per-channel availability map ({channel_type: bool}). None = available in
    # every connected channel.
    channel_availability: Optional[Dict[str, bool]] = None
    owner_user_id: Optional[str] = None
    git_repository: Optional[GitRepositorySchema] = None
    memberships: Optional[List[DataSourceMembershipSchema]] = []

    # Connection info (multi-connection support)
    connections: List[ConnectionEmbedded] = []

    # Names of BOW custom tables (materialized, locally cached relations)
    # this agent has activated. The UI badges these so a user can see at a
    # glance that a tool call read a cached relation rather than the source.
    cached_tables: List[str] = []

    # Legacy fields for backward compatibility - computed from first connection
    type: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    auth_policy: Optional[str] = None
    allowed_user_auth_modes: Optional[List[str]] = None
    user_status: Optional[DataSourceUserStatus] = None

    # Primary instruction (populated by service layer — avoids circular import)
    primary_instruction: Optional[Any] = None
    primary_instruction_id: Optional[str] = None

    @field_validator('primary_instruction', mode='before')
    @classmethod
    def _guard_primary_instruction(cls, v: Any) -> Any:
        # Only accept dicts or None — reject ORM model objects which aren't serializable
        if v is None or isinstance(v, dict):
            return v
        return None

    class Config:
        from_attributes = True


class ConnectorChatPreferenceUpdate(BaseModel):
    """Body for PUT /data_sources/{id}/chat-preference — the user's on/off
    choice for a personal connector in the chat composer."""
    enabled: bool


class ConnectorChatPreference(BaseModel):
    """The saved on/off choice for one connector."""
    data_source_id: str
    enabled: bool


class DataSourceListItemSchema(AgentIconTokenMixin):
    limited_access: bool = False
    """List item schema for DataSource with nested connection info."""

    can_move_from_folder: bool = False
    folder_id: str | None = None
    id: str
    name: str
    description: Optional[str]
    conversation_starters: Optional[list] = None
    created_at: UTCDatetime
    # Connection-health derived state, kept for backward compatibility.
    status: str  # "active" | "inactive" (mirrors is_active)
    is_public: bool = False
    # Manager-set publishing lifecycle: "published" | "draft" | "disabled".
    publish_status: str = "published"
    reliability_status: str = "training"
    # Who owns the agent; lets a client tell a person's own agents apart.
    owner_user_id: Optional[str] = None
    # Optional per-agent custom icon override ("emoji:<grapheme>" | "preset:<key>").
    icon: Optional[str] = None

    # When the caller last had a real conversation scoped to this agent, so
    # pickers can lead with the agents they actually use. None = never (or no
    # authenticated caller). See DataSourceService._last_used_at_by_ds.
    last_used_at: OptionalUTCDatetime = None

    # Connection info (multi-connection support)
    connections: List[ConnectionEmbedded] = []

    # Names of BOW custom tables (materialized, locally cached relations)
    # this agent has activated. The UI badges these so a user can see at a
    # glance that a tool call read a cached relation rather than the source.
    cached_tables: List[str] = []

    # "agent" | "connector" (app/services/data_source_kind.py): the explicit
    # admin/create-flow choice, else derived from the connection types.
    # Connectors are each person's own accounts/tools (Gmail, Outlook, Teams,
    # personal Drive, MCP presets) — listed in the prompt box's connectors menu,
    # never in the agent picker.
    kind: str = "agent"
    # The stored value (None = derived) so settings can show "default".
    kind_explicit: Optional[str] = None
    # Kept for older clients: kind == "connector".
    is_connector: bool = False
    # Catalog key for a known connector (e.g. "notion", "monday"), so the UI can
    # render the provider's icon instead of the generic MCP glyph. None otherwise.
    connector_key: Optional[str] = None
    # Connectors only: the current user's chat on/off choice (the connectors
    # menu toggle). True = joins runs as usual, False = switched off for chat;
    # None for agents (the toggle does not apply). Default True when unset.
    chat_enabled: Optional[bool] = None

    # Legacy fields for backward compatibility - computed from first connection
    type: Optional[str] = None
    auth_policy: Optional[str] = None
    user_status: Optional[DataSourceUserStatus] = None

    # True only when this private data source is visible solely because the
    # caller used the admin "show all" view (full_admin_access /
    # manage_connections) — i.e. it's not public and they hold no explicit
    # membership. Lets the UI flag it as an admin-only/governance entry.
    admin_only: bool = False

    class Config:
        from_attributes = True


class DataSourceCreate(DataSourceBase):
    """Schema for creating a new DataSource (Domain).

    Four modes:
    1. Create new connection: Provide type, config, credentials
    2. Link to existing connection: Provide connection_id (single connection)
    3. Link to multiple connections: Provide connection_ids (array)
    4. No connection: provide none of the above — an agent made of
       instructions, files and a description (connections can be linked later)
    """

    folder_id: str | None = None
    # "agent" (New agent flow) or "connector" (the connector forms' "make
    # available to everyone" checkbox). Omitted → derived from the connections.
    kind: Optional[Literal["agent", "connector"]] = None
    # "draft" creates the agent hidden from everyone but its managers, so a
    # builder can attach tables, tools and instructions before it goes live
    # (then PUT publish_status="published"). Omitted → "published".
    publish_status: Optional[Literal["published", "draft"]] = None
    # Option 1: Connection-related fields (will be used to create Connection)
    type: Optional[str] = None  # Connection type: e.g., "postgresql", "bigquery", "netsuite"
    config: Optional[dict] = None  # Connection config, will be validated based on the type
    credentials: Optional[dict] = None  # Will be validated based on the data source type
    auth_policy: AuthPolicy = "system_only"
    allowed_user_auth_modes: Optional[List[str]] = None
    # member_mapped per-user auth: {credential_field: member_attribute_key}
    member_bindings: Optional[Dict[str, str]] = None

    # Option 2: Link to existing connection(s)
    connection_id: Optional[str] = None  # Single connection (backward compatible)
    connection_ids: Optional[List[str]] = None  # Multiple connections
    
    # Domain-specific fields
    # What the agent is for: the line the model reads in its agent list.
    description: Optional[str] = None
    generate_summary: bool = False
    generate_conversation_starters: bool = False
    generate_ai_rules: bool = False
    is_public: bool = False
    use_llm_sync: bool = False
    # Read by the connection test only (a connection that signs each member in
    # by their own email): the email that one test signs in as. Never stored.
    test_as_email: Optional[str] = None
    # Per-channel availability map ({channel_type: bool}). None = available in
    # every connected channel.
    channel_availability: Optional[Dict[str, bool]] = None
    member_user_ids: Optional[List[str]] = []  # User IDs to grant access to

    @validator('credentials')
    def validate_credentials(cls, v, values):
        # Skip validation if linking to existing connection(s)
        if values.get('connection_id') or values.get('connection_ids'):
            return v

        if v is None:
            return v

        if 'type' not in values or not values['type']:
            raise ValueError('Data source type must be specified when creating a new connection')

        ds_type = values['type']
        # A per-user connection of these types holds no shared account: the
        # form sends none. Under a shared policy the connection test refuses
        # it, since nothing can sign in (see test_connection_params).
        from app.schemas.data_source_registry import user_auth_without_system_credentials
        if not v and user_auth_without_system_credentials(ds_type):
            return {}
        # Prefer auth_type from config when present (selected by UI)
        cfg = values.get('config') or {}
        auth_type = (cfg or {}).get('auth_type')
        schema_cls = credentials_schema_for(ds_type, auth_type)
        return schema_cls(**v).dict()

    @validator('connection_ids', always=True)
    def validate_connection_ids_or_type(cls, v, values):
        """Validate the connection mode.

        Linking existing connection(s), creating a new one (type + config), or
        neither: an agent with no connections (instructions, files and a
        description only). Only a half-configured new connection is rejected.
        """
        if v and len(v) > 0:
            return v
        if values.get('connection_id'):
            return v

        has_type = bool(values.get('type'))
        has_config = values.get('config') is not None
        if has_type and not has_config:
            raise ValueError('Config is required when creating a new connection')
        if has_config and not has_type:
            raise ValueError('Data source type must be specified when creating a new connection')
        # A connector is nothing but a line into its connection: it cannot be
        # created without one (an agent can).
        if not has_type and values.get('kind') == 'connector':
            raise ValueError('A connector needs a connection')
        return v


class DataSourceUpdate(DataSourceBase):
    """Schema for updating a DataSource (Domain). Connection updates are delegated to Connection."""
    name: Optional[str] = None
    # "agent" | "connector" to set explicitly, "auto" to go back to the derived default.
    kind: Optional[Literal["agent", "connector", "auto"]] = None
    description: Optional[str] = None
    summary: Optional[str] = None
    context: Optional[str] = None
    conversation_starters: Optional[list] = None
    is_public: Optional[bool] = None
    use_llm_sync: Optional[bool] = None
    # Optional per-agent custom icon override. A namespaced token
    # ("emoji:<grapheme>" | "preset:<key>"). Pass an explicit null to clear the
    # override and fall back to the default icon; omit to leave unchanged.
    icon: Optional[str] = None
    # Per-channel availability map ({channel_type: bool}). None = leave unchanged.
    channel_availability: Optional[Dict[str, bool]] = None
    # Manager-set publishing lifecycle. Guarded by the 'manage' resource
    # permission on the data source (see routes/data_source.py).
    publish_status: Optional[str] = None
    # Manager-set lifecycle/quality stage. Normally automation-driven, but a
    # manager can override it (the "Production/Training/Development" stage in the
    # agent status control). Guarded by 'manage' like publish_status.
    reliability_status: Optional[str] = None
    member_user_ids: Optional[List[str]] = None  # User IDs to grant access to
    primary_instruction_id: Optional[Union[str, None]] = None  # None = clear, str = set
    # Cap on the run permission mode for runs that use this agent: "ask" or
    # "auto"; "none" removes the cap. Omit to leave unchanged.
    max_permission_mode: Optional[Literal["ask", "auto", "none"]] = None

    @field_validator('publish_status')
    @classmethod
    def _validate_publish_status(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        allowed = {"published", "draft", "disabled"}
        if v not in allowed:
            raise ValueError(f"publish_status must be one of {sorted(allowed)}")
        return v

    @field_validator('reliability_status')
    @classmethod
    def _validate_reliability_status(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        allowed = {"ok", "training", "development"}
        if v not in allowed:
            raise ValueError(f"reliability_status must be one of {sorted(allowed)}")
        return v

    @field_validator('icon')
    @classmethod
    def _validate_icon(cls, v: Optional[str]) -> Optional[str]:
        # None (clear) is allowed. Otherwise require a recognised namespaced
        # token so garbage can't be stored; the value after the prefix is left
        # to the client (the emoji picker constrains it).
        #   emoji:<grapheme>  — a custom emoji
        #   type:<key>        — pin one of the agent's connection type/connector
        #                       icons (e.g. "type:snowflake", "type:notion")
        #   preset:<key>      — reserved for a future curated preset gallery
        if v is None:
            return v
        v = v.strip()
        if not v:
            return None
        allowed_kinds = ("emoji:", "type:", "preset:")
        if not v.startswith(allowed_kinds):
            raise ValueError("icon must be a token like 'emoji:<char>', 'type:<key>' or 'preset:<key>'")
        # Guard against unbounded input (emoji + ZWJ sequences stay well under this).
        if len(v) > 64:
            raise ValueError("icon token too long")
        return v

    # Connection-related fields (will be delegated to Connection update)
    config: Optional[dict] = None
    credentials: Optional[dict] = None
    auth_policy: Optional[AuthPolicy] = None

    class Config:
        from_attributes = True


class DataSourceInDBBase(DataSourceBase):
    """Internal schema for DataSource in DB."""
    id: str
    # Connection info (multi-connection support)
    connections: List[ConnectionEmbedded] = []

    class Config:
        from_attributes = True


