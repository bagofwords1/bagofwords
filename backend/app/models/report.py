from datetime import datetime
from sqlalchemy import Column, String, ForeignKey, Boolean, JSON, DateTime, Table
from sqlalchemy.orm import relationship
from app.models.base import Base, BaseSchema


from app.models.report_data_source_association import report_data_source_association  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (report_data_source_association)
from app.models.dashboard_layout_version import DashboardLayoutVersion  # noqa: F401
from app.models.report_share import ReportShare  # noqa: F401
from app.models.report_star import ReportStar  # noqa: F401
from app.models.project import Project  # noqa: F401

class ReportAdditionalFolder(Base):
    __tablename__ = "report_additional_folders"
    report_id = Column(String(36), ForeignKey("reports.id", ondelete="CASCADE"), primary_key=True)
    folder_id = Column(String(36), primary_key=True)


def report_folder_ids(report):
    primary = getattr(report, "agent_folder_id", None)
    if not primary:
        return []
    return [primary, *(row.folder_id for row in getattr(report, "additional_folders", ()))]


class Report(BaseSchema):
    __tablename__ = 'reports'
    eval_target_ids = Column(JSON, nullable=True)
    agent_folder_id = Column(String(36), nullable=True)

    additional_folders = relationship(ReportAdditionalFolder, lazy="selectin", cascade="all, delete-orphan",
                                      order_by=ReportAdditionalFolder.folder_id)

    def set_scope_folders(self, ids):
        self.agent_folder_id = ids[0] if ids else None
        existing = {row.folder_id: row for row in self.additional_folders}
        self.additional_folders = [existing.get(fid) or ReportAdditionalFolder(folder_id=fid) for fid in ids[1:]]

    title = Column(String, index=True, nullable=False, unique=False, default="")
    slug = Column(String, index=True, nullable=False, unique=True)
    status = Column(String, nullable=False, default='draft')
    report_type = Column(String, nullable=False, default='regular', index=True)
    theme_name = Column(String, nullable=True, default=None)
    theme_overrides = Column(JSON, nullable=True, default=dict)
    mode = Column(String, nullable=False, default='chat')  # 'chat' | 'training'
    # Trusted provenance for monitoring data, including prose and derived artifacts.
    bow_source_access = Column(JSON, nullable=True)
    # Report-level LLM override. Soft reference to llm_models.id (no FK, same
    # convention as prompt.model_id / membership.default_llm_model_id): a stale
    # value — model disabled/restricted/deleted after being picked, or set by a
    # teammate with access the current user lacks — degrades silently to the
    # user/org default at resolve time and never breaks chat. null = fall back
    # to the user preference, then the org default. Precedence when running a
    # completion: prompt.model_id (explicit per-message) > report.model_id >
    # user default > org default.
    model_id = Column(String(36), nullable=True)
    # Report-level reasoning effort, picked with the model in the composer and
    # stored beside it. null = Default (the model's own default / trigger
    # words). Each turn also records its effort on completion.prompt.
    reasoning_effort = Column(String(16), nullable=True)
    # The harness picked for this conversation (app/models/harness.py). Soft
    # reference like model_id: a deleted or no longer usable harness is
    # ignored at run time and the run falls back to the one that applies.
    # Precedence: prompt.harness_id > report.harness_id > the agents' harness
    # > the organization's default harness.
    harness_id = Column(String(36), nullable=True)
    # Permission mode for tool calls in this report's runs (auto | ask |
    # allow_all); null = the org default. See app/services/tool_permission_mode.py.
    permission_mode = Column(String(16), nullable=True)
    # Per-conversation opt-outs for API integrations (see
    # app.schemas.report_api_settings). null / missing = the org setting
    # decides; False = off for every turn on this report, including the turns
    # the agent continues on its own (sub-agents, fan-in, wait wakes, steers,
    # eval wakes, check-ins). They can only switch things off.
    follow_ups = Column(Boolean, nullable=True)
    suggest_instructions = Column(Boolean, nullable=True)
    tools = Column(JSON, nullable=True)  # {public tool key: false}
    
    # Sharing visibility: 'none' | 'shared' | 'internal' | 'public'
    # 'none' = only owner, 'shared' = specific users, 'internal' = org, 'public' = anyone
    artifact_visibility = Column(String, nullable=False, default='none', server_default='none')
    conversation_visibility = Column(String, nullable=False, default='none', server_default='none')
    # Whether the shared conversation /c/{token} carries the code its data steps
    # ran and the rows they returned. Unlike include_data_tab this is a data
    # boundary: off, the public payload is built without them.
    conversation_include_data = Column(Boolean, nullable=False, default=False, server_default='0')

    # Agent focus (subset of the attached data_sources whose FULL schema is
    # rendered into the planner context). null/empty = no explicit focus: the
    # planner renders all attached agents when few, or auto-seeds a focus from
    # per-user usage when many (see agent_v2 schema assembly). Written by the
    # set_report_agents tool and the prompt-box focus selector; the attached
    # roster (report.data_sources) always stays visible as a thin index.
    focused_data_source_ids = Column(JSON, nullable=True, default=None)

    # Whose data-source credentials a shared-artifact viewer's "Run" uses:
    # 'viewer' = the viewer's own credentials, 'creator' = on behalf of the
    # report owner. Results always land in the viewer's step_user_results
    # rows — never in the shared Step.data snapshot.
    shared_run_identity = Column(String, nullable=False, default='viewer', server_default='viewer')

    # Show the Data tab (the per-query execution history behind the report) to
    # viewers of the shared artifact page /r/{id}. Artifact sharing only.
    # Display-only: the public queries/step endpoints serve the same payload
    # either way, because they also feed the artifact iframe itself — hiding
    # the tab is a presentation choice, not a data boundary.
    include_data_tab = Column(Boolean, nullable=False, default=True, server_default='1')

    # The per-object provenance popover (the ⓘ on each widget, showing its
    # Data / Code / Calculation) on the shared artifact page. Off by default;
    # owners turn it on per dashboard in settings. Display-only like the Data
    # tab — it exposes nothing the artifact iframe isn't already served.
    show_widget_info = Column(Boolean, nullable=False, default=False, server_default='0')

    # Chat on the shared artifact page /r/{id}. Off by default; only meaningful
    # while artifact_visibility != 'none'. Viewer conversations never touch this
    # report's own transcript — each viewer gets a hidden child report
    # (report_type='artifact_chat', forked_from_id=this) holding their thread.
    artifact_chat_enabled = Column(Boolean, nullable=False, default=False, server_default='0')
    # Which agents (data sources) artifact-page chat may query, chosen by the
    # owner. null = inherit this report's attached roster; [] = no agents
    # (answers come from the artifact's own data only); a list = explicit
    # subset. Never Auto: a viewer's chat can only narrow from here — the
    # effective set is this ∩ the viewer's own accessible agents.
    artifact_chat_data_source_ids = Column(JSON, nullable=True, default=None)
    # Default LLM for artifact-page chat, chosen by the owner. null = inherit
    # this report's own model_id; 'org_default' = the organization default
    # (nothing pinned); else an llm_models id. Applied to each
    # viewer's chat report on every message, so owner edits take effect at once;
    # a viewer who cannot use the model falls back to their own default.
    artifact_chat_model_id = Column(String(36), nullable=True, default=None)

    cron_schedule = Column(String, nullable=True)
    # Rerun the artifact's queries when a viewer opens the shared report page
    # (/r/{id}). Independent of cron_schedule — a report can refresh on view
    # without being on a schedule, and turning the schedule off must not
    # silently disable this. Rate limiting is the hardcoded staleness gate in
    # ReportService.refresh_on_view_rerun (see REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS):
    # because the interval is not owner-configurable, the gate doubles as the
    # ceiling — at most one rerun per report per interval regardless of traffic.
    # Default ON: artifacts open on fresh data unless the owner opts out (or
    # picks a recurring schedule — the UI treats the modes as exclusive).
    refresh_on_view = Column(Boolean, nullable=False, default=True, server_default='1')
    last_run_at = Column(DateTime, nullable=True, default=None)
    # Last conversation activity: bumped when a new user message is created and
    # when an agent turn finalizes. Distinct from `updated_at` (which bumps on any
    # report-row metadata edit) so the report list can sort by real chat activity.
    # See ReportService.get_reports ordering and the bump points in
    # completion_service / agent_v2.
    last_activity_at = Column(DateTime, nullable=True, default=datetime.utcnow, index=True)
    # Subscribers notified after each scheduled rerun
    # Format: [{"type": "user", "id": "..."}, {"type": "email", "address": "..."}]
    notification_subscribers = Column(JSON, nullable=True, default=None)
    
    # Conversation sharing (separate from dashboard publishing)
    conversation_share_token = Column(String, nullable=True, unique=True, index=True)
    conversation_share_enabled = Column(Boolean, default=False, nullable=False)

    # Fork lineage
    forked_from_id = Column(String(36), ForeignKey('reports.id'), nullable=True, index=True)
    # A fork from a published dashboard's page (dashfc07): the dashboard, not
    # the owner's conversation (forked_from_id stays empty for it).
    forked_from_artifact_id = Column(String(36), ForeignKey('artifacts.id', name='fk_reports_forked_from_artifact_id',
                                                            ondelete='SET NULL'), nullable=True, index=True)
    forked_from = relationship("Report", remote_side="Report.id", lazy="selectin")

    # Project membership (shared folder). NULL = personal root list. Moving a
    # report between projects is just an update of this column.
    project_id = Column(String(36), ForeignKey('projects.id'), nullable=True, index=True)

    # A viewer's chat thread (report_type='artifact_chat') records the
    # dashboard it was opened from (dashfc01; not read yet).
    source_artifact_id = Column(String(36), ForeignKey('artifacts.id', name='fk_reports_source_artifact_id'),
                                nullable=True, index=True)
    project = relationship("Project", back_populates="reports", lazy="joined")  # to-one: fold into parent query

    user_id = Column(String(36), ForeignKey('users.id'), nullable=False, index=True)
    user = relationship("User", back_populates="reports", lazy="joined")  # to-one: fold into parent query

    organization_id = Column(String(36), ForeignKey('organizations.id'), nullable=False, index=True)
    organization = relationship("Organization", back_populates="reports")

    external_platform_id = Column(String(36), ForeignKey('external_platforms.id'), nullable=True, index=True, default=None)
    # The outside application this conversation was started through (a host
    # application or an OAuth app; app/core/request_origin.py). Null: in BOW.
    origin_app_type = Column(String(16), nullable=True)
    origin_app_id = Column(String(36), nullable=True, index=True)
    external_platform = relationship("ExternalPlatform", back_populates="reports", lazy="joined")  # to-one: fold into parent query

    # Trigger provenance: set when this report was spawned by a standalone
    # trigger webhook delivery. Plain string (no FK constraint) to avoid a
    # circular FK with webhooks.report_id; powers the ⚡ origin indicator and
    # per-trigger run history.
    webhook_id = Column(String(36), nullable=True, index=True, default=None)
    # Scheduled-run provenance: set when this report was spawned by a
    # scheduled prompt with spawn_new_report routing (report per run). Plain
    # string like webhook_id; powers the 🕐 origin indicator.
    scheduled_prompt_id = Column(String(36), nullable=True, index=True, default=None)

    # Set when a watch started this session (its prompt, after a trip).
    watch_id = Column(String(36), nullable=True, index=True, default=None)

    widgets = relationship("Widget", back_populates="report", lazy="selectin")
    text_widgets = relationship("TextWidget", back_populates="report", lazy="selectin")
    completions = relationship("Completion", back_populates="report", lazy="selectin")
    dashboard_layout_versions = relationship("DashboardLayoutVersion", back_populates="report", lazy="selectin")
    files = relationship("File", secondary="report_file_association", back_populates="reports", lazy="selectin")
    data_sources = relationship(
        "DataSource", 
        secondary="report_data_source_association", 
        back_populates="reports", 
        lazy="selectin", 
        overlaps="git_repository,organization"
    )
    queries = relationship("Query", back_populates="report", lazy="selectin")
    visualizations = relationship("Visualization", back_populates="report", lazy="selectin")
    # Parent Artifact rows (identity: mode + title), NOT versions — cheap to
    # selectin-load. Version rows hang off `artifact_versions` and are only
    # loaded on explicit request (their content JSON can be ~100kB each).
    artifacts = relationship("Artifact", back_populates="report", lazy="selectin",
                             foreign_keys="Artifact.report_id")
    artifact_versions = relationship("ArtifactVersion", back_populates="report", lazy="select")
    scheduled_prompts = relationship("ScheduledPrompt", back_populates="report", lazy="selectin")
    shares = relationship("ReportShare", back_populates="report", lazy="selectin")
    stars = relationship("ReportStar", back_populates="report", lazy="selectin")


# Agent IDs survive agent deletion so historical output fails closed.
folder_report_sources = Table(
    "folder_report_sources", Base.metadata,
    Column("report_id", String(36), ForeignKey("reports.id", ondelete="CASCADE"), primary_key=True),
    Column("agent_id", String(36), primary_key=True),
)

folder_report_knowledge = Table(
    "folder_report_knowledge", Base.metadata,
    Column("report_id", String(36), ForeignKey("reports.id", ondelete="CASCADE"), primary_key=True),
    Column("folder_id", String(36), primary_key=True),
    Column("kind", String(16), primary_key=True),
    Column("item_id", String(36), primary_key=True),
)
