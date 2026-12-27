from sqlalchemy import Column, String, Boolean, DateTime, Text, select, UniqueConstraint, JSON
from sqlalchemy.orm import relationship, selectinload, object_session
from sqlalchemy import ForeignKey
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List

from app.models.folder import Folder
from app.models.base import BaseSchema
from app.models.organization import Organization
from app.models.domain_connection import domain_connection
from app.models.datasource_table import DataSourceTable
from app.ai.prompt_formatters import Table, TableColumn, filter_columns, filter_fks


class DataSource(BaseSchema):
    __tablename__ = "data_sources"
    __table_args__ = (
        UniqueConstraint('organization_id', 'name', name='uq_data_sources_org_name'),
    )

    active_router_run_id = Column(String(36), ForeignKey("model_training_runs.id"), nullable=True)
    active_llm_model_id = Column(String(36), ForeignKey("llm_models.id"), nullable=True)
    folder_id = Column(String(36), ForeignKey(Folder.id), index=True)
    inherits_folder_access = Column(Boolean, nullable=False, default=True, server_default="1")

    name = Column(String, nullable=False)
    # Names this agent used to have (app/models/former_names.py): saved code
    # that spells an old name keeps reaching it after a rename.
    previous_names = Column(JSON, nullable=True)
    # Connection-related fields have been moved to the Connection model
    # type, config, credentials, auth_policy, allowed_user_auth_modes are now on Connection
    last_synced_at = Column(DateTime, nullable=True)
    # Connection health: system-managed, auto-toggled by connection test results.
    # "Can we physically reach and query this data source right now?" — NOT a
    # human-set flag. Do not overload it with publishing intent.
    is_active = Column(Boolean, nullable=False, default=True)
    # Publishing lifecycle: manager-set, intentional. "Has a human decided this
    # agent is ready for consumers?" Orthogonal to is_active (health).
    #   published — visible to everyone with access (the selector, AI context)
    #   draft     — visible only to users who can `manage` this agent (builders)
    #   disabled  — off; hidden everywhere, excluded from AI context
    # Stored as a plain string (not a DB enum) for clean SQLite/Postgres parity.
    publish_status = Column(
        String, nullable=False, default="published", server_default="published"
    )
    # Data sources are private by default: only explicitly added members (plus
    # admins) can see them. Sharing org-wide is an opt-in (set is_public=True).
    is_public = Column(Boolean, nullable=False, default=False)
    # What this data source is to its users (see app/services/data_source_kind.py):
    #   agent     — something the org curates for analysis (databases, BI,
    #               shared file catalogs, browser, custom APIs); picked by Auto.
    #   connector — a live line into each person's own account or tools
    #               (Gmail, Outlook, Teams, personal Drive, MCP presets); used
    #               whenever that person is connected, always as them.
    #   NULL      — not set explicitly: derived from the connection types.
    kind = Column(String(16), nullable=True)

    # Per-agent channel availability: which connected channels (Slack, Teams,
    # WhatsApp, email, MCP) may query this agent. A JSON map of
    # ``{channel_type: bool}`` — e.g. ``{"slack": true, "teams": false}``.
    #   NULL / missing key  → available in every connected channel (default,
    #                         preserves pre-existing behaviour, no regression).
    #   explicit ``false``  → this agent is hidden from that channel.
    # Channel availability is gating *in addition* to is_public / publish_status
    # / membership; it never widens access, only narrows which channels can use
    # an otherwise-accessible agent. The in-app/web experience is never gated by
    # this map (only external channels pass a ``channel`` to the selectors).
    channel_availability = Column(JSON, nullable=True)

    # Per-agent reliability-automation override. A (possibly partial)
    # AgentAutomationPolicy dict; only the keys present here override the org
    # default (OrganizationSettings.config['agent_automation_defaults']). None /
    # empty means "fully inherit the org default".
    automation_settings = Column(JSON, nullable=True)
    # Cap on the run permission mode for runs that use this agent (ask | auto);
    # null = no cap. See app/services/tool_permission_mode.py.
    max_permission_mode = Column(String(16), nullable=True)
    # Watermark for the nightly agent dream: drafts, feedback and usage up to
    # here have been consolidated.
    agent_dreamed_at = Column(DateTime, nullable=True)

    # Lifecycle of the reliability loop, orthogonal to publish_status. The
    # automation system writes this; humans set publish_status. Keeping them
    # separate lets an agent stay "published" while still in "training", instead
    # of forcing it offline.
    #   training     — default for new agents; still fully accessible to users
    #                  while the loop measures / improves it.
    #   development  — repeated eval failures the loop couldn't fix; pulled from
    #                  regular users and hidden from the selector + AI context.
    #                  Only agent admins (manage_evals on this agent) can see or
    #                  use it, so they can keep fixing it. publish_status is left
    #                  untouched — this never disables the agent for admins.
    #   ok           — verified healthy by a passing reliability run.
    reliability_status = Column(
        String, nullable=False, default="training", server_default="training"
    )

    # When true, the system may run LLM onboarding synchronously (onboarding flow only)
    owner_user_id = Column(String(36), ForeignKey('users.id'), nullable=True)
    context = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)

    # Optional per-agent custom icon override. A namespaced token so the format
    # can grow beyond emoji without a schema change:
    #   "emoji:<grapheme>"  → render the emoji (e.g. "emoji:📊")
    #   "preset:<key>"      → (future) a curated brand/preset icon
    #   NULL                → fall back to the connection type / connector icon
    #                         (the default behaviour, unchanged).
    # Anything the client doesn't recognise degrades gracefully to the default,
    # so newer tokens never break an older frontend.
    icon = Column(String, nullable=True)
    conversation_starters = Column(JSON, nullable=True)
    use_llm_sync = Column(Boolean, nullable=False, default=False)

    # Primary instruction: the canonical overview instruction for this agent
    primary_instruction_id = Column(String(36), ForeignKey('instructions.id', ondelete='SET NULL'), nullable=True)
    primary_instruction = relationship(
        "Instruction",
        foreign_keys=[primary_instruction_id],
        lazy="noload",
        post_update=True,
    )

    # The organization that owns this data source
    organization_id = Column(String(36), ForeignKey(
        'organizations.id'), nullable=False)
    organization = relationship("Organization", back_populates="data_sources")
    owner = relationship("User", foreign_keys=[owner_user_id])
    reports = relationship(
        "Report",
        secondary="report_data_source_association",
        back_populates="data_sources",
        # NOT selectin: a data source is shared by every report that uses it, so
        # eagerly loading this backref turned `report.data_sources` into an
        # avalanche — loading ALL reports on the data source, then (via their own
        # selectin relationships) all their widgets/steps/queries. That made
        # `SELECT steps WHERE widget_id IN (...)` ~98% of DB time and grew O(reports
        # per data source). Nothing reads this relationship; keep it lazy so it
        # only loads if explicitly requested.
        lazy="select",
    )
    prompts = relationship(
        "Prompt",
        secondary="prompt_data_source_association",
        back_populates="data_sources",
        lazy="select",
    )
    tables = relationship(
        "DataSourceTable",
        back_populates="datasource",
        cascade="all, delete-orphan",
        passive_deletes=False,
    )
    git_repository = relationship(
        "GitRepository", 
        back_populates="data_source", 
        uselist=False,
        lazy="selectin",
        overlaps="reports,organization"
    )
    metadata_resources = relationship("MetadataResource", back_populates="data_source")
    metadata_indexing_jobs = relationship("MetadataIndexingJob", back_populates="data_source")
    data_source_memberships = relationship("DataSourceMembership", back_populates="data_source", cascade="all, delete-orphan")
    user_data_source_credentials = relationship("UserDataSourceCredentials", back_populates="data_source", cascade="all, delete-orphan")
    table_stats = relationship(
        "TableStats",
        back_populates="data_source",
        cascade="all, delete-orphan",
        passive_deletes=False,
    )
    table_usage_events = relationship(
        "TableUsageEvent",
        back_populates="data_source",
        cascade="all, delete-orphan",
        passive_deletes=False,
    )
    table_feedback_events = relationship(
        "TableFeedbackEvent",
        back_populates="data_source",
        cascade="all, delete-orphan",
        passive_deletes=False,
    )

    @property
    def memberships(self):
        """Alias for data_source_memberships to match schema expectations"""
        return self.data_source_memberships

    instructions = relationship(
        "Instruction",
        secondary="instruction_data_source_association",
        back_populates="data_sources",
        lazy="selectin",
        passive_deletes=True,
    )
    entities = relationship(
        "Entity",
        secondary="entity_data_source_association",
        back_populates="data_sources",
        # Never read via this relationship (entity context uses explicit
        # select(Entity) queries) and not serialized — but as selectin it fired
        # on every DataSource materialization (~148x/completion via the agent's
        # repeated re-fetches), returning all entities for the DS (O(catalog)).
        lazy="select",
    )
    
    # M:N relationship to Connection
    connections = relationship(
        "Connection",
        secondary=domain_connection,
        back_populates="data_sources",
        lazy="selectin",
        # Deterministic. Several call sites still reduce a multi-connection
        # agent to `connections[0]`, and with no ORDER BY the database was free
        # to return a different "first" connection between two requests — the
        # same agent would show one connection's tables on one render and
        # another's on the next. Ordering doesn't make those call sites correct,
        # but it makes them reproducible, which is what a regression test needs.
        order_by="Connection.created_at, Connection.id",
    )

    # M:N relationship to File. Files attached here are auto-snapshotted
    # into reports created against this data source (see
    # ReportService.create_report and set_data_sources_for_report).
    files = relationship(
        "File",
        secondary="data_source_file_association",
        back_populates="data_sources",
        lazy="selectin",
    )

    def get_client(self, connection_name: str | None = None, connection_id: str | None = None):
        """
        Get database client from an associated connection.

        Args:
            connection_name: Name of the connection to use. If None, uses first connection.
            connection_id: ID of the connection to use. Takes precedence over connection_name.

        Returns:
            Database client for the specified connection.
        """
        if not self.connections:
            raise ValueError(f"Data source '{self.name}' has no associated connections.")

        connection = self._find_connection(connection_name, connection_id)
        return connection.get_client()

    def get_credentials(self, connection_name: str | None = None, connection_id: str | None = None):
        """
        Get decrypted credentials from an associated connection.

        Args:
            connection_name: Name of the connection to use. If None, uses first connection.
            connection_id: ID of the connection to use. Takes precedence over connection_name.

        Returns:
            Decrypted credentials dict for the specified connection.
        """
        if not self.connections:
            return {}

        connection = self._find_connection(connection_name, connection_id)
        return connection.get_credentials()

    def _find_connection(self, connection_name: str | None = None, connection_id: str | None = None):
        """
        Find a connection by name or ID, or return the first connection.
        """
        if connection_id:
            for conn in self.connections:
                if str(conn.id) == str(connection_id):
                    return conn
            raise ValueError(f"Connection with ID '{connection_id}' not found in data source '{self.name}'")

        if connection_name:
            for conn in self.connections:
                if conn.name == connection_name:
                    return conn
            raise ValueError(f"Connection '{connection_name}' not found in data source '{self.name}'")

        # Default to first connection for backward compatibility
        return self.connections[0]

    async def get_schemas(self, db: AsyncSession = None, include_inactive: bool = False, with_stats: bool = False, organization: Organization | None = None, top_k: int | None = None, visible_table_ids: set[str] | None = None) -> List[Table]:
        """
        Get the database schema information from associated DataSourceTable records.
        Returns a list of Table objects containing table structure information.

        `visible_table_ids`, when not None, restricts the result to those
        canonical row ids. Callers on a multi-connection agent use it to apply
        per-connection identity scoping (DataSourceService._resolve_catalog_scope)
        without this model method having to know anything about auth policies.
        """
        # Use provided session or try to get from object
        session = db or object_session(self)
        if not isinstance(session, AsyncSession):
            raise RuntimeError("An async database session is required")
            
        # Load the data source with its tables and connection info
        from app.models.connection_table import ConnectionTable
        stmt = select(DataSource).where(DataSource.id == self.id).options(
            selectinload(DataSource.tables)
            .selectinload(DataSourceTable.connection_table)
            .selectinload(ConnectionTable.connection)
        )
        result = await session.execute(stmt)
        data_source = result.scalar_one()
        
        tables = []
        # Prepare stats if requested
        stats_map = {}
        if with_stats:
            from app.models.table_stats import TableStats
            stats_rows = await session.execute(
                select(TableStats).where(
                    TableStats.report_id == None,
                    TableStats.data_source_id == self.id,
                )
            )
            stats_rows = stats_rows.scalars().all()
            for s in stats_rows:
                stats_map[(s.table_fqn or '').lower()] = s

        scored: list[tuple[float, Table]] = []
        for table in data_source.tables:
            if not include_inactive and not table.is_active:
                continue
            if visible_table_ids is not None and str(table.id) not in visible_table_ids:
                continue
                
            # Agent-facing reads (active only) drop the columns the agent
            # manager hid; the management view (include_inactive) shows every
            # column so they can be toggled back on.
            excluded = None if include_inactive else table.excluded_columns
            columns = [
                TableColumn(name=col["name"], dtype=col.get("dtype", "unknown"))
                for col in filter_columns(table.columns, excluded)
            ]
            
            # Extract connection info from relationship
            conn_id = None
            conn_name = None
            conn_type = None
            if table.connection_table and table.connection_table.connection:
                conn = table.connection_table.connection
                conn_id = str(conn.id)
                conn_name = conn.name
                conn_type = conn.type

            tbl = Table(
                id=str(table.id),  # Include table ID for mention service
                name=table.name,
                columns=columns,
                pks=filter_columns(table.pks, excluded),
                fks=filter_fks(table.fks, excluded),
                excluded_columns=table.excluded_columns or None,
                is_active=table.is_active,
                metadata_json=table.metadata_json,
                # Connection info (for multi-connection support)
                connection_id=conn_id,
                connection_name=conn_name,
                connection_type=conn_type,
                # expose structural metrics so callers (UI) can render centrality/related stats
                centrality_score=float(getattr(table, 'centrality_score', 0.0) or 0.0),
                richness=getattr(table, 'richness', None),
                degree_in=getattr(table, 'degree_in', None),
                degree_out=getattr(table, 'degree_out', None),
                entity_like=getattr(table, 'entity_like', None),
            )
            if with_stats:
                key = (table.name or '').lower()
                s = stats_map.get(key)
                # Compute simple score and attach stats if present
                if s:
                    usage_count = int(s.usage_count or 0)
                    success_count = int(s.success_count or 0)
                    failure_count = int(s.failure_count or 0)
                    weighted_usage_count = float(s.weighted_usage_count or 0.0)
                    pos_feedback_count = int(s.pos_feedback_count or 0)
                    neg_feedback_count = int(s.neg_feedback_count or 0)
                    last_used_at = s.last_used_at.isoformat() if s.last_used_at else None
                    last_feedback_at = s.last_feedback_at.isoformat() if s.last_feedback_at else None
                    success_rate = (success_count / max(1, usage_count)) if usage_count > 0 else 0.0
                    from datetime import datetime, timezone
                    now = datetime.now(timezone.utc)
                    if s.last_used_at:
                        age_days = max(0.0, (now - s.last_used_at.replace(tzinfo=timezone.utc)).total_seconds() / 86400.0)
                    else:
                        age_days = 365.0
                    recency = pow(2.718281828, -age_days / 14.0)
                    usage_signal = (weighted_usage_count)**0.5
                    feedback_signal = (float(s.weighted_pos_feedback or 0.0) - float(s.weighted_neg_feedback or 0.0))
                    structural_signal = (float(table.centrality_score or 0.0) + float(table.richness or 0.0) + (0.5 if table.entity_like else 0.0))
                    score = 0.35 * (usage_signal * recency) + 0.25 * success_rate + 0.2 * feedback_signal + 0.2 * structural_signal - 0.2 * (failure_count**0.5)
                    tbl.usage_count = usage_count
                    tbl.success_count = success_count
                    tbl.failure_count = failure_count
                    tbl.weighted_usage_count = weighted_usage_count
                    tbl.pos_feedback_count = pos_feedback_count
                    tbl.neg_feedback_count = neg_feedback_count
                    tbl.last_used_at = last_used_at
                    tbl.last_feedback_at = last_feedback_at
                    tbl.success_rate = round(success_rate, 4)
                    tbl.score = float(round(score, 6))
                    scored.append((tbl.score or 0.0, tbl))
                else:
                    structural_signal = (float(table.centrality_score or 0.0) + float(table.richness or 0.0) + (0.5 if table.entity_like else 0.0))
                    score = 0.1 * structural_signal
                    # Default usage metrics to zero when stats are absent
                    tbl.usage_count = 0
                    tbl.success_count = 0
                    tbl.failure_count = 0
                    tbl.weighted_usage_count = 0.0
                    tbl.score = float(round(score, 6))
                    scored.append((tbl.score or 0.0, tbl))
            else:
                tables.append(tbl)

        if with_stats:
            scored.sort(key=lambda x: x[0], reverse=True)
            tables = [t for (_, t) in scored]
            if top_k is not None and top_k > 0:
                tables = tables[:top_k]
            
        return tables

    async def prompt_schema(self, db: AsyncSession = None, prompt_content = None, with_stats: bool = False, top_k: int | None = None) -> str:
        """
        Get the database schema information using TableFormatter.
        Returns a formatted string suitable for prompts.
        
        If prompt_content is provided, also includes relevant resources based on the prompt.
        """
        from app.ai.prompt_formatters import TableFormatter
        # Pass the session to get_schemas
        tables = await self.get_schemas(db=db, with_stats=with_stats, top_k=top_k)
        schema_str = TableFormatter(tables).table_str
        
        #resource_context = await self.get_resources(db, prompt_content)
        #if resource_context:
            #schema_str += f"\n\n{resource_context}"
                
        return schema_str
    
    async def get_resources(self, db: AsyncSession, prompt_content) -> str:
        """
        Get relevant metadata resources associated with this data source based on the prompt.
        Uses ResourceContextBuilder to extract and filter resources.
        """
        # Import here to avoid circular dependency
        from app.ai.context.builders.resource_context_builder import ResourceContextBuilder
        
        # Create a ResourceContextBuilder instance
        context_builder = ResourceContextBuilder(db, [self], prompt_content)
        # Build context for just this data source
        return await context_builder.build([self])
    
    def is_available_in(self, channel: str | None) -> bool:
        """Whether this agent may be queried from the given channel.

        ``channel`` is an external channel type (e.g. ``"slack"``, ``"teams"``,
        ``"mcp"``). ``None`` means an internal/web context that is never gated by
        channel availability. Defaults to available unless the agent's
        ``channel_availability`` map explicitly turns that channel off.
        """
        if not channel:
            return True
        mapping = self.channel_availability
        if not isinstance(mapping, dict):
            return True
        return mapping.get(channel, True) is not False

    def has_membership(self, user_id: str) -> bool:
        """
        Check if a user has explicit membership to this data source.
        This is separate from permissions - just checks membership.
        """
        for membership in self.memberships:
            if (membership.principal_type == "user" and 
                membership.principal_id == user_id):
                return True
        return False
    
    async def has_membership_async(self, user_id: str, db):
        """
        Async version of has_membership that checks memberships from database.
        Use this when memberships might not be loaded.
        """
        from app.models.data_source_membership import DataSourceMembership, PRINCIPAL_TYPE_USER
        from sqlalchemy import select
        
        stmt = select(DataSourceMembership).where(
            DataSourceMembership.data_source_id == self.id,
            DataSourceMembership.principal_type == PRINCIPAL_TYPE_USER,
            DataSourceMembership.principal_id == user_id
        )
        result = await db.execute(stmt)
        membership = result.scalar_one_or_none()
        
        return membership is not None

from app.models.former_names import track_former_names  # noqa: E402

track_former_names(DataSource)
