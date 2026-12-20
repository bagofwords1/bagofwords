from pydantic import BaseModel, Field, field_validator

from app.utils.reasoning_effort import normalize_effort
from app.utils.request_metadata import validate_request_metadata
from typing import Optional, List, Dict, Any, Literal
from datetime import datetime

from .widget_schema import WidgetSchema
from .step_schema import StepSchema
from .tool_execution_schema import ToolExecutionSchema
from .agent_execution_schema import PlanDecisionReducedSchema
from .visualization_schema import VisualizationSchema
from .completion_feedback_schema import CompletionFeedbackSchema
from .file_schema import FileSchema


class ToolExecutionDataSourceSchema(BaseModel):
    """Lightweight data source info for display in tool execution UI.

    Rides along with every tool execution in every view — the report page, the
    shared ``/c/{token}`` page and the report summary — which is why the data
    tools read their icon from here rather than from a page-level prop the
    shared views never passed.
    """
    id: str
    name: Optional[str] = None
    type: Optional[str] = None  # connection type e.g. 'postgres', 'bigquery'
    # Resolved display icon ("emoji:<grapheme>" | "type:<key>" | None), from
    # app.schemas.agent_icon — the same token the agents list and report payload
    # carry, so one agent draws one icon everywhere.
    icon_token: Optional[str] = None


class ToolExecutionUISchema(ToolExecutionSchema):
    """UI-focused tool execution with embedded created artifacts when available."""
    created_widget: Optional[WidgetSchema] = None
    created_step: Optional[StepSchema] = None
    created_visualizations: Optional[list[VisualizationSchema]] = None
    data_sources: Optional[list[ToolExecutionDataSourceSchema]] = None
    # Running tool waiting on (or past) a user review: pending|approved|denied|expired.
    # Lets a reload rebuild the approval card the live stream showed.
    review_state: Optional[str] = None
    confirmation: Optional[Dict[str, Any]] = None
    progress_stage: Optional[str] = None


class ArtifactChangeSchema(BaseModel):
    """Delta describing incremental updates to a step/widget during this block (optional)."""
    type: Literal["step", "widget", "visualization"]
    step_id: Optional[str] = None
    widget_id: Optional[str] = None
    visualization_id: Optional[str] = None
    revision: Optional[int] = None
    partial: Optional[bool] = True
    changed_fields: List[str] = []
    fields: Dict[str, Any] = {}


class BlockTextDeltaSchema(BaseModel):
    """Tiny text delta for progressive token/char streaming on a block field."""
    block_id: str
    field: Literal["reasoning", "content"]
    text: str
    token_index: Optional[int] = None
    is_final_chunk: Optional[bool] = None

class PromptSchema(BaseModel):
    content: str = ""
    widget_id: Optional[str] = None
    step_id: Optional[str] = None
    mentions: Optional[List[dict]] = None
    # Files already in this report to attach to this turn (Rerun of an earlier
    # prompt re-sends its attachments). Ids not linked to the report are ignored.
    # A list (even empty) means the turn names its attachments: it then does not
    # claim images waiting in the composer. None: an ordinary send, which does.
    file_ids: Optional[List[str]] = None
    # The dashboard version open in the conversation's editor (collab01):
    # the next edit builds on it, even when the conversation holds a newer
    # one. None: the newest, as before.
    artifact_version_id: Optional[str] = None
    mode: Optional[str] = 'chat'
    model_id: Optional[str] = None
    # Harness for this turn. Resolution: per-message > the conversation's pick
    # > the agents' harness > the organization's default (harness_service).
    # The stored prompt records the harness the turn actually ran with.
    harness_id: Optional[str] = None
    platform: Optional[str] = None  # 'excel', 'slack', 'teams', etc. None = web
    platform_context: Optional[Dict[str, Any]] = None  # Platform-specific context (e.g. Excel selection data)
    # Per-completion reasoning effort (the model picker's level). Resolution:
    #   per-completion > report level > trigger words > LLMModel.config default > off
    # None = Default. Each provider client clamps it to what the model accepts.
    # Internal continuation context; only honored on machine-triggered turns.
    response_locale: Optional[str] = None
    response_parent_completion_id: Optional[str] = None
    response_original_request: Optional[str] = None
    reasoning_effort: Optional[str] = None  # off|minimal|low|medium|high|xhigh|max
    # Free-form values the calling app attaches to this question (e.g. its chat
    # id). Stored with the completion; merged into MCP tool-call metadata on
    # connections with Dynamic params on. Never shown to the LLM. See
    # app.utils.request_metadata.
    metadata: Optional[Dict[str, Any]] = None
    # Set only on the hidden head completion of a sub-agent (mode='subagent'):
    # the sub_agents row this child run reports to. See app.models.sub_agent.
    sub_agent_id: Optional[str] = None
    # Per-request opt-outs for end-of-turn extras an API caller may not render.
    # They can only turn things off: False skips it for this turn; None/True
    # leaves the org setting in charge (never turns on what the org disabled).
    follow_ups: Optional[bool] = None  # suggested next questions (completion.follow_ups)
    suggest_instructions: Optional[bool] = None  # knowledge harness (draft instruction suggestions)
    # Source markers in the answer ({{cite:…}} / {{show:…}}, app/ai/citations.py).
    # False: the answer is plain prose, with no markers and no citations
    # (for a caller that shows the text as is). None/True: the default for
    # the surface (the web report and the API cite).
    citations: Optional[bool] = None

    @field_validator("reasoning_effort", mode="before")
    @classmethod
    def _validate_reasoning_effort(cls, v):
        return normalize_effort(v)

    @field_validator("metadata")
    @classmethod
    def _validate_metadata(cls, v):
        return validate_request_metadata(v)

    class Config:
        from_attributes = True

class CompletionBase(BaseModel):
    prompt: Optional[PromptSchema]

class CompletionCreate(CompletionBase):
    stream: Optional[bool] = False
    # Explicit queue mode: enqueue immediately; the dispatcher starts it when idle.
    queue: Optional[bool] = False
    # Opt-in for clients that can accept a queued JSON receipt if a concurrent
    # parent starts before their normal direct/SSE request claims the report.
    queue_if_busy: bool = False


class CompactionStateSchema(BaseModel):
    tokens_compacted_total: int = 0
    covered_turns: int = 0
    last_compaction_at: Optional[str] = None
    can_compact: bool = False
    # Fold boundary: the transcript renders the compaction divider directly
    # after this completion (state-derived — there are no divider rows).
    covers_until_completion_id: Optional[str] = None
    # Last compaction outcome: method (llm | llm_retry | fallback), whether
    # the summary is a deterministic fallback, and history tokens it folded
    # (before) vs. the summary that replaced them (after).
    last_method: Optional[str] = None
    degraded: bool = False
    last_tokens_before: Optional[int] = None
    last_tokens_after: Optional[int] = None
    # /clear boundaries, oldest first: {completion_id (hard context cutoff),
    # anchor_completion_id (the transcript divider renders after it),
    # cleared_at}. Nothing at or before the newest one reaches the agent.
    clear_boundaries: List[Dict[str, Any]] = Field(default_factory=list)


class CompletionContextEstimateSchema(BaseModel):
    model_id: str
    model_name: Optional[str] = None
    prompt_tokens: int
    model_limit: Optional[int] = None
    remaining_tokens: Optional[int] = None
    near_limit: bool = False
    context_usage_pct: Optional[float] = None
    compaction: Optional[CompactionStateSchema] = None


class CompletionBlockV2Schema(BaseModel):
    id: str
    completion_id: str
    agent_execution_id: Optional[str]

    # Ordering
    seq: Optional[int] = None
    block_index: int
    loop_index: Optional[int]

    # Phase tag (e.g. 'knowledge_harness'); None for regular main-loop blocks
    phase: Optional[str] = None

    # Render fields
    title: str
    status: str  # in_progress | completed | error | planning
    icon: Optional[str]
    content: Optional[str]
    reasoning: Optional[str]

    # Source objects
    plan_decision: Optional[PlanDecisionReducedSchema] = None
    tool_execution: Optional[ToolExecutionUISchema] = None

    # Optional artifact deltas for progressive UIs
    artifact_changes: Optional[List[ArtifactChangeSchema]] = None

    # Timing
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    duration_ms: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class CitationSchema(BaseModel):
    """A source the answer's markers name (app.ai.citations.resolve_citations).

    The answer text keeps its markers as written: ``{{cite:<id>}}`` after the
    sentence a source backs (optionally ``page="N"``), and ``{{show:<id>}}`` on
    a line of its own where the result itself belongs. To render them, replace
    each marker whose id is in some entry's ``marker_ids`` (with ``[number]``,
    a link, a chart …) and remove every other marker: one that names nothing
    is never shown.
    """
    number: int  # 1, 2, … in order of first mention in this completion
    type: Literal["visualization", "file"]
    id: str  # full visualization id, or file id
    title: Optional[str] = None  # visualization title, or file name
    marker_ids: List[str] = []  # the ids as written in the markers naming it
    pages: List[int] = []  # pages cited on a file the agent read
    shown: bool = False  # a {{show:…}} figure of it is in the text


class CompletionV2Schema(BaseModel):
    id: str
    role: str
    status: str
    model: str
    turn_index: int
    parent_id: Optional[str]
    report_id: str
    # 'steering' for user messages injected into a running completion
    message_type: Optional[str] = None
    # Steering rows: when the agent picked the steer up and the first loop step
    # that acted on it (render above the first block with loop_index >= it).
    # None while pending or never picked up.
    steering_applied_at: Optional[datetime] = None
    steering_loop_index: Optional[int] = None

    agent_execution_id: Optional[str] = None
    # Wall-clock time of the agent execution behind this completion, stamped when
    # the run finishes (AgentExecution.total_duration_ms). None while in progress.
    total_duration_ms: Optional[float] = None

    prompt: Optional[Dict[str, Any]] = None

    completion_blocks: List[CompletionBlockV2Schema] = []

    # Final artifacts for quick render
    created_widgets: List[WidgetSchema] = []
    created_steps: List[StepSchema] = []
    created_visualizations: List[VisualizationSchema] = []

    # Files attached to this completion (images, etc.)
    files: List[FileSchema] = []

    # Small summary for UI
    summary: Dict[str, Any] = {}

    # Suggested instructions produced during this agent execution (optional, outside blocks)
    instruction_suggestions: Optional[List[Dict[str, Any]]] = None

    # Suggested follow-up questions (web sessions only). Persisted on the
    # completion; also delivered live via the `completion.follow_ups` SSE event.
    follow_ups: Optional[List[str]] = None

    # Sources the answer cites, numbered (assistant completions; [] when it
    # cites nothing; None on user rows). Also sent live as the
    # `completion.citations` SSE event, before `completion.finished`.
    citations: Optional[List[CitationSchema]] = None

    # Instructions loaded into context during this completion (for UI indicator)
    loaded_instructions: Optional[List[Dict[str, Any]]] = None

    # Knowledge-harness build associated with this completion (if any).
    # Shape: { id, build_number, status, is_main } — authoritative build state
    # so KnowledgeGroup can render publish state without local caches.
    knowledge_harness_build: Optional[Dict[str, Any]] = None

    # Feedback - pre-loaded to avoid N+1 API calls
    feedback_score: int = 0  # Legacy aggregate score from Completion model
    user_feedback: Optional[CompletionFeedbackSchema] = None  # Current user's feedback if any

    # Control & timing
    sigkill: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    # Scheduled prompt
    scheduled_prompt_id: Optional[str] = None

    # Webhook provenance (for compact event-entry rendering + source badge)
    webhook_id: Optional[str] = None
    external_platform: Optional[str] = None
    # Machine-turn provenance ('eval_run', 'wait', ...) for event entries.
    trigger_source: Optional[str] = None

    # Marker rows (context_compaction, error, …) need the type for special rendering
    message_type: Optional[str] = None

    # Fork summary fields
    is_fork_summary: Optional[str] = None
    source_report_id: Optional[str] = None
    fork_asset_refs: Optional[List[Dict[str, Any]]] = None
    completion: Optional[Dict[str, Any]] = None  # raw completion content for fork summary rendering

    class Config:
        from_attributes = True


class CompletionsV2Response(BaseModel):
    report_id: str
    busy_completion_id: Optional[str] = None
    completions: List[CompletionV2Schema]
    total_completions: int
    total_blocks: int
    total_widgets_created: int
    total_steps_created: int
    earliest_completion: Optional[datetime] = None
    latest_completion: Optional[datetime] = None
    # Cursor pagination. next_before is an opaque cursor ("<ISO8601>~<completion id>")
    # the client echoes back verbatim as the `before` query param.
    has_more: bool = False
    next_before: Optional[str] = None
    # Rolling-compaction state so the transcript can place the divider on load
    compaction: Optional[CompactionStateSchema] = None


class CompletionSearchHit(BaseModel):
    """One message matched by GET /reports/{id}/completions/search."""
    completion_id: str
    role: str
    created_at: datetime
    # Redacted window of the message text around the first match.
    snippet: str
    # The message's position, in the `next_before` format ("<ISO8601>~<id>").
    cursor: str


class CompactContextRequest(BaseModel):
    """Optional body for POST /context/compact (the composer's /compact)."""
    # Focus for the summary: "/compact focus on the churn numbers".
    instructions: Optional[str] = Field(default=None, max_length=800)
    # User exchanges kept verbatim ("/compact keep 4"); default 2.
    keep: Optional[int] = Field(default=None, ge=1, le=20)
