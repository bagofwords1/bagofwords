from sqlalchemy import Column, String, DateTime, Integer, Float, JSON, Boolean, ForeignKey, Text, Index, Table, false
from sqlalchemy.orm import relationship
from app.ee.encryption import EncryptedText
from .base import BaseSchema


class AgentExecution(BaseSchema):
    __tablename__ = 'agent_executions'

    # Links
    completion_id = Column(String(36), ForeignKey('completions.id'), nullable=False, index=True)
    organization_id = Column(String(36), ForeignKey('organizations.id'), nullable=True)
    user_id = Column(String(36), ForeignKey('users.id'), nullable=True)
    report_id = Column(String(36), ForeignKey('reports.id'), nullable=True)

    starting_folder_id = Column(String(36), nullable=True)
    starting_folder_ids = Column(JSON, nullable=True)
    # The agents the run was focused on (their schema is in its context) when
    # it started and when it ended. The report keeps only the latest focus.
    # [] = no focus; NULL = not recorded (a run from before these columns).
    focus_start_ids = Column(JSON(none_as_null=True), nullable=True)
    focus_end_ids = Column(JSON(none_as_null=True), nullable=True)

    # Status and timing
    status = Column(String, nullable=False, default='in_progress')
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    total_duration_ms = Column(Float, nullable=True)
    first_token_ms = Column(Float, nullable=True)
    thinking_ms = Column(Float, nullable=True)

    # Streaming resume
    latest_seq = Column(Integer, nullable=False, default=0)

    # Metrics and config
    token_usage_json = Column(JSON, nullable=True, default=dict)
    error_json = Column(JSON, nullable=True)
    config_json = Column(JSON, nullable=True)
    # Per-turn user-memory metadata for the trace: injected handles/sections/
    # tiers, rendered size, memory tool refusals. See MemoryContext.trace().
    memory_context_json = Column(JSON, nullable=True)

    # Sub-agents: a child execution (mode=subagent) carries the parent run and
    # the parent's `delegate` tool execution that launched it. NULL on every
    # ordinary run. See app.models.sub_agent.
    parent_agent_execution_id = Column(String(36), ForeignKey('agent_executions.id'), nullable=True, index=True)
    # Plain id, not a FOREIGN KEY: a second FK path between tool_executions and
    # agent_executions makes every implicit join between the two ambiguous.
    parent_tool_execution_id = Column(String(36), nullable=True)

    # Build
    build_id = Column(String(36), ForeignKey('instruction_builds.id'), nullable=True)

    # Version tracking
    bow_version = Column(String, nullable=True, index=True)

    # True when this execution is running inside a TestRun (i.e. the agent
    # was spawned by ``TestRunService`` to evaluate a test case). Used by
    # the ``run_eval`` tool to refuse nested invocations and keep recursion
    # from stacking new TestRuns inside an in-flight one.
    is_eval_run = Column(Boolean, nullable=False, default=False, index=True)

    # True once the run used a connection whose monitoring_level is "metadata"
    # (a personal mailbox, chat or drive), and on every later run of the same
    # report, whose context carries that content. Written while the run
    # executes and never recomputed. Monitoring then shows other people the
    # run's metadata only. See app/services/private_content.py.
    content_private = Column(Boolean, nullable=False, default=False, server_default=false(), index=True)

    # Diagnosis rollups — denormalised at run end (and on feedback / judge /
    # late-usage events) by app.services.diagnosis.rollup.refresh_rollup so the
    # diagnosis explorer filters and sorts on this table alone. Never written
    # on the hot path during a run.
    prompt_text = Column(EncryptedText, nullable=True) # first 2,000 chars of the user prompt
    error_text = Column(Text, nullable=True)           # error_json.message, first 2,000 chars
    platform = Column(String, nullable=True)           # web | slack | teams | email | mcp | api
    # The outside application this run came through (app/core/request_origin.py).
    origin_app_type = Column(String(16), nullable=True)
    origin_app_id = Column(String(36), nullable=True)
    feedback_direction = Column(Integer, nullable=True)  # 1 | -1 | 0 (none)
    feedback_message = Column(Text, nullable=True)
    judge_response_score = Column(Integer, nullable=True)      # completions.response_score
    judge_instructions_score = Column(Integer, nullable=True)  # completions.instructions_effectiveness
    judge_context_score = Column(Integer, nullable=True)       # completions.context_effectiveness
    # Copied from run_judgements (app/models/judge.py); NULL = not judged by
    # the per-check judge: it was off, still pending, or the run is older.
    judge_status = Column(String(16), nullable=True)
    judge_version = Column(Integer, nullable=True)
    user_reaction = Column(String(16), nullable=True)  # corrects | frustrated | satisfied | none
    harness_id = Column(String(36), nullable=True)     # the harness the run used (completions.harness_id)
    primary_model_id = Column(String, nullable=True)   # the planner's model
    primary_provider = Column(String, nullable=True)
    total_cost_usd = Column(Float, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)     # input, cache reads/writes included for every provider
    completion_tokens = Column(Integer, nullable=True)
    total_tokens = Column(Integer, nullable=True)
    cache_read_tokens = Column(Integer, nullable=True)  # subset of prompt_tokens; NULL = no per-call usage
    tool_count = Column(Integer, nullable=True)
    failed_tool_count = Column(Integer, nullable=True)
    # Monitoring outcome (rollup): did the run answer the request?
    # answered | partial | unanswered; outcome_source judge | rules.
    outcome = Column(String(16), nullable=True, index=True)
    outcome_source = Column(String(16), nullable=True)
    step_error_count = Column(Integer, nullable=True)  # steps whose outcome is error
    step_empty_count = Column(Integer, nullable=True)  # steps whose outcome is empty
    turn_index = Column(Integer, nullable=True)        # 1-based position of the run in its report
    cost_is_partial = Column(Boolean, nullable=True)   # cost attributed by report+window, not by run id
    rollup_at = Column(DateTime, nullable=True)
    rollup_version = Column(Integer, nullable=True)  # constants.ROLLUP_VERSION when current; NULL = not indexed

    # Relationships (optional lazy loading)
    plan_decisions = relationship('PlanDecision', back_populates='agent_execution', lazy='select')
    tool_executions = relationship('ToolExecution', back_populates='agent_execution', lazy='select')
    context_snapshots = relationship('ContextSnapshot', back_populates='agent_execution', lazy='select')
    instructions = relationship('Instruction', back_populates='agent_execution', lazy='select')



folder_execution_agents = Table(
    "folder_execution_agents", BaseSchema.metadata,
    Column("execution_id", String(36), ForeignKey("agent_executions.id", ondelete="CASCADE"), primary_key=True),
    Column("agent_id", String(36), primary_key=True),
    Index("ix_folder_execution_agents_agent", "agent_id", "execution_id"),
)


# Every agent a run was GIVEN (its working set: Auto's resolved roster, a manual
# selection, a folder branch, plus agents attached mid-run) — not only the ones
# it queried. The run's context snapshots carry the schema of each of them, so
# monitoring treats this as the run's exposure: a scoped agent manager may see a
# run only when every agent here is one they manage. See folder_monitoring.
execution_exposed_agents = Table(
    "execution_exposed_agents", BaseSchema.metadata,
    Column("execution_id", String(36), ForeignKey("agent_executions.id", ondelete="CASCADE"), primary_key=True),
    Column("agent_id", String(36), primary_key=True),
    Index("ix_execution_exposed_agents_agent", "agent_id", "execution_id"),
)
