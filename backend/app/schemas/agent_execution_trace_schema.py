from pydantic import BaseModel
from typing import List, Optional, Any, Dict

from .base import OptionalUTCDatetime
from .agent_execution_schema import AgentExecutionSchema, ContextSnapshotSchema
from .completion_v2_schema import CompletionBlockV2Schema
from .completion_feedback_schema import CompletionFeedbackSchema
from .build_schema import InstructionBuildSchema


class IterationTimingSchema(BaseModel):
    loop_index: Optional[int] = None
    block_index: Optional[int] = None
    llm_ms: Optional[float] = None
    tool_name: Optional[str] = None
    tool_ms: Optional[float] = None
    sub_timings: Optional[Dict[str, Any]] = None


class TimingBreakdownSchema(BaseModel):
    setup_ms: Optional[float] = None
    total_duration_ms: Optional[float] = None
    total_tool_ms: Optional[float] = None
    total_llm_ms: Optional[float] = None
    total_db_ms: Optional[float] = None
    iterations: List[IterationTimingSchema] = []


class RunModelUsageSchema(BaseModel):
    """One model's share of a run, from its llm_usage_records. Input tokens
    include cache reads/writes for every provider (the bow.runs convention)."""
    model_id: str
    provider: Optional[str] = None
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    # Auto routing ran these calls instead of baseline_model_id (a model id).
    # False for calls on the baseline itself, e.g. after an escalation.
    routed: bool = False
    baseline_model_id: Optional[str] = None


class RunAgentSchema(BaseModel):
    """An agent (data source) the run drew on, with what DataSourceIcon needs."""
    id: str
    name: str
    type: Optional[str] = None
    connector_key: Optional[str] = None
    icon: Optional[str] = None


class AgentExecutionTraceResponse(BaseModel):
    folder_name: Optional[str] = None
    folder_names: List[str] = []
    # Agents the run really worked with, by name (calls that succeeded).
    used_agents: List[str] = []
    # Agents it was focused on when it started and when it ended, by name.
    # [] = no focus; None = not recorded (an older run).
    focus_start: Optional[List[str]] = None
    focus_end: Optional[List[str]] = None
    # The run's agents by the diagnosis rule: the report's pinned agents for an
    # ordinary run, the agents a folder run actually used.
    agents: List[RunAgentSchema] = []
    agent_execution: AgentExecutionSchema
    completion_blocks: List[CompletionBlockV2Schema]
    head_prompt_snippet: Optional[str] = None
    head_context_snapshot: Optional[ContextSnapshotSchema] = None
    latest_feedback: Optional[CompletionFeedbackSchema] = None
    build: Optional[InstructionBuildSchema] = None
    timing_breakdown: Optional[TimingBreakdownSchema] = None
    # Every model the run called, largest share first. Empty for runs from
    # before per-call usage attribution: the UI shows the model as unknown.
    models: List[RunModelUsageSchema] = []
    # False when no agent step was planned: a check stopped the run, so the
    # models above only answered checks or did housekeeping, and none of them is
    # the run's agent model. None when the run has no usage records to tell by.
    agent_ran: Optional[bool] = None
    # Auto routing was on for this run (any of its calls was recorded routed).
    auto_routed: bool = False
    # The run used a private connection and belongs to someone else: blocks
    # keep which tool ran, its status and timing; the prompt, answer,
    # reasoning, tool arguments and results, and the context are withheld.
    content_withheld: bool = False
    # The viewer may reveal it (org setting on + full admin); each reveal is audited.
    can_reveal: bool = False


class TurnMemoryItemSchema(BaseModel):
    handle: Optional[str] = None
    dated: Optional[bool] = None
    tier: Optional[str] = None  # always | matched (injected entries)
    tool: Optional[str] = None  # create_memory | edit_memory | search_memory
    action: Optional[str] = None
    code: Optional[str] = None  # refusal code
    success: Optional[bool] = None
    text: Optional[str] = None  # owner only


class TurnMemorySchema(BaseModel):
    owner_view: bool = False
    chars: int = 0
    total_entries: int = 0
    hidden: int = 0
    injected: List[TurnMemoryItemSchema] = []
    tool_calls: List[TurnMemoryItemSchema] = []
    refusals: List[TurnMemoryItemSchema] = []


class ConversationTurnSchema(BaseModel):
    """One user→assistant turn in a report conversation, with diagnosis badges.

    Used by the conversation-first trace modal: the left rail renders these
    turns in order; selecting one lazy-loads the full per-turn trace via the
    existing agent_execution trace endpoint (keyed by ``agent_execution_id``).
    """
    # User side
    user_completion_id: Optional[str] = None
    user_prompt: Optional[str] = None
    role: str = "user"  # 'user' | 'external'
    # Machine turns (wait wake, eval run, agent check-in, …) carry the source
    # of the hidden trigger; null for a human turn.
    trigger_source: Optional[str] = None
    # For trigger_source='checkin': the agent_checkins row this run belongs to.
    checkin_id: Optional[str] = None
    # Sub-agent child runs (trigger_source='sub_agent'): the parent run and
    # the delegate tool call that launched it, plus the sub-agent's brief
    # (title, profile, wave, outcome, status, exit reason). The modal nests
    # these under the parent turn instead of listing them as turns.
    parent_agent_execution_id: Optional[str] = None
    parent_tool_execution_id: Optional[str] = None
    sub_agent: Optional[Dict[str, Any]] = None
    # Fan-in turns (trigger_source='sub_agent_wave'): the wave they collect.
    sub_agent_wave_id: Optional[str] = None

    # Assistant side
    completion_id: Optional[str] = None  # system completion
    agent_execution_id: Optional[str] = None
    assistant_content: Optional[str] = None
    status: str = "success"  # success | error | in_progress

    # Badges
    total_tools: int = 0
    total_failed_tools: int = 0
    total_successful_tools: int = 0
    tool_names: List[str] = []
    step_titles: List[str] = []
    feedback_status: str = "none"  # positive | negative | none
    feedback_direction: int = 0
    feedback_message: Optional[str] = None
    instructions_effectiveness: Optional[int] = None
    context_effectiveness: Optional[int] = None
    response_score: Optional[int] = None
    # LLM judge per-dimension score + reasoning (preferred over the scalar
    # scores above when present). None when the judge didn't run.
    judge: Optional[Dict[str, Any]] = None
    # What the current judge found (run_judge_service.judgements_for_trace).
    judgement: Optional[Dict[str, Any]] = None
    total_duration_ms: Optional[float] = None
    # Per-turn LLM usage from the quota pipeline (usage_events rows written by
    # the agent's UsageLimitContext, keyed by the head/user completion id).
    # Covers every LLM call in the run (planner + tool codegen), but is only
    # recorded on instances licensed for the usage_limits feature — None
    # elsewhere (the UI falls back to the planner-only token_usage_json).
    llm_tokens: Optional[int] = None
    llm_cost_usd: Optional[float] = None
    created_at: OptionalUTCDatetime = None

    # Rendered blocks for the chat-style left pane (same shape the report chat
    # uses). Empty for turns still in progress / without blocks.
    completion_blocks: List[CompletionBlockV2Schema] = []

    # User-memory activity for this turn: entries injected (handle, tier),
    # rendered size, memory tool calls and refusals. ``text`` fields are filled
    # ONLY when the viewer owns the memory (owner_view=True); everyone else —
    # admins included — sees handles and counts.
    memory: Optional["TurnMemorySchema"] = None

    # The turn used a private connection and belongs to someone else: prompt,
    # answer, blocks, step titles and judge reasoning are withheld.
    content_withheld: bool = False


class CheckinTraceSchema(BaseModel):
    """One agent check-in decision, for the TraceModal lifecycle card.

    Every row for the report is included — not_proposed, rejected, cancelled
    and skipped too — so admins see the decisions that left nothing visible.
    """
    id: str
    status: str
    status_reason: Optional[str] = None
    source_completion_id: Optional[str] = None
    run_completion_id: Optional[str] = None
    note: Optional[str] = None
    plan_reason: Optional[str] = None
    due_at: OptionalUTCDatetime = None
    judge_decision: Optional[str] = None
    judge_reason: Optional[str] = None
    judge_focus: Optional[str] = None
    judged_at: OptionalUTCDatetime = None
    notified: bool = False
    notify_subject: Optional[str] = None
    sent_at: OptionalUTCDatetime = None
    planner_llm_tokens: Optional[int] = None
    planner_llm_cost_usd: Optional[float] = None
    judge_llm_tokens: Optional[int] = None
    judge_llm_cost_usd: Optional[float] = None
    created_at: OptionalUTCDatetime = None


class ConversationTraceResponse(BaseModel):
    """A whole report conversation as an ordered list of turns + roll-up."""
    report_id: str
    report_title: Optional[str] = None
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    # What the trace's result cards offer this viewer: Edit (the query itself,
    # run only) when they can read the report, else "Edit a copy" (its
    # code as a saved query of their own). Seeing the run in the console does
    # not make the report readable (agent managers), and the query routes 404.
    viewer_can_read_queries: bool = False
    external_platform: Optional[str] = None  # 'slack', 'teams', 'email'; null = web UI
    # Top-level turns only: sub-agent child runs are counted separately.
    total_turns: int = 0
    failed_turns: int = 0
    sub_agent_runs: int = 0
    negative_feedback_turns: int = 0
    # LLM usage roll-up aggregated from llm_usage_records for this report.
    # Counts only the turns' own work — the planner loop plus the tool calls it
    # makes — and excludes background/observability scopes (judge grading,
    # follow-up/title generation, context compaction). Tokens include prompt +
    # completion + cache read/write; cost may be 0 when the model has no
    # pricing configured.
    total_llm_tokens: Optional[int] = None
    total_llm_cost_usd: Optional[float] = None
    turns: List[ConversationTurnSchema] = []
    checkins: List[CheckinTraceSchema] = []
    # Turns withheld from a scoped agent manager: the first turn that reached an
    # agent they don't manage, and every turn after it (its context carries it).
    hidden_turns: int = 0
    # Turns shown with their content withheld (private connection, someone
    # else's run), and whether this viewer may reveal them one at a time.
    private_turns: int = 0
    can_reveal_private: bool = False


class RevealedRunResponse(BaseModel):
    """One private run's content, returned by an audited reveal."""
    turn: Optional[ConversationTurnSchema] = None
    trace: AgentExecutionTraceResponse




ConversationTurnSchema.model_rebuild()
