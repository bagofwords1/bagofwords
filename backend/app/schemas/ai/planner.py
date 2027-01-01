from typing import Any, Dict, List, Optional, Literal
from pydantic import BaseModel


class ToolDescriptor(BaseModel):
    name: str
    description: Optional[str] = None
    research_accessible: bool = False
    schema: Optional[Dict[str, Any]] = None
    category: Optional[str] = None
    version: Optional[str] = None
    max_retries: Optional[int] = None
    timeout_seconds: Optional[int] = None
    tags: Optional[List[str]] = None
    is_active: Optional[bool] = True
    observation_policy: Optional[Literal["never", "on_trigger", "always"]] = None
    allowed_modes: Optional[List[str]] = None
    summary: Optional[str] = None
    # Kept out of the native tool list; listed in <more_tools> and reached with
    # search_tools + call_tool (app.ai.tools.deferred_tools).
    deferred: bool = False
    # Native only once there is something for it to act on (an artifact, a
    # note, a query...); deferred until then. Named with its condition in the
    # system prompt either way (app.ai.tools.deferred_tools.CONDITIONAL).
    conditional: bool = False


class TokenUsage(BaseModel):
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_creation_tokens: Optional[int] = None


class PlannerMetrics(BaseModel):
    first_token_ms: Optional[float] = None
    thinking_ms: Optional[float] = None  # Duration of reasoning only
    total_duration_ms: Optional[float] = None  # Full completion duration
    # Time the provider spent writing, when the client timed it itself
    # (UsageEvent.generation_ms). Without it: total_duration_ms - first_token_ms.
    generation_ms: Optional[float] = None
    token_usage: Optional[TokenUsage] = None


class PlannerError(BaseModel):
    code: str
    message: str
    details: Optional[Dict[str, Any]] = None


class Action(BaseModel):
    type: Literal["tool_call"]
    name: str
    arguments: Dict[str, Any]
    # The provider's own tool_use id, carried through instead of discarded
    # after pairing. A transcript must replay the id the provider issued — and
    # provider-opaque state (Gemini's thought_signature, which 400s if replayed
    # wrong) attaches to that id, not to one we mint. `provider` records who
    # issued the signature so a mid-run fallback never forwards it onward.
    id: Optional[str] = None
    signature: Optional[str] = None
    provider: Optional[str] = None
    # "prehook" when the harness issued this call before the planner's first
    # step (app.ai.prehook); None for a call the planner made. Recorded on
    # ToolExecution.trigger, never sent to a provider.
    trigger: Optional[str] = None


class PlannerDecision(BaseModel):
    analysis_complete: bool
    plan_type: Optional[Literal["research", "action"]] = None
    reasoning_message: Optional[str] = None
    assistant_message: Optional[str] = None
    action: Optional[Action] = None  # legacy: first action; kept for SSE/UI streaming compatibility
    actions: List[Action] = []       # all actions when the model emits parallel tool_uses
    final_answer: Optional[str] = None
    streaming_complete: bool = False
    metrics: Optional[PlannerMetrics] = None
    error: Optional[PlannerError] = None
    # Sources cited by native web search this turn (turn-level; the provider
    # surfaces citations on the answer, not per search call). [{title, url}]
    web_search_citations: List[Dict[str, str]] = []


class PlannerInput(BaseModel):
    response_locale: Optional[str] = None
    external_platform: Optional[str] = None
    mode: Optional[str] = "chat" # "chat" | "training" | "knowledge"
    user_message: str
    instructions: Optional[str] = None
    schemas_excerpt: Optional[str] = None
    # Combined schema context (per data source: sample Top-K + names index)
    schemas_combined: Optional[str] = None
    # Thin <available_agents> roster: every attached agent (data source) listed
    # by name + one-liner + item count + status, marking which are "focused"
    # (full schema present in schemas_combined). Only populated when the report
    # has more agents than the index threshold; None means all agents are fully
    # rendered (schemas_combined carries them all), as before.
    agents_roster: Optional[str] = None
    # Optional: legacy split fields (unused by default)
    schemas_names_index: Optional[str] = None
    # Files context rendered from uploaded report files (schemas/metadata)
    files_context: Optional[str] = None
    history_summary: Optional[str] = None
    # Detailed conversation messages context for better planning
    messages_context: Optional[str] = None
    # The user's earlier messages in this conversation, newest first. Only
    # used to pick the reply language when the current message is too short
    # to show one ("ok", "2024"); see prompt_language.reply_language_reminder.
    recent_user_messages: Optional[List[str]] = None
    # Resources context from metadata resources (git repos, documentation, etc.)
    resources_context: Optional[str] = None
    # Combined resources context (per data source: sample Top-K + names index)
    resources_combined: Optional[str] = None
    # Mentions context rendered from the current user turn mentions
    mentions_context: Optional[str] = None
    # Entities context rendered from catalog search
    entities_context: Optional[str] = None
    # Loadable prior steps in this report (rendered <available_steps> block).
    # Signals to the planner that create_data can reuse these via load_step
    # instead of re-deriving from scratch. Empty when the org has load_step
    # disabled (default) or no step is within the recency window — in which
    # case the planner's <reuse_guidance> block is omitted too.
    available_steps_context: Optional[str] = None
    # Active recurring scheduled tasks for this report (rendered <scheduled_tasks> block)
    # <secrets>: names and descriptions of the secrets this person may use
    # (app/ai/secrets.py). Never a value.
    secrets_context: Optional[str] = None
    scheduled_tasks_context: Optional[str] = None
    # The user's watches made from this conversation (<watches>); None when there are none
    watches_context: Optional[str] = None
    # Broadcasts: the received message a recipient asks about, and this report's broadcasts.
    broadcasts_context: Optional[str] = None
    # Failures in this conversation's apps the agent has not seen (services/artifact_activity.py).
    app_activity_context: Optional[str] = None
    # Rendered <notes> block (per-report agent scratchpad), injected near
    # last_observation. Populated in both the main loop and the knowledge harness.
    notes_context: Optional[str] = None
    # Rendered <project> block: the folder this report lives in — name,
    # description, project-local instructions, and sibling reports. Emitted
    # early in the per-turn user message (never in the cached system prefix,
    # which must stay free of per-conversation data).
    project_context: Optional[str] = None
    # One line for a regular chat whose user could read run history in
    # Training mode, saying that is where it is (bow_client.monitoring_hint).
    monitoring_context: Optional[str] = None
    model_training_enabled: bool = False
    training_runs_context: Optional[str] = None
    # Rendered <steering_updates> block: user instructions injected into the
    # RUNNING completion (Codex-style steer). Placed at the end of the prompt,
    # next to last_observation — the position the planner actually drives from —
    # because inside <original_user_prompt> it gets demoted to background
    # context after the first iteration and ignored on plan-driven runs.
    steering_context: Optional[str] = None
    # Rendered <decision_checks> block: the organization's custom decisions
    # that answered yes and tell the agent (app/ai/custom_decisions.py).
    decision_checks_context: Optional[str] = None
    # A compact dictionary describing the most recent tool observation (if any)
    last_observation: Optional[Dict[str, Any]] = None
    # Full list of recorded tool observations in execution order
    past_observations: Optional[List[Dict[str, Any]]] = None
    tool_catalog: Optional[List[ToolDescriptor]] = None
    # User-uploaded images for vision-capable models
    images: Optional[List[Any]] = None  # List[ImageInput] - using Any to avoid circular import

    # MCP/API tools context (compact index of available external tools)
    tools_context: Optional[str] = None

    # Org timezone (IANA, e.g. "America/New_York") for rendering the per-turn
    # "current time" the model sees. None -> server-local fallback.
    timezone: Optional[str] = None

    # Org locale (e.g. "he", "en") — used to render the per-turn time block's
    # week convention (Hebrew/Arabic orgs default to a Sunday-start work week).
    locale: Optional[str] = None

    # Org first-day-of-week override ("sunday"/"monday"/"saturday", or
    # None/"auto" to derive from ``locale``). Governs how "this week"/"last
    # week" boundaries are presented to the model.
    week_start: Optional[str] = None

    # Active artifact context (most recent artifact in the current report)
    active_artifact: Optional[Dict[str, Any]] = None

    # Identity
    organization_name: Optional[str] = None
    # What the planner is told when the organization's branding is applied to
    # new dashboards (app/services/artifact_brand.py); None when it is not.
    artifact_brand: Optional[str] = None
    organization_ai_analyst_name: Optional[str] = None
    # End-user (asker) identity — surfaced to the model as <user_profile>.
    # ``user_note`` is admin-managed per-org context about the asker (e.g.
    # "CFO, focuses on monthly close metrics"). Both are optional.
    user_name: Optional[str] = None
    user_note: Optional[str] = None
    # Pre-rendered tiered <memory> body for the asker (MemoryContextBuilder:
    # always / matched tiers + index line). Personal context only — never
    # business rules; None when user memory is off or empty.
    user_memory: Optional[str] = None
    # One-line nudge placed next to the ask when the user's message carries
    # durable personal signals (style correction, role, shorthand, dated
    # event, focus) and the memory tools are available. None otherwise.
    memory_hint: Optional[str] = None
    # Job info synced from the org's identity provider (Entra ID Graph /me:
    # jobTitle, department, company, …). Rendered inside <user_profile>. Admin
    # chooses which attributes are included per org. Treated as context, not
    # instructions.
    user_profile_attributes: Optional[Dict[str, Any]] = None

    # Org-wide limits
    limit_row_count: Optional[int] = None

    # Privacy: when False, the org has disabled "Allow LLM to see data", so tools
    # return only columns + aggregate stats (no raw rows). Surfaced to the planner
    # so it knows not to attempt to retrieve raw values.
    allow_llm_see_data: bool = True

    # RBAC: when False, the asker's role withholds `view_code`, so the backend
    # strips generated code out of every payload they receive. Surfaced to the
    # planner so the prose answer matches — otherwise the model happily pastes
    # the same SQL into a markdown fence, which no serializer can redact.
    can_view_code: bool = True

    # Tools the conversation switched off (report.tools); rendered as a
    # <disabled_tools> context line. The catalog already excludes them.
    disabled_tools: List[str] = []

    # Feature flags
    mcp_tools_enabled: bool = False
    web_fetch_enabled: bool = False
    # Org Sandbox settings: what create_data's generated code may do
    # (`http`, `browser`, `lists`). See ai/code_execution/sandbox_helpers.py.
    sandbox_web_fetch_enabled: bool = False
    sandbox_browser_enabled: bool = False
    sandbox_lists_enabled: bool = False
    # `llm` in code: column-level classify / filter / score / extract / generate.
    sandbox_llm_enabled: bool = False
    # Org `enable_ml_training` (default on). Off: the code sandbox rejects
    # sklearn/scipy imports, so the planner must not promise or claim a model.
    ml_training_enabled: bool = True
    # Agent notes (per-report scratchpad). When enabled, the <notes> block is
    # injected and the create_note/edit_note tools are available.
    notes_enabled: bool = False
    # Native, provider-executed web search (OpenAI/Azure-OpenAI Responses tool).
    # Gated by the org `enable_web_fetch` master switch AND a per-provider
    # `enable_web_search` opt-in. Distinct from `web_fetch_enabled` (which is the
    # registry tool that fetches a specific URL we hand it).
    web_search_enabled: bool = False
    # Domains parsed from URLs in the current user turn. Passed to web search as
    # filters.allowed_domains so the tool opens/reads those pages directly
    # instead of relying on snippet search.
    web_search_domains: List[str] = []

    # Parallel tool emission. True when the org's ai_tool_concurrency setting
    # is > 1: relaxes the one-tool-per-turn prompt rule and lifts the
    # provider-level parallel_tool_calls restriction so the model MAY emit
    # several independent tool_use blocks in one response (the dispatch layer
    # then runs them concurrently under that same setting).
    parallel_tools_enabled: bool = False

    # Set for one planner call when a build was asked for and the turn tried
    # to end without one: only these tools are offered and the model must
    # call one of them (no text-only answer). See agent_v2 forced build.
    forced_tools: Optional[List[str]] = None

    # Model identity + routing state for the per-turn runtime head. Rendered in
    # the USER message (never the system prompt) so mid-run routing never
    # fragments a model's system-prompt cache lineage.
    #   current_model: display label of the model serving THIS iteration.
    #   routing_state: None = routing inactive; "small" = routing active, on
    #     the small default (may escalate); "routed" = escalated this run
    #     (may route back down if the remaining work is clearly simple).
    current_model: Optional[str] = None
    routing_state: Optional[str] = None
    routing_specialist: Optional[str] = None
    # Capability model id of the model serving this iteration (the admin's
    # "behaves like" model, else a LiteLLM alias's underlying model, else the
    # model id). Selects the per-family <model_notes> at the end of the system
    # prompt; it depends only on the model, so each model keeps one cache
    # lineage. None = no notes.
    model_id: Optional[str] = None

    # Sub-agents (docs/design/sub-agents.md). Parent side: whether `delegate` is
    # in the catalog and the org's posture, plus the rendered <sub_agents>
    # block (recent waves, one line per child). Child side (mode=subagent):
    # the sub-agent's title, the profile's prompt addendum and the remaining
    # step budget rendered in the per-turn head.
    sub_agents_enabled: bool = False
    sub_agent_posture: str = "proactive"
    sub_agents_context: Optional[str] = None
    sub_agent_title: Optional[str] = None
    sub_agent_profile_addendum: Optional[str] = None
    sub_agent_budget: Optional[str] = None

    # In-run efficiency readout (planner/run_efficiency.py): tokens so far,
    # cache share and identical repeated calls, rendered in the per-turn head.
    # Empty until the run is long enough or a call repeats; off unless
    # BOW_RUN_EFFICIENCY is set.
    run_efficiency: Optional[str] = None

    # Native transcript path (opt-in, see planner/transcript_bridge.py). When
    # on, prior steps replay as real assistant(tool_use) / user(tool_result)
    # turns instead of being re-serialized into <past_observations>. Same
    # context and tools either way, so the two paths are directly A/B-able.
    # Also switchable per-process via BOW_PLANNER_TRANSCRIPT=1.
    use_transcript: bool = False
    # The run's live transcript, owned by the agent loop. Carries the
    # provider's OWN tool_use ids and signatures, which a reconstruction from
    # observations cannot. Preferred over the bridge when present.
    transcript: Optional[Any] = None
    # Provider serving this iteration — gates replay of provider-opaque state
    # (tool-call / thinking signatures), which must never cross a mid-run
    # fallback to a different provider.
    provider_name: Optional[str] = None
    # Model context window, used to size the transcript decay budget.
    context_window_tokens: Optional[int] = None
    # Most images the model accepts in one request (self-hosted vLLM
    # --limit-mm-per-prompt); None = no extra limit. See app.ai.llm.image_limit.
    max_images_per_request: Optional[int] = None
    # Context profile (app.ai.context_profiles): slim | compact | regular.
    # Decides the system prompt's length; None renders the regular prompt.
    context_profile: Optional[str] = None
    # Compact/slim: set once the run's first create_artifact has loaded the
    # artifact authoring guide; the system prompt then carries it in full.
    authoring_guide_loaded: bool = False

    # Scheduled execution context
    scheduled_context: Optional[Dict[str, Any]] = None

    # Knowledge harness trigger conditions (formatted block injected into knowledge-mode prompt)
    trigger_conditions: Optional[str] = None
    # Knowledge-harness only: least-mature reliability_status among the
    # session's agents ("training" | "development" | "ok"). "ok" flips the
    # harness posture to edit-first (see _build_knowledge_user_message).
    session_maturity: Optional[str] = None

    # Platform-specific context (e.g. Excel selection data) — injected into prompt, not part of user message
    platform_context: Optional[Dict[str, Any]] = None

    # False when the request turned source markers off (prompt.citations =
    # false): the planner is not told about {{cite:…}} / {{show:…}}.
    citations_enabled: bool = True


class PlannerInputV3(BaseModel):
    """Structured planner input for planner_v3 (native tool_use path).

    Built by PromptBuilderV3 from a PlannerInput. Same context content, but
    split into the shape providers' tool_use APIs expect: a system string,
    a list of structured messages, and a list of tool specs.
    """
    system: str
    messages: List[Dict[str, Any]] = []   # serialized Message objects (role + content)
    tools: List[Dict[str, Any]] = []      # serialized ToolSpec objects

    # Carry-through fields used by the planner (NOT sent to the LLM as JSON)
    images: Optional[List[Any]] = None
    tool_catalog: Optional[List[ToolDescriptor]] = None  # for plan_type derivation
    mode: Optional[str] = "chat"


