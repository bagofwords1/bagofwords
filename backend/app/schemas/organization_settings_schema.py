from pydantic import BaseModel, validator, Field, model_validator
from typing import Dict, Any, Literal, Optional, Union, List
from datetime import datetime
from enum import Enum

class FeatureState(str, Enum):
    """Explicit states for features"""
    ENABLED = "enabled"
    DISABLED = "disabled"
    LOCKED = "locked"

class FeatureConfig(BaseModel):
    # enabled: bool = True  # Keep for backward compatibility - REMOVED
    value: Optional[Any] = None
    name: str
    description: str
    is_lab: bool = False
    editable: bool = True
    state: FeatureState = FeatureState.ENABLED # Default state

    @validator('value', pre=True, always=True)
    def set_default_value_if_none(cls, v, values):
        """Set default value based on state if value is None"""
        if v is None:
            # Default value to True if state is ENABLED, False otherwise
            return values.get('state', FeatureState.ENABLED) == FeatureState.ENABLED
        return v

    @validator('state', pre=True, always=True)
    def set_state_from_value(cls, v, values):
        """Set state based on value field if state is not provided or applicable"""
        # If state is already set (e.g., to LOCKED), respect it.
        if v is not None and v != FeatureState.ENABLED and v != FeatureState.DISABLED:
            return v

        # Determine state from value if value is boolean
        value = values.get('value')
        if isinstance(value, bool):
            return FeatureState.ENABLED if value else FeatureState.DISABLED
        # Fallback to ENABLED if value isn't boolean and state isn't set
        return v or FeatureState.ENABLED


    def dict(self, *args, **kwargs) -> Dict[str, Any]:
        """Ensure state reflects value unless explicitly different (e.g., LOCKED)"""
        d = super().dict(*args, **kwargs)
        # Ensure state is consistent with boolean value if not LOCKED
        if isinstance(self.value, bool) and self.state != FeatureState.LOCKED:
             d['state'] = FeatureState.ENABLED if self.value else FeatureState.DISABLED
        # Ensure value is consistent with state if value is boolean
        if isinstance(self.value, bool):
             d['value'] = (self.state == FeatureState.ENABLED)
        return d

    class Config:
        validate_assignment = True

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FeatureConfig":
        """Create a FeatureConfig from a dictionary, with proper defaults."""
        return cls(**data)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return self.model_dump()

    def merge(self, other: Union[Dict[str, Any], "FeatureConfig"]) -> "FeatureConfig":
        """Merge with another FeatureConfig or dict, preserving existing values."""
        if isinstance(other, dict):
            other_dict = other
        else:
            other_dict = other.to_dict()

        current = self.to_dict()
        current.update(other_dict)
        return FeatureConfig(**current)

    # @validator('value') # Keep this if specific validation rules are needed later
    # def validate_value(cls, v, values):
    #     """Validate that value is appropriate for the feature."""
    #     # Add any specific validation rules here
    #     return v

class PiiRule(BaseModel):
    """A single PII detection rule.

    One logical rule (e.g. "Phone number") carries *multiple* regex patterns so
    the many real-world shapes of the same entity (US, international, dotted,
    spaced) can be matched under one enable switch and one replacement token.
    A match is any pattern hitting. ``builtin`` rules ship in code — the org
    config only stores an override (enable/replacement) for them keyed by ``id``,
    never their pattern definitions.
    """
    id: str
    name: str
    patterns: List[str] = []
    replacement: str = "[REDACTED]"
    enabled: bool = True
    builtin: bool = False
    # Per-rule action. None => inherit the workspace default (``mode``).
    # "replace" swaps matches with ``replacement``; "block" refuses the whole
    # request if this rule matches (block always wins over replace).
    action: Optional[str] = None
    # Optional conditions (custom rules; see app.ai.llm.pii.checks):
    # exact words/phrases matched whole-word, case-insensitive;
    terms: List[str] = []
    # a checksum each match must pass: luhn | iban | il_id | aba;
    checksum: Optional[str] = None
    # words, one of which must appear near a match.
    context: List[str] = []

    @validator('action', pre=True, always=True)
    def validate_action(cls, v):
        if v in (None, "replace", "mask", "block", "pseudonymize"):
            return v
        return None


class PiiRuleOptions(BaseModel):
    """One policy's options for one rule. A missing field keeps the rule's
    default: enabled, the policy's mode, the rule's own token."""
    enabled: Optional[bool] = None
    action: Optional[str] = None
    replacement: Optional[str] = None


class PiiPolicyConfig(BaseModel):
    """A named set of options over the shared rule list."""
    name: str = "Default"
    mode: str = "replace"  # default action for rules without their own
    # False: instructions, schemas and other platform context are left as they
    # are; only the user's prompt and the data are redacted.
    redact_context: bool = False
    builtin_overrides: Dict[str, Dict[str, Any]] = {}
    custom_overrides: Dict[str, Dict[str, Any]] = {}
    # Detector entities (PERSON, LOCATION…): {enabled, action, replacement,
    # min_score}. Off unless enabled here.
    detector_overrides: Dict[str, Dict[str, Any]] = {}
    # "block": refuse the request when the detector cannot run;
    # "regex_only": send it with the pattern rules only (audited).
    on_detector_error: str = "block"


class PiiProtectionConfig(BaseModel):
    """Org-level PII protection for prompts sent to LLM providers.
    Enterprise-gated (``pii_protection``): when the instance is unlicensed the
    redactor is a no-op regardless of this config.

    * ``custom_rules`` is one shared rule list (patterns live in one place);
      the built-in catalogue lives in ``app.ai.llm.pii.builtin_rules``.
    * ``policies`` holds named option sets over those rules; ``default`` always
      exists. ``provider_policies`` assigns a policy (or ``exempt``) to an LLM
      provider; unassigned providers use ``default``.
    * ``mode``, ``builtin_overrides``, each custom rule's ``enabled`` /
      ``action`` / ``replacement`` and ``exempt_provider_ids`` are the
      pre-policy fields, mirrored from the Default policy so older clients keep
      reading (and writing) what they expect.

    Any stored shape is normalized by ``app.ai.llm.pii.policy.normalize``.
    """
    enabled: bool = False
    mode: str = "replace"
    builtin_overrides: Dict[str, Dict[str, Any]] = {}
    custom_rules: List[PiiRule] = []
    exempt_provider_ids: List[str] = []
    policies: Dict[str, PiiPolicyConfig] = {}
    provider_policies: Dict[str, str] = {}
    # Agent (data source) -> policy id or ":none"; unassigned agents use
    # default_agent_policy. See docs/design/pii-agent-policies.md.
    agent_policies: Dict[str, str] = {}
    default_agent_policy: str = ":none"
    display_policy: str = "default"

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, values):
        from app.ai.llm.pii.policy import legacy_view, normalize
        if isinstance(values, BaseModel):
            values = values.model_dump()
        cfg = normalize(values if isinstance(values, dict) else {})
        return {**cfg, **legacy_view(cfg)}


# Microsoft Graph /me fields that are readable with the default-granted
# delegated ``User.Read`` scope (no admin consent required). All are readable
# on the signed-in user's own profile via ``GET /me?$select=...``. The
# ``employee*`` fields are worker-record attributes but are NOT permission-gated
# — the only Entra "employee" field that needs elevated access is
# ``employeeLeaveDateTime`` (``User-LifeCycleInfo.Read.All`` + an admin role),
# which is deliberately excluded from this allowlist.
ENTRA_PROFILE_SYNC_ALLOWED_FIELDS = [
    "jobTitle",
    "department",
    "companyName",
    "officeLocation",
    "employeeId",
    "employeeType",
    "employeeHireDate",
    "employeeOrgData",  # nested: division + costCenter
    "mobilePhone",
    "city",
    "state",
    "country",
    "usageLocation",
    "preferredLanguage",
]

# Sensible default subset synced when the feature is first enabled.
ENTRA_PROFILE_SYNC_DEFAULT_FIELDS = [
    "jobTitle",
    "department",
    "companyName",
    "officeLocation",
]


class EntraProfileSyncConfig(BaseModel):
    """Per-org toggle for syncing Microsoft Entra ID profile / job info.

    When enabled, the signed-in user's Graph ``/me`` profile (job title,
    department, etc.) is fetched on login and stored for AI context. Uses the
    delegated ``User.Read`` scope, which Entra grants by default — no admin
    consent required. Configured on the Identity Providers settings page rather
    than in bow-config, so it is opt-in per organization.
    """
    enabled: bool = False
    fields: List[str] = ENTRA_PROFILE_SYNC_DEFAULT_FIELDS


# Google profile fields readable with the ``openid profile email`` scopes
# already requested at login — no extra consent. ``displayName``, ``locale``
# and ``hostedDomain`` come from the OAuth2 userinfo endpoint; the job-info
# fields (``jobTitle``, ``department``, ``organization``, ``location``) come
# from the People API (``people/me?personFields=organizations,locations``) and
# carry the Workspace admin-set directory profile when present. The People API
# must be enabled on the OAuth client's GCP project — when it isn't, those
# fields simply come back unset instead of failing the sync.
GOOGLE_PROFILE_SYNC_ALLOWED_FIELDS = [
    "displayName",
    "jobTitle",
    "department",
    "organization",
    "location",
    "locale",
    "hostedDomain",
]

# Sensible default subset synced when the feature is first enabled.
GOOGLE_PROFILE_SYNC_DEFAULT_FIELDS = [
    "displayName",
    "jobTitle",
    "department",
    "organization",
]


class GoogleProfileSyncConfig(BaseModel):
    """Per-org toggle for syncing Google profile / job info.

    When enabled, the signed-in user's Google profile (name, and — for
    Workspace accounts — directory job title, department, etc.) is fetched on
    login and stored for AI context. Uses only the ``openid profile email``
    scopes the Google login already requests. Configured on the Identity
    Providers settings page rather than in bow-config, so it is opt-in per
    organization.
    """
    enabled: bool = False
    fields: List[str] = GOOGLE_PROFILE_SYNC_DEFAULT_FIELDS


class OrganizationSettingsConfig(BaseModel):
    # Every member can read these through GET /organization/settings, except the
    # keys in ADMIN_ONLY_CONFIG_KEYS (organization_settings_service.py). Add a new
    # key there unless the app needs it for people who do not manage settings.

    # General (workspace) settings
    class GeneralConfig(BaseModel):
        ai_analyst_name: str = "AI Analyst"
        bow_credit: bool = True
        # Icon storage fields (disk/object storage)
        icon_key: Optional[str] = None
        icon_url: Optional[str] = None

        @validator('ai_analyst_name')
        def validate_ai_name(cls, v: str) -> str:
            name = (v or "").strip()
            if len(name) == 0:
                raise ValueError("AI analyst name cannot be empty")
            if len(name) > 50:
                raise ValueError("AI analyst name must be 50 characters or less")
            return name

    general: GeneralConfig = GeneralConfig()

    # Locale override for this org. When None, the system default from
    # bow_config.i18n.default_locale applies. Validated against
    # bow_config.i18n.enabled_locales at the service layer (not here, to
    # avoid coupling the schema to runtime config).
    locale: Optional[str] = None

    # IANA timezone for this org (e.g. "America/New_York"). When None, UTC is
    # used. Governs how wall-clock schedules (e.g. the reindex daily time) map
    # onto the UTC timeline and how timestamps are presented — storage stays UTC.
    # Validated against zoneinfo at the service layer.
    timezone: Optional[str] = None

    # First day of the work week, governing how the AI interprets "this week" /
    # "last week". One of "sunday" | "monday" | "saturday", or None/"auto" to
    # derive from ``locale`` (Hebrew/Arabic -> Sunday, otherwise Monday/ISO).
    # Validated at the service layer. Presentation only; storage stays UTC.
    week_start: Optional[str] = None

    # Signup policy (domain allowlist). Gate: full_admin_access.
    class SignupPolicy(BaseModel):
        enabled: bool = False
        allowed_domains: List[str] = []
        # Optional override of default_member_role for domain signups; empty =
        # use the org default.
        auto_invite_role: str = ""

    signup_policy: SignupPolicy = SignupPolicy()

    # Org-wide default role for a newly added member when the caller doesn't
    # pick one explicitly (the "Add member" modal pre-fills from here). Must
    # name an existing system or per-org role; validated at the service layer.
    # None/absent resolves to "member". Core (non-EE) setting. Every join path
    # reads it (organization_settings_service.resolve_default_member_role):
    # Add member, CSV import, SSO/SAML/LDAP sign-in, SCIM, directory group
    # sync, OIDC org mapping's "member" rule, and domain signup unless
    # signup_policy.auto_invite_role overrides it.
    default_member_role: Optional[str] = None

    # Entra ID profile / job-info sync. Per-org opt-in, configured on the
    # Identity Providers settings page (not bow-config). When enabled, the
    # signed-in user's Graph /me profile is fetched on login and stored for AI
    # context. Gate: manage_identity_providers.
    entra_profile_sync: EntraProfileSyncConfig = EntraProfileSyncConfig()

    # Google profile / job-info sync. Same shape and gate as the Entra sync
    # above, fed from Google userinfo + the People API instead of MS Graph.
    google_profile_sync: GoogleProfileSyncConfig = GoogleProfileSyncConfig()

    # PII protection for outbound LLM prompts. Enterprise-gated (see
    # PiiProtectionConfig). Stored as a nested block (like signup_policy) rather
    # than a FeatureConfig so it gets its own settings page instead of the
    # auto-rendered AI-settings list.
    pii_protection: PiiProtectionConfig = PiiProtectionConfig()

    # How long (in hours) a Teams 1:1 / WhatsApp conversation keeps reusing the
    # same report before the next message starts a fresh one. Stored as plain
    # ints (not FeatureConfig) so they surface on the Channels settings page
    # rather than the auto-rendered AI-settings list. Range-validated (1-720)
    # in OrganizationSettingsService.update_settings.
    teams_session_max_age_hours: int = 120
    whatsapp_session_max_age_hours: int = 24
    google_chat_session_max_age_hours: int = 120

    # How long each kind of sign-in lasts (Admin > Security). Plain ints, read
    # and range-checked through app/services/access_lifetime.py. The defaults
    # are what the product did before these existed.
    session_lifetime_hours: int = 168          # web session; 1-168
    whatsapp_reverify_days: int = 0            # 0 = never ask again
    email_reverify_days: int = 0
    slack_reverify_days: int = 0
    teams_reverify_days: int = 0
    google_chat_reverify_days: int = 0
    api_key_max_lifetime_days: int = 0         # 0 = no limit
    mcp_token_lifetime_days: int = 0           # 0 = 365 days, renewed on refresh

    # Which transcription model turns WhatsApp voice messages into text: an
    # enabled transcription model's id, "off", or None for an automatic choice
    # (see app.services.voice_transcription). Edited in the WhatsApp
    # integration modal; validated in OrganizationSettingsService.update_settings.
    whatsapp_voice_model_id: Optional[str] = None

    # Whether the bot announces "I've started a new conversation report" (with a
    # link) when a message on an external channel creates a fresh report. Plain
    # per-platform bools (not FeatureConfig) so they surface in each channel's
    # integration modal on the Channels settings page. WhatsApp has no flag: it
    # never sends the announcement (see ExternalPlatformManager). The explicit
    # "new" command confirmation is always sent regardless — it is the only
    # feedback that command gets.
    slack_announce_new_report: bool = True
    teams_announce_new_report: bool = True
    google_chat_announce_new_report: bool = True
    email_announce_new_report: bool = True

    # Org-wide default automation policy for agent reliability (the
    # self-learning loop). A plain dict matching AgentAutomationPolicy; agents
    # inherit this and may override per-agent via
    # DataSource.automation_settings. Empty/partial is fine — unset keys fall
    # back to the built-in conservative defaults (master switch off). Gate:
    # full_admin_access / manage settings.
    agent_automation_defaults: Dict[str, Any] = {}

    # Settings → Sandbox (agent sandboxes): the organization switch, default
    # environment, timeouts and the package-registry list. A plain dict parsed
    # by app/services/sandbox/settings.py, so the generic settings pages do
    # not list it. Written only through /api/sandbox/settings
    # (manage_sandboxes); the generic settings writer refuses the key.
    agent_sandboxes: Dict[str, Any] = {}

    # Update defaults to use 'value' instead of 'enabled'
    allow_llm_see_data: FeatureConfig = FeatureConfig(value=True, name="Allow LLM to see data", description="Enable LLM to see data as part of the analysis and user queries", is_lab=False, editable=True)
    enable_artifact_resources: FeatureConfig = FeatureConfig(value=False, name="Artifact resources", description="Allow artifacts to use persistent records, private files and approved AI operations. Existing sharing and resource permissions still apply.", is_lab=False, editable=True)
    enable_artifact_verification: FeatureConfig = FeatureConfig(value=True, name="Verify data apps", description="Let the agent check interactive page artifacts with browser tools. Requires Allow LLM to see data.", is_lab=True, editable=True)
    enable_training_mode: FeatureConfig = FeatureConfig(value=True, name="Training Mode", description="Enable training mode for admins to work with the agent to build documentation, instructions, semantics and guidelines ", is_lab=False, editable=True)
    enable_demo_data_generation: FeatureConfig = FeatureConfig(value=False, name="Demo data generation", description="In training mode, let admins who can manage connections ask the agent to design and generate a realistic mock SQLite dataset for any domain (finance, HR, sales, logs, machine data...), then create a connection and suggested agents on top. Data is generated by the small default model.", is_lab=True, editable=True)
    # Voice input in the web composer. Transcription runs in the user's
    # browser (the Web Speech API), so no audio reaches this server; the
    # browser vendor's speech service may receive it. Frontend-only gate:
    # when off, the microphone button is hidden. Off by default: an admin
    # opts the organization in once they accept that trade-off.
    # World view of agents and knowledge at /agents/world. Was general.show_world
    # (moved by migration worldai01, which carries existing orgs' choice over).
    show_world: FeatureConfig = FeatureConfig(value=False, name="World view", description="Show a switch on the Agents page that opens World: a map of the agents, knowledge, sources and work that connect your organization. Each user sees only what they can access.", is_lab=False, editable=True)
    enable_voice_input: FeatureConfig = FeatureConfig(value=False, name="Voice input", description="Show a microphone button in the chat composer so users can dictate a prompt. Transcription runs in the user's browser (Chrome, Edge and Safari); audio never reaches this server, but the browser vendor's speech service may process it.", is_lab=False, editable=True)
    enable_file_upload: FeatureConfig = FeatureConfig(value=True, name="Allow file upload", description="Allow users to upload spreadsheets and documents (xls/pdf) and push their content to the LLM", is_lab=False, editable=True)
    enable_llm_judgement: FeatureConfig = FeatureConfig(value=True, name="Enable LLM Judge", description="After each answer, check in the background whether it did what was asked, is supported by the data and followed the instructions. Answers with a problem are checked a second time by a chat model that explains it.", is_lab=False, editable=True)
    # The judge's models ("" = automatic) and how many answers without a
    # problem get a second look anyway; see app/services/run_judge_service.py.
    judge_first_model_id: FeatureConfig = FeatureConfig(value="", name="Judge: first check", description="The model that checks every answer. Automatic uses the default decision model, or else the small default model.", is_lab=False, editable=True)
    judge_second_model_id: FeatureConfig = FeatureConfig(value="", name="Judge: second look", description="The chat model that double-checks answers with a possible problem and explains it. Automatic uses the small default model.", is_lab=False, editable=True)
    judge_recheck_percent: FeatureConfig = FeatureConfig(value=2, name="Judge: recheck passing answers", description="Percent of answers without a problem that get a second look anyway, to catch what the first check misses. 0 to 100.", is_lab=False, editable=True)
    suggest_instructions: FeatureConfig = FeatureConfig(value=True, name="Autogenerate instructions", description="Automatically generate instructions following clarifications provided by the user", is_lab=False, editable=True)
    enable_follow_ups: FeatureConfig = FeatureConfig(value=True, name="Follow-up suggestions", description="After each answer in the web app, suggest a few follow-up questions the user can ask next. Generated on the small/default model.", is_lab=False, editable=True)
    auto_suggest_evals: FeatureConfig = FeatureConfig(value=True, name="Auto-suggest evals", description="When a manage-evals user upvotes a response that produced data, the knowledge harness drafts an eval test case (judge + tool calls) into the org's drafts suite for review.", is_lab=False, editable=True)
    # validate_code: FeatureConfig = FeatureConfig(value=True, name="Validate code", description="Validate the code generated by the LLM", is_lab=False, editable=True)
    limit_row_count: FeatureConfig = FeatureConfig(value=1000, name="Limit row count", description="Limit the number of rows that can be displayed in tables and data previews. Set to 0 for no limit.", is_lab=False, editable=True)

    @validator('limit_row_count', pre=False, always=True)
    def validate_limit_row_count(cls, v):
        """Set state to DISABLED when value is 0 or less (no limit)."""
        if v.value is not None and isinstance(v.value, (int, float)) and v.value <= 0:
            v.state = FeatureState.DISABLED
        return v
    # Background tool runs (docs/design/background-tool-execution.md): a slow
    # backgroundable tool (create_data) may outlive the agent's wait, keep
    # running in this process, and wake the agent when it ends. Off: every
    # tool runs inside the turn under the runner's limits, as before.
    enable_background_tools: FeatureConfig = FeatureConfig(value=False, name="Background tool runs", description="Let slow steps (such as large data or LLM runs) continue in the background and wake the agent when they finish. The agent decides how long to wait for each step, and a person can move a step that has run for a minute to the background.", is_lab=True, editable=True)
    background_tools_max_per_report: FeatureConfig = FeatureConfig(value=3, name="Background runs per report", description="How many steps of one report may run in the background at the same time. A step over the cap stays in the turn under the normal time limits. Clamped to 1-20.", is_lab=True, editable=True)
    background_tools_max_per_org: FeatureConfig = FeatureConfig(value=20, name="Background runs per organization", description="How many steps may run in the background at the same time across the organization. Clamped to 1-200.", is_lab=True, editable=True)
    ai_tool_concurrency: FeatureConfig = FeatureConfig(value=4, name="Parallel tool calls", description="How many tool calls from one AI plan step may run at the same time (e.g. create_data / inspect_data across different agents). Set to 1 to run them one after another; up to 8. Calls against the same agent always run one at a time.", is_lab=True, editable=True)
    # ── Sub-agents (delegated agent runs with wave fan-in; docs/design/sub-agents.md) ──
    enable_sub_agents: FeatureConfig = FeatureConfig(value=True, name="Sub-agents", description="Let the agent delegate independent sub-questions (for example one hypothesis each in a root-cause analysis) to bounded background sub-agents that investigate on their own and report back as typed records in one fan-in turn. When off, the delegate tool is hidden.", is_lab=True, editable=True)
    sub_agent_posture: FeatureConfig = FeatureConfig(value="proactive", name="Sub-agent posture", description="'proactive': the agent delegates on its own when a request splits into three or more independent sub-questions (a 'why did X drop' with several candidate causes, a fan-out across many sources). 'explicit': the agent delegates only when the user or an instruction asks for it.", is_lab=True, editable=True)
    sub_agent_max_steps: FeatureConfig = FeatureConfig(value=40, name="Sub-agent max steps", description="Planner steps one sub-agent may take before it is forced to finish with a partial record. Clamped to 5-200.", is_lab=False, editable=True)
    sub_agent_max_tokens: FeatureConfig = FeatureConfig(value=400000, name="Sub-agent max tokens", description="LLM tokens (prompt plus completion, summed over its steps) one sub-agent may spend before it is told to finish; one more step is allowed for the record, then it is stopped with a partial record. Steps bound time, this bounds cost. Clamped to 20,000-5,000,000.", is_lab=False, editable=True)
    sub_agent_deadline_minutes: FeatureConfig = FeatureConfig(value=15, name="Sub-agent deadline (minutes)", description="Wall-clock limit for a wave of sub-agents. When it fires, still-running sub-agents are stopped and recorded as timed out, and the fan-in turn runs with the records that exist. Clamped to 2-60.", is_lab=False, editable=True)
    sub_agent_concurrency: FeatureConfig = FeatureConfig(value=3, name="Concurrent sub-agents", description="How many sub-agents of one report may run at the same time. Sub-agents beyond the cap wait inside their wave. Clamped to 1-6.", is_lab=True, editable=True)
    sub_agent_max_per_wave: FeatureConfig = FeatureConfig(value=5, name="Max sub-agents per wave", description="How many delegate calls the agent may launch from one planning step. Extra calls are refused with a note so the agent can plan a second wave. Clamped to 1-10.", is_lab=True, editable=True)
    sub_agent_model: FeatureConfig = FeatureConfig(value="auto", name="Sub-agent model", description="Model sub-agents plan on. 'auto' = the same model as the main conversation (the report's model when one is set); 'small' forces the small default model; or a model id from the LLM page. A per-call override from the agent is still validated against the user's model access.", is_lab=False, editable=True)
    sub_agent_allow_model_override: FeatureConfig = FeatureConfig(value=True, name="Allow sub-agent model override", description="Let the agent pick a different model for one sub-agent when the user asked for it or an instruction names one. The pick is validated against the models the asking user may use.", is_lab=True, editable=True)
    agent_max_steps: FeatureConfig = FeatureConfig(value=100, name="Max agent steps", description="Maximum number of planner steps (decisions/tool calls) the agent may take in a single request before it stops. Applies to both regular and training mode. Clamped to 1-500.", is_lab=False, editable=True)
    agent_loop_retries: FeatureConfig = FeatureConfig(value=2, name="Agent loop retries", description="How many times the agent may recover from an unexpected error during a run and retry from its latest context, instead of failing the whole run. When retries are exhausted and LLM fallback is enabled, the run switches to the next model in the fallback order before giving up. Clamped to 0-10.", is_lab=False, editable=True)
    limit_code_retries: FeatureConfig = FeatureConfig(value=2, name="Limit code retries", description="How many attempts the LLM gets to generate working code for a data request (initial attempt plus retries on failure). Clamped to 1-10.", is_lab=False, editable=True)
    query_timeout_seconds: FeatureConfig = FeatureConfig(value=180, name="Query timeout (seconds)", description="Default per-query wall-clock timeout when the agent runs SQL via create_data / inspect_data. A connection's config can override this with its own 'query_timeout_seconds' value.", is_lab=False, editable=True)
    max_concurrent_queries_per_connection: FeatureConfig = FeatureConfig(value=12, name="Concurrent queries per connection", description="How many queries BOW may run against one connection at the same time, across all workers and replicas. A burst above this waits its turn rather than failing. Lower it for fragile on-prem sources (Oracle, SQL Server) that cannot take parallel scans. A connection's config can override this with its own 'max_concurrent_queries' value.", is_lab=False, editable=True)
    # Off by default: the static check of generated SQL (app/ai/code_execution/query_cost.py),
    # its rules in the coder prompt, and the refusal to resend a timed-out query that is still running.
    enable_query_cost_check: FeatureConfig = FeatureConfig(value=False, name="Query cost check", description="Check the SQL the agent writes for shapes that are heavy on your database (a CTE the engine runs again at every reference, a correlated subquery per row, functions on join keys) before it is sent. The first heavy query in a request is held back once and rewritten, and the agent is given cost rules for each database engine. A query that timed out and is still running on the database is not sent a second time. Saved dashboards and scheduled runs are never held back for cost.", is_lab=True, editable=True)
    # Scheduled per-reader dashboards (each reader signs in to the source):
    # the schedule runs each recent visitor's charts in the background, with
    # their own stored sign-in, so the page opens with fresh numbers.
    # Enforced in app/services/dashboard_prerun.py.
    dashboard_prerun_with_user_signins: FeatureConfig = FeatureConfig(value=True, name="Prepare scheduled dashboards for each reader", description="On a scheduled dashboard where each reader signs in to the data source, run every recent reader's charts at the scheduled time with their own saved sign-in, so the dashboard opens with fresh numbers. Off: readers' charts run only when they open the dashboard.", is_lab=False, editable=True)
    dashboard_prerun_max_people: FeatureConfig = FeatureConfig(value=200, name="Readers prepared per scheduled run", description="The most readers one scheduled run of a per-reader dashboard prepares (most recent readers first). Each reader's charts are separate queries on the data source.", is_lab=False, editable=True)
    top_k_schema: FeatureConfig = FeatureConfig(value=10, name="Top K schema", description="The number of schema to sample from the data source in the Agent", is_lab=False, editable=True) # Assuming value is int here
    top_k_schema_columns: FeatureConfig = FeatureConfig(value=60, name="Top K columns per table", description="How many columns of a wide table the agent sees in full in its context, ranked by column usage, instruction references and keys/timestamps. The rest are summarized by prefix and stay searchable with describe_tables. 0 = no limit.", is_lab=False, editable=True)
    top_k_metadata_resources: FeatureConfig = FeatureConfig(value=10, name="Top K metadata resources", description="The number of metadata resources to sample from the data source in the Agent", is_lab=False, editable=True) # Assuming value is int here
    agent_roster_top_k: FeatureConfig = FeatureConfig(value=10, name="Agent roster top K", description="When a report has many agents, how many appear as full roster lines in the AI context (ranked by the asker's recent usage; the rest are listed by name only in a more_agents tail). Clamped to 1-100.", is_lab=False, editable=True)
    # Off = no new "anyone with the link" shares (dashboards or conversations),
    # and existing public links only open for members of this organization.
    # Off by default. A run that used a connection whose monitoring level is
    # "metadata" (a personal mailbox, chat or drive) shows its content in
    # Monitoring to the person who ran it and to nobody else, full admins
    # included. When on, a full admin may reveal one such run at a time, and
    # every reveal is written to the audit log. Only a full admin can change
    # it. Enforced in app/services/private_content.py.
    allow_admin_private_content: FeatureConfig = FeatureConfig(value=False, name="Full admins can view private content", description="Runs that use a private connection (a personal mailbox, chat or drive) show their prompt, answer and tool results in Monitoring only to the person who ran them. Turn this on to let full admins reveal such a run, one at a time. Every reveal is written to the audit log, and people see this setting when they sign in to a private connection.", is_lab=False, editable=True)
    # Off by default. A personal connector (a mailbox, chat, drive or MCP
    # preset that each person signs in to) starts at the "metadata" monitoring
    # level and a full admin may change that per connection. When on, every
    # personal connector is "metadata" whatever its own level says, and the
    # per-connection choice is locked. Only a full admin can change it.
    # Enforced in app/services/private_content.py.
    enforce_private_connectors: FeatureConfig = FeatureConfig(value=False, name="Keep personal connectors private in Monitoring", description="Personal connectors (a mailbox, chat, drive or app that each person signs in to themselves) start private: Monitoring shows other people that a conversation ran, not what it said. Turn this on to enforce that for every personal connector and lock the setting on each connection. Runs that already used one become private too.", is_lab=False, editable=True)
    # Stored visibility is left alone, so turning it back on restores the links.
    # Enforced in app/services/public_sharing_policy.py.
    allow_public_sharing: FeatureConfig = FeatureConfig(value=True, name="Public link sharing", description="Allow dashboards and conversations to be shared with anyone who has the link, including people outside the organization. When off, links that are already public only open for signed-in members of this organization; turning it back on restores them.", is_lab=False, editable=True)
    # On by default. When off, a member who opens a dashboard they cannot see
    # gets no "Request access" button and the backend refuses new requests;
    # requests already sent stay answerable. Enforced in
    # app/services/access_requests_policy.py.
    allow_access_requests: FeatureConfig = FeatureConfig(value=True, name="Allow access requests", description="Let members ask a dashboard's editors for view access from the no-access page. When off, the page just names the owner to ask, and no new requests can be sent; requests already sent stay answerable.", is_lab=False, editable=True)
    # On by default. When off, members cannot create personal API keys and
    # the ones they already have stop authenticating (REST API and MCP); they
    # work again once it is turned back on. Service-account keys and MCP
    # sign-in with OAuth are not affected. Enforced in
    # app/services/api_keys_policy.py.
    allow_user_api_keys: FeatureConfig = FeatureConfig(value=True, name="Allow personal API keys", description="Let members create personal API keys for the REST API and MCP clients. When off, no new keys can be created and existing personal keys stop working until it is turned back on. Service-account keys and MCP sign-in with OAuth are not affected.", is_lab=False, editable=True)
    allow_forks: FeatureConfig = FeatureConfig(value=True, name="Allow Forks", description="Allow users to fork published reports into their own workspace", is_lab=False, editable=True)
    mcp_enabled: FeatureConfig = FeatureConfig(value=True, name="MCP", description="Enable Model Context Protocol (MCP) endpoint for integration with AI assistants like Cursor, Claude, or others", is_lab=False, editable=True)
    enable_mcp_tools: FeatureConfig = FeatureConfig(value=True, name="MCP & Custom API Tools", description="Allow connecting external MCP servers and custom API endpoints to data sources as tool providers", is_lab=True, editable=True)
    enable_mcp_apps: FeatureConfig = FeatureConfig(value=True, name="MCP Apps", description="Show the interactive app an MCP server attaches to a tool (MCP Apps, ui:// resources) inside the chat, in a sandboxed frame. Off: tool results show as text only.", is_lab=True, editable=True)
    tools_max: FeatureConfig = FeatureConfig(value=50, name="Tools max", description="How many external MCP / custom API tools are given to the agent as its own tools in one run. Past this number, the most used tools are kept and the rest stay reachable through tool search, so a very large catalog cannot fill every request with tool definitions.", is_lab=True, editable=True)
    # Off by default. On: rarely used built-in tools (scheduling, email,
    # broadcasts, eval authoring...) leave the native tool list and are found
    # with search_tools; see app/ai/tools/deferred_tools.py.
    defer_builtin_tools: FeatureConfig = FeatureConfig(value=False, name="Defer rarely used tools", description="Send rarely used built-in tools (scheduling, email, broadcasts, eval and prompt authoring) to the model only by name; the agent looks one up with tool search the first time it needs it. Makes every request smaller, at the cost of one extra step when such a tool is used. Does not change MCP / custom API tools (see Tools max).", is_lab=False, editable=True)
    # How much fixed prompt (system prompt + tool definitions) each call sends;
    # see app/ai/context_profiles.py. "auto" picks by the model's context
    # window; a model's own setting (LLM page) wins over this one.
    context_profile: FeatureConfig = FeatureConfig(value="auto", name="Context profile", description="How much fixed instruction text and how many full tool definitions the agent sends to the model on every call. Slim keeps only the core tools and a short system prompt, for small or self-hosted models; Compact makes rarely used tools searchable and loads the dashboard authoring guide only when a dashboard is built; Regular sends everything. Auto picks by the model's context window (Slim under 48K tokens, Compact under 100K, Regular otherwise). A model's own setting on the LLM page wins.", is_lab=False, editable=True)
    # Per-tool overrides on top of the profile: {tool_name: "always" | "off"}.
    # "always" sends the tool in full on every model; "off" means no model can
    # use it. Core tools cannot be switched off. Validated in
    # app/services/context_profile_service.py.
    context_tool_overrides: FeatureConfig = FeatureConfig(value={}, name="Tool availability", description="Override single built-in tools on top of the context profile: Always on sends a tool in full to every model, Off means no model can use it. Default follows the profile.", is_lab=False, editable=True)
    mcp_create_data_preview_rows: FeatureConfig = FeatureConfig(value=1000, name="MCP data preview rows", description="How many result rows create_data returns to an external MCP client (Claude, Cursor, etc.) in its response. The full result is always saved in the report; this only decides how much the client's model receives inline. A client may ask for fewer rows, never more. Also bounded by 'Limit row count'. Clamped to 1-10000.", is_lab=False, editable=True)
    # Read by app/ai/data_preview.py:resolve_preview_cell_chars for the latest
    # create_data / run_query / read_query observation only. Earlier steps and
    # column stats keep the fixed 1,000 (MAX_CELL_CHARS): they have no byte budget.
    llm_preview_max_cell_chars: FeatureConfig = FeatureConfig(value=10000, name="Max characters per cell for the agent", description="How many characters of one cell value the agent reads in a query result. Longer values are cut and marked as cut; the full value is always saved and shown in tables, dashboards and exports. Raise it when the agent must read long text fields. Each result the agent reads is still limited to about 48 KB in total. Must be a whole number from 100 to 48000.", is_lab=False, editable=True)
    enable_web_fetch: FeatureConfig = FeatureConfig(value=False, name="Web Fetch", description="Allow the agent to fetch the contents of public HTTP and HTTPS URLs. Only text-like responses are returned and large bodies are truncated.", is_lab=False, editable=True)
    # ── Sandbox: what generated code (create_data) may do beyond querying.
    # Every helper runs on the trusted side and is reached from the sandbox
    # over RPC; see app/ai/code_execution/sandbox_helpers.py.
    enable_sandbox_web_fetch: FeatureConfig = FeatureConfig(value=False, name="Web fetch in code", description="Give generated code an `http` client that fetches public URLs in bulk (up to the per-run limit below). Pages are read by the code, not by the model, so scraping many pages costs no extra tokens. Separate from 'Web Fetch', which lets the agent itself read a page.", is_lab=False, editable=True)
    sandbox_web_fetch_max_urls: FeatureConfig = FeatureConfig(value=1000, name="Max URLs per code run", description="How many URLs one run of generated code may fetch. Clamped to 1-10000.", is_lab=False, editable=True)
    enable_sandbox_browser: FeatureConfig = FeatureConfig(value=False, name="Browser in code", description="Give generated code a headless `browser` it can drive (open pages, click, type, scroll, read text) for sites that need JavaScript. Uses the URL allowlist of the agent's browser connection; without a browser connection the helper is not offered.", is_lab=False, editable=True)
    sandbox_browser_allow_mutating_requests: FeatureConfig = FeatureConfig(value=False, name="Allow form submissions from code", description="Let the code's browser send POST/PUT/PATCH/DELETE requests (submitting forms, logging in, posting). Off: those requests are blocked, so clicking and typing can only read pages and a retried run cannot change anything on a site.", is_lab=False, editable=True)
    sandbox_browser_max_pages: FeatureConfig = FeatureConfig(value=200, name="Max browser pages per code run", description="How many page loads (goto calls) one run of generated code may make. Clamped to 1-2000.", is_lab=False, editable=True)
    enable_sandbox_lists: FeatureConfig = FeatureConfig(value=False, name="Write to Agent Lists from code", description="Give generated code a `lists` helper that submits rows to the conversation's Agent Lists. Rows are validated as they are submitted and saved only after the run succeeds, so a failed or retried run writes nothing. Only the counts reach the model.", is_lab=False, editable=True)
    sandbox_lists_max_rows: FeatureConfig = FeatureConfig(value=5000, name="Max list rows per code run", description="How many rows one run of generated code may submit to Agent Lists. Clamped to 1-50000.", is_lab=False, editable=True)
    enable_sandbox_llm: FeatureConfig = FeatureConfig(value=False, name="LLM functions in code", description="Give generated code an `llm` helper that classifies, filters, scores, extracts or rewrites a whole column of values (llm.classify(df['comment'], labels) and similar). Runs on the models the user may use; classify, filter and score use the organization's decision model when there is one. Repeated values are sent once and answers are reused across refreshes. Every request is recorded as LLM usage on the report.", is_lab=False, editable=True)
    sandbox_llm_max_values: FeatureConfig = FeatureConfig(value=5000, name="Max LLM values per code run", description="How many distinct values one run of generated code may send to an LLM (answers reused from earlier runs do not count). Clamped to 1-50000.", is_lab=False, editable=True)
    sandbox_llm_max_values_background: FeatureConfig = FeatureConfig(value=200000, name="Max LLM values per background run", description="The same limit for a run that can continue in the background (long labelling jobs). Clamped to 1-2000000.", is_lab=False, editable=True)
    sandbox_llm_cache_days: FeatureConfig = FeatureConfig(value=90, name="Keep LLM answers (days)", description="How long answers of LLM functions in code are kept, so re-runs and refreshes on any server only pay for new values. Stored encrypted, never shared across organizations, and never kept longer than report retention. 0 keeps them in memory only. Clamped to 0-3650.", is_lab=False, editable=True)
    default_decision_model_id: FeatureConfig = FeatureConfig(value="", name="Default decision model", description="The decision model used by LLM functions in code, the tool judge and the Auto router unless they name their own.", is_lab=False, editable=True)
    enable_prehook_decisions: FeatureConfig = FeatureConfig(value=True, name="Decisions before the first step", description="When a default decision model is set, let it make fast choices before the agent starts: the starting model, which agents to focus, which earlier results the new request still needs, and whether a saved query already answers it. Each choice is shown as a step in the conversation. Off means the agent makes these choices itself, as it does without a decision model.", is_lab=True, editable=True)
    # Keys of harness-governable settings no harness may change (app.ai.harness.LOCKS_KEY).
    harness_locked_settings: FeatureConfig = FeatureConfig(value=[], name="Settings locked for harnesses", description="AI settings that no harness may change. Set from the organization default harness.", is_lab=False, editable=True)
    # When each decision runs: off | turn (before a turn's first step) | step
    # (before every step). See app.ai.prehook.ACTIONS. A harness can change them.
    decision_choose_model: FeatureConfig = FeatureConfig(value="turn", name="Choose the model", description="Pick the model for the request from the Auto router's candidates. Every step lets a hard step use a stronger model and an easy one a cheaper one, at the cost of the prompt cache each time the model changes.", is_lab=True, editable=True)
    decision_pick_agents: FeatureConfig = FeatureConfig(value="turn", name="Pick agents", description="Focus the conversation on the agents the request needs. Once a turn applies only while no agent is focused; every step can also add an agent the work turns out to need, and never removes one.", is_lab=True, editable=True)
    decision_load_instructions: FeatureConfig = FeatureConfig(value="turn", name="Load instructions", description="Load the smart instructions the request needs in full, instead of the agent reading them one step at a time. Every step also loads the ones a later step turns out to need.", is_lab=True, editable=True)
    decision_saved_query: FeatureConfig = FeatureConfig(value="turn", name="Run a saved query", description="When a saved query already answers the request, run it as the first step.", is_lab=True, editable=True)
    decision_clean_context: FeatureConfig = FeatureConfig(value="turn", name="Clean context", description="Show earlier results in full, shortened or hidden by how much the request still needs them. Once a turn covers earlier turns' results; every step also covers results of the turn in progress, after the agent has read them once. Instructions already read are cleared when they clearly do not apply to the request. Nothing is deleted.", is_lab=True, editable=True)
    decision_guard: FeatureConfig = FeatureConfig(value="off", name="Continue or stop", description="Check the condition below and stop the run when it clearly does not hold. Once a turn checks the request; every step also checks what the agent has found so far.", is_lab=True, editable=True)
    decision_guard_condition: FeatureConfig = FeatureConfig(value="", name="Continue while", description="The condition, in plain words, that must hold for the run to continue. For example: the request is about our company's data. Up to 500 characters.", is_lab=True, editable=True)
    enable_load_step: FeatureConfig = FeatureConfig(value=False, name="Reuse prior steps (load_step)", description="Let generated code reuse a prior step's results in this report via load_step instead of re-querying. When off, load_step is neither advertised to the agent nor available at runtime.", is_lab=False, editable=True)
    enable_ml_training: FeatureConfig = FeatureConfig(value=True, name="Machine learning (scikit-learn)", description="Let generated code train scikit-learn models (classification, regression, clustering, feature importance) on query results and uploaded files. Training runs in-process on the server; turn off to keep generated code to pandas/numpy analysis only.", is_lab=False, editable=True)
    ml_training_row_limit: FeatureConfig = FeatureConfig(value=50000, name="ML training row limit", description="Maximum number of rows generated code should train a model on. Larger sources are sampled down to this size before fitting. Minimum 1000.", is_lab=False, editable=True)
    # default | yes | no: whether generated code must refuse to run where the
    # kernel cannot confine it (Landlock ABI 4 + seccomp). "default" follows
    # BOW_SANDBOX_REQUIRE_LANDLOCK; an explicit =1 there wins over "no".
    # See app/ai/code_execution/sandbox/config.py.
    landlock: FeatureConfig = FeatureConfig(value="default", name="Landlock", description="Keep generated code away from the server's files and network. Default follows the server.", is_lab=False, editable=True)
    enable_custom_queries: FeatureConfig = FeatureConfig(value=True, name="Cache", description="Let connection admins define a query (SQL, or DAX on Power BI) that BOW runs on a schedule and keeps as an encrypted local copy, so agents answer from the cache instead of querying the source on every turn.", is_lab=True, editable=True)
    # Limits for custom tables, shown under the switch above. Defaults are the
    # values the feature shipped with; the ranges are enforced in
    # app/data_sources/fast/limits.py (refused on write, clamped on read).
    custom_table_max_rows: FeatureConfig = FeatureConfig(value=5000000, name="Custom table row limit", description="Most rows one custom table may hold. A query estimated or found to return more is refused and the previous data keeps being served. 1,000 to 100,000,000.", is_lab=False, editable=True)
    custom_table_max_gb: FeatureConfig = FeatureConfig(value=2, name="Custom table size limit (GB)", description="Largest estimated result, and largest cached file, for one custom table. 1 to 64.", is_lab=False, editable=True)
    custom_table_max_scan_gb: FeatureConfig = FeatureConfig(value=100, name="Custom table source scan limit (GB)", description="Most data the source may read for one refresh, where the source reports it before running (BigQuery, Snowflake). 1 to 10,240.", is_lab=False, editable=True)
    custom_table_max_requests: FeatureConfig = FeatureConfig(value=512, name="Custom table request limit", description="Most requests one refresh may make to a source that is read page by page (Power BI, Analysis Services, SAP BusinessObjects, PostHog). Raise it together with the row limit: Power BI returns at most 100,000 rows per request and allows about 120 requests a minute. 16 to 10,000.", is_lab=False, editable=True)
    # Refresh timeout for every cache that does not set its own. 0: the
    # deployment default (BOW_CUSTOM_TABLE_MAX_SECONDS, else 30 minutes). Not
    # stored as 30 so that env var keeps working for organizations that never
    # chose a value. Range in app/data_sources/fast/limits.py.
    custom_table_max_minutes: FeatureConfig = FeatureConfig(value=0, name="Cache refresh timeout (minutes)", description="How long one refresh of a cache may run before it is stopped and the previous data keeps being served. Each cache can set its own. Empty uses the deployment default (30 minutes unless the server sets another). 1 to 1,440.", is_lab=False, editable=True)
    enable_bow_help: FeatureConfig = FeatureConfig(value=True, name="BOW Help", description="Let the agent answer questions about BOW itself — how to do something, what a setting or permission means — from the documentation shipped with this version. Web app only, in chat and training; never in Slack, Teams, WhatsApp, email or embedded apps.", is_lab=False, editable=True)
    enable_agent_notes: FeatureConfig = FeatureConfig(value=True, name="Agent Notes", description="Let the agent keep per-report working notes (a scratchpad) it writes and reads while answering — plans, findings, and todos. Notes are shown in the report but are not shared knowledge. When off, the note tools are hidden and notes are not injected into context.", is_lab=True, editable=True)
    # Agent check-ins (lab): after a chat turn, the agent may quietly plan ONE
    # follow-up in the same report; a judge decides at fire time whether to run
    # it, and the run notifies only on explicit criteria. See
    # app/services/checkin_service.py and docs/feedback-loops/agent-checkins.md.
    enable_agent_checkins: FeatureConfig = FeatureConfig(value=True, name="Agent check-ins", description="Let the agent follow up on its own after a conversation when something is worth revisiting (e.g. after a data refresh). Follow-ups run as the user in the same report and notify them only when something meaningful changed.", is_lab=True, editable=True)
    checkins_max_per_user_per_week: FeatureConfig = FeatureConfig(value=2, name="Check-ins per user per week", description="Maximum follow-up runs a single user can receive in 7 days.", is_lab=True, editable=True)
    checkins_max_runs_per_org_per_day: FeatureConfig = FeatureConfig(value=50, name="Check-in runs per day", description="Upper bound on follow-up runs across the organization per day (cost cap).", is_lab=True, editable=True)
    enable_user_memory: FeatureConfig = FeatureConfig(value=True, name="User memory", description="Let the agent remember facts about each user across sessions — their work, projects, deadlines and events, what they follow, their own shorthand. Rules for how to answer stay in instructions. Each user can see, edit and delete their memory. It is kept up to date overnight.", is_lab=False, editable=True)
    # Overnight learning (lab). enable_agent_dreaming is the ceiling for the
    # agent dream: when off, nothing runs whatever the per-agent
    # `nightly_learning` value is. The user dream has no switch of its own:
    # it only writes memory and check-ins, so it follows enable_user_memory,
    # enable_agent_checkins and each user's check-in opt-out. See
    # app/services/dreams/ and docs/design/overnight-learning.md.
    enable_agent_dreaming: FeatureConfig = FeatureConfig(value=True, name="Agent overnight learning", description="Each night, agents review their pending suggestions, feedback and usage and propose one consolidated improvement per agent. What happens to it follows each agent's Self-Learning setting.", is_lab=True, editable=True)
    ai_suggestion_expiry_days: FeatureConfig = FeatureConfig(value=30, name="Expire unreviewed AI suggestions after (days)", description="AI-suggested instructions still pending after this many days are closed as expired (not rejected) by the nightly agent learning. Expired suggestions still count as evidence if the same pattern comes back. 0 keeps them open forever.", is_lab=True, editable=True)
    max_instructions_in_context: FeatureConfig = FeatureConfig(value=50, name="Max instructions in context", description="Maximum number of instructions to include in AI context. 'Always' instructions are loaded first, then 'smart' instructions fill remaining slots.", is_lab=False, editable=True)
    smart_instructions_on_demand: FeatureConfig = FeatureConfig(value=False, name="Agent chooses smart instructions", description="The agent reads only the smart instructions it needs, instead of loading every match.", is_lab=False, editable=True)
    # Broadcasts: one message sent to many people, each optionally with their
    # own data. On by default (sending still needs the broadcast permissions);
    # the guardrails below apply to every broadcast.
    # Always on (not settings): approval of the first send, no send without
    # recipients, and an unsubscribe link on external email.
    # See app/services/broadcast_service.py and docs/design/broadcasts-plan.md.
    enable_broadcasts: FeatureConfig = FeatureConfig(value=True, name="Broadcasts", description="Let people with the broadcast permissions send one message to many people, each with their own numbers, from a conversation. Every first send is reviewed.", is_lab=False, editable=True)
    broadcast_max_recipients: FeatureConfig = FeatureConfig(value=200, name="Recipients per broadcast", description="Maximum recipients in a single broadcast run.", is_lab=False, editable=True)
    broadcast_max_per_day: FeatureConfig = FeatureConfig(value=2000, name="Broadcast messages per day", description="Maximum broadcast messages the organization sends in 24 hours, across all broadcasts.", is_lab=False, editable=True)
    broadcast_second_approver_above: FeatureConfig = FeatureConfig(value=100, name="Second approver above", description="A run to more recipients than this needs a second person with the send permission to approve it. 0 turns it off.", is_lab=False, editable=True)
    broadcast_allow_email: FeatureConfig = FeatureConfig(value=True, name="Broadcast by email", description="Broadcasts may be delivered by email.", is_lab=False, editable=True)
    broadcast_allow_slack: FeatureConfig = FeatureConfig(value=True, name="Broadcast by Slack", description="Broadcasts may be delivered as Slack direct messages to verified Slack users.", is_lab=False, editable=True)
    broadcast_allow_whatsapp: FeatureConfig = FeatureConfig(value=True, name="Broadcast by WhatsApp", description="Broadcasts may be delivered as WhatsApp messages to verified WhatsApp users. WhatsApp allows it only within 24 hours of the person's last message to the bot; otherwise the message waits for them to write, and after the WhatsApp wait goes by the broadcast's next channel.", is_lab=False, editable=True)
    broadcast_whatsapp_wait_days: FeatureConfig = FeatureConfig(value=7, name="WhatsApp wait (days)", description="How long a broadcast message waits for someone to write on WhatsApp before it goes by the broadcast's next channel (1 to 30 days).", is_lab=False, editable=True)
    broadcast_allow_external: FeatureConfig = FeatureConfig(value=False, name="External recipients", description="Rows whose email matches no member may be emailed when their domain is allowed below.", is_lab=False, editable=True)
    broadcast_external_domains: FeatureConfig = FeatureConfig(value="", name="Allowed external domains", description="Comma separated email domains external recipients may be on (e.g. partner.com).", is_lab=False, editable=True)
    broadcast_allow_auto_send: FeatureConfig = FeatureConfig(value=False, name="Scheduled broadcasts send without review", description="An approved broadcast may send its scheduled runs without a person reviewing each run, when the broadcast has not changed and the run looks like the last one sent (similar number of recipients, same columns, every message written). Otherwise the run waits for review.", is_lab=False, editable=True)
    broadcast_allow_ai: FeatureConfig = FeatureConfig(value=True, name="AI-written broadcast messages", description="Let the model write each recipient's message from their data. When off, broadcasts use templates only.", is_lab=False, editable=True)
    broadcast_model: FeatureConfig = FeatureConfig(value="", name="Broadcast model", description="Model id that writes broadcast messages (e.g. claude-haiku-5-5). Empty uses the organization's small default model.", is_lab=False, editable=True)
    broadcast_monthly_budget_usd: FeatureConfig = FeatureConfig(value=0, name="Broadcast monthly budget (USD)", description="Stop writing broadcast messages once this month's broadcast model spend reaches this amount. 0 means no limit.", is_lab=False, editable=True)
    broadcast_max_attachment_mb: FeatureConfig = FeatureConfig(value=10, name="Attachment size per recipient (MB)", description="Largest file attached to one recipient's message.", is_lab=False, editable=True)
    broadcast_send_window: FeatureConfig = FeatureConfig(value="", name="Send window (UTC)", description="Hours scheduled broadcasts may send, as HH-HH in UTC (e.g. 07-19). Empty sends at any time. Sends approved outside the window wait for it.", is_lab=False, editable=True)
    broadcast_retention_days: FeatureConfig = FeatureConfig(value=180, name="Keep broadcast deliveries (days)", description="Days each recipient's message and data are kept for audit and replies.", is_lab=False, editable=True)
    broadcast_require_source_access: FeatureConfig = FeatureConfig(value=True, name="Recipients must have access to the data", description="Skip recipients who have no access to the agents the broadcast's data comes from. Turn off to send data to people who cannot query it themselves.", is_lab=False, editable=True)
    # Watches: a query checked on a schedule against a rule (app/services/watch_service.py).
    enable_watches: FeatureConfig = FeatureConfig(value=True, name="Watches", description="Let people watch a query on a schedule and be told, or have a prompt run, when its result matches a rule. Each check runs as its owner.", is_lab=False, editable=True)
    watch_min_interval_minutes: FeatureConfig = FeatureConfig(value=1, name="Shortest watch interval (minutes)", description="How often a watch may check at most.", is_lab=False, editable=True)
    watch_max_active_per_user: FeatureConfig = FeatureConfig(value=20, name="Active watches per person", description="Maximum watches one person can have on at once.", is_lab=False, editable=True)
    watch_shared_min_interval_minutes: FeatureConfig = FeatureConfig(value=60, name="Shortest shared watch interval (minutes)", description="How often a shared watch may check at most. Everyone who turns it on runs their own check.", is_lab=False, editable=True)
    watch_max_people_per_shared: FeatureConfig = FeatureConfig(value=50, name="People per shared watch", description="Maximum people who can turn on one shared watch.", is_lab=False, editable=True)
    watch_max_runs_per_day: FeatureConfig = FeatureConfig(value=10, name="Automatic prompt runs per day", description="Maximum times in 24 hours a watch starts its prompt by itself, counting the other watches that run in the same conversation. After that its owner is still told, and can run the prompt.", is_lab=False, editable=True)
    watch_history_days: FeatureConfig = FeatureConfig(value=90, name="Keep watch history (days)", description="Days each check of a watch is kept.", is_lab=False, editable=True)
    allow_report_webhooks: FeatureConfig = FeatureConfig(value=True, name="Report Webhooks", description="Allow external systems (GitHub, Jira, generic services) to send events to reports via inbound webhooks. Master switch for the whole feature.", is_lab=False, editable=True)
    max_webhooks: FeatureConfig = FeatureConfig(value=20, name="Max webhooks", description="Maximum number of active inbound webhooks per organization.", is_lab=False, editable=True)
    # Webhook delivery limits per organization, per sliding minute / hour,
    # shared by every worker and replica (app/services/rate_limit_service.py).
    # 0 (an empty field) = no limit for that window.
    webhook_rate_limit_per_min: FeatureConfig = FeatureConfig(value=60, name="Webhook rate limit (per minute)", description="Maximum inbound webhook deliveries accepted per minute per organization. Excess deliveries are rejected with 429. Empty means no limit.", is_lab=False, editable=True)
    webhook_rate_limit_per_hour: FeatureConfig = FeatureConfig(value=0, name="Webhook rate limit (per hour)", description="Maximum inbound webhook deliveries accepted per hour per organization. Excess deliveries are rejected with 429. Empty means no limit.", is_lab=False, editable=True)
    # Per-user prompt rate limits: how many prompts EACH user may send per
    # sliding minute / hour / day (web, API, MCP, Slack/Teams, dashboard
    # chat). Scheduled, webhook and sub-agent runs do not count. 0 (an empty
    # field) = no limit. Community feature. app/services/rate_limit_service.py.
    prompt_rate_limit_per_minute: FeatureConfig = FeatureConfig(value=0, name="Prompts per user per minute", description="How many prompts each user may send per minute, from the app, the API, MCP, Slack or Teams. Each user has their own budget. Scheduled and webhook runs do not count. Empty means no limit.", is_lab=False, editable=True)
    prompt_rate_limit_per_hour: FeatureConfig = FeatureConfig(value=0, name="Prompts per user per hour", description="How many prompts each user may send per hour. Empty means no limit.", is_lab=False, editable=True)
    prompt_rate_limit_per_day: FeatureConfig = FeatureConfig(value=0, name="Prompts per user per day", description="How many prompts each user may send per day (the last 24 hours). Empty means no limit.", is_lab=False, editable=True)
    step_retention_days: FeatureConfig = FeatureConfig(value=14, name="Widget Data Retention Days", description="Number of days to retain widgets data before purging.", is_lab=False, editable=True)
    # Days to keep files before the nightly job deletes them; 0 keeps them
    # forever. Dashboard files, agent/project library files and uploads that
    # feed a scheduled report never expire. See app/services/file_retention_service.py.
    file_retention_days: FeatureConfig = FeatureConfig(value=0, name="File retention (days)", description="Delete files older than this many days, for good, every night. Files used by a dashboard, files in an agent or project library, and uploads that feed a scheduled report are kept. Empty keeps files forever.", is_lab=False, editable=True)
    # Report and artifact retention: days without activity before the nightly
    # job deletes them for good, with everything they own. 0 (default, shown
    # as an empty field) keeps them forever. See app/services/retention/.
    report_retention_days: FeatureConfig = FeatureConfig(value=0, name="Report retention (days)", description="Enterprise. Delete reports nobody has used for this many days, for good, every night: every message, agent run, tool call, query and result, and files nothing else uses. Scheduled, shared and published reports, and reports with a live dashboard, are kept. Empty keeps reports forever.", is_lab=False, editable=True)
    artifact_retention_days: FeatureConfig = FeatureConfig(value=0, name="Dashboard retention (days)", description="Enterprise. Delete dashboards and pages nobody has edited or run for this many days, for good, every night, with their versions, data and files. Published, shared, scheduled and embedded dashboards are kept. Empty keeps them forever.", is_lab=False, editable=True)
    enable_excel_addin: FeatureConfig = FeatureConfig(value=True, name="Excel Add-in", description="Enable the built-in Excel Add-in so users can sideload the manifest directly from this instance", is_lab=False, editable=True)
    model_training: FeatureConfig = FeatureConfig(value=False, name="Model training", description="Preview. Train models from reviewed conversations, compare results and assign models to agents or folders.", is_lab=True, editable=True)
    model_routing: FeatureConfig = FeatureConfig(value=False, name="Auto model router", description="Enterprise. When a user doesn't pick a specific model, start each request on the small model and let the agent escalate to a stronger one only when the task needs it. Add per-model routing guidance on the LLM page to steer the choice. Off by default; requires an enterprise license to enable.", is_lab=True, editable=True)
    # How the Auto router picks a run's starting model. "small_model" (default,
    # today's behavior): start small, the planner may escalate. "decision": a
    # decision model picks the starting model upfront from the routing
    # candidates (falls back to small_model when unconfident or unavailable);
    # the planner can still escalate. Validated in OrganizationSettingsService.
    model_routing_decision: FeatureConfig = FeatureConfig(value={"method": "small_model", "decision_model_id": None, "min_confidence": 0.7}, name="Auto router method", description="Enterprise. How the Auto model router picks the model a request starts on: the small model (escalating if needed), or a decision model that picks upfront.", is_lab=True, editable=True)
    # Run-level permission mode for connection tools and remote shell (the
    # prompt box's Auto / Ask / Allow all chip). Validated and normalized in
    # OrganizationSettingsService; read via app.services.tool_permission_mode.
    tool_permission_mode: FeatureConfig = FeatureConfig(value={"default_mode": "ask", "allow_all_enabled": False, "unattended": "refuse", "judge_decision_model_id": None, "allow_threshold": 0.85, "refuse_threshold": 0.3}, name="Tool permission mode", description="How the agent decides whether to run connection tools and remote shell commands: Ask (the per-tool settings), Auto (a model decides, asking when unsure) or Allow all (no prompts; needs the switch below). Also sets what happens to a prompt in runs nobody is watching.", is_lab=False, editable=True)
    llm_fallback: FeatureConfig = FeatureConfig(value=False, name="LLM fallback", description="Enterprise. When the active model fails with a rate limit, provider overload, or network error, automatically retry the request on the next model in the fallback order (configured on the LLM page) for the rest of the run. The substitution is always disclosed in the chat. Off by default; requires an enterprise license to enable.", is_lab=True, editable=True)
    # Ordered LLMModel db ids tried top-to-bottom on failure. Managed via
    # POST /llm/fallback_order (EE-gated); stored as a bare list, not a
    # FeatureConfig, mirroring the plain-int settings.
    llm_fallback_order: list = []

    ai_features: Dict[str, FeatureConfig] = {
        # Update defaults to use 'value' instead of 'enabled'
        "planner": FeatureConfig(value=True, name="Planner", description="Orchestrates analysis by breaking down user requests into actionable steps", is_lab=False, editable=False),
        "coder": FeatureConfig(value=True, name="Coder", description="Translates data models into executable Python code for data processing", is_lab=False, editable=False),
        "validator": FeatureConfig(value=True, name="Validator", description="Validates code safety and integrity and its data model compatibility", is_lab=False, editable=True),
        "dashboard_designer": FeatureConfig(value=True, name="Dashboard Designer", description="Creates layout and organization of dashboard elements", is_lab=False),
        "analyze_data": FeatureConfig(value=False, name="Analyze Data", description="Provides natural language responses to user questions about their data", is_lab=False, editable=False),
        "code_reviewer": FeatureConfig(value=False, name="Code Reviewer", description="Allow users to get feedback on their code", is_lab=False), # Changed enabled=True to value=False based on previous value
        "search_context": FeatureConfig(value=True, name="Search Context", description="Allow users to search through metadata, context, and data models", is_lab=False),
    }


class OrganizationSettingsBase(BaseModel):
    organization_id: str
    config: OrganizationSettingsConfig

class OrganizationSettingsCreate(OrganizationSettingsBase):
    pass

class OrganizationSettingsUpdate(BaseModel):
    config: Optional[Dict[str, Any]] = None

class OrganizationSettingsSchema(OrganizationSettingsBase):
    id: str
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class SignupPolicySchema(BaseModel):
    """Read/write shape for the per-org signup policy."""
    enabled: bool = False
    allowed_domains: List[str] = []
    # Optional override of the org's default member role for domain signups.
    # Empty = no override (signups get the default member role).
    auto_invite_role: str = ""


class DefaultMemberRoleSchema(BaseModel):
    """Read/write shape for the org-wide default role for new members."""
    role: str = "member"


class OrgSmtpSchema(BaseModel):
    """Read shape for the org's SMTP server (the password is never returned)."""
    enabled: bool = False
    host: Optional[str] = None
    port: int = 587
    security: str = "starttls"  # "starttls" | "ssl" | "none"
    username: Optional[str] = None
    password_set: bool = False
    from_address: Optional[str] = None
    from_name: Optional[str] = None
    # Advanced TLS: when False, skip certificate verification (self-signed /
    # internal CA relays). Mirrors bow-config's global SMTP ``validate_certs``.
    validate_certs: bool = True
    # Which transport system mail is *actually* leaving through right now:
    # "org_smtp" (this server), "global" (bow-config), or "none". Surfaced so an
    # admin can see at a glance that their relay is or isn't in use, rather than
    # discovering months later that invites went out via bow-config.
    active_source: str = "none"
    # Whether a global bow-config SMTP exists to fall back to when this server
    # is disabled — i.e. whether turning it off means "use the global relay" or
    # "stop sending system mail".
    global_configured: bool = False


class NotifyRecipientPolicySchema(BaseModel):
    """Read/write shape for who the agent may notify outside the org's members.

    While ``enabled``, an address on one of ``allowed_domains`` is accepted as a
    ``notify`` recipient even though it has no account here (exact domain match).
    """
    enabled: bool = False
    allowed_domains: List[str] = []


class ConnectionAlertsUpdate(BaseModel):
    """Body for ``PUT /organization/connection-alerts``."""
    email_enabled: bool


class DashboardSchemaAlertsUpdate(BaseModel):
    """Body for ``PUT /organization/dashboard-schema-alerts``."""
    email_enabled: bool


class OrgSmtpTestRequest(BaseModel):
    """Optional body for the SMTP test. ``to`` defaults to the caller's address.

    Only the caller's own address is accepted — this endpoint sends real mail
    through the organization's relay, so an arbitrary recipient would turn it
    into a spam relay for anyone holding ``manage_settings``.
    """
    to: Optional[str] = None


class OrgSmtpTestResult(BaseModel):
    """Outcome of a real test send, including which transport carried it."""
    success: bool
    # "org_smtp" | "global" | "none" — the transport the message actually used.
    source: Optional[str] = None
    # Which step of the SMTP conversation failed, so the page can name the fix.
    stage: Optional[str] = None
    recipient: Optional[str] = None
    from_address: Optional[str] = None
    error: Optional[str] = None
    # Flat string kept for older clients.
    smtp: Optional[str] = None


class OrgSmtpUpdate(BaseModel):
    """Write shape; ``password`` is only sent when (re)setting it.

    Username/password are optional — relays that accept unauthenticated mail
    from trusted hosts (mirroring bow-config's ``use_credentials=False``) just
    leave them blank and BOW skips SMTP AUTH.
    """
    enabled: bool = False
    host: Optional[str] = None
    port: int = 587
    security: str = "starttls"
    username: Optional[str] = None
    password: Optional[str] = None
    from_address: Optional[str] = None
    from_name: Optional[str] = None
    validate_certs: bool = True

    @validator("host", "username", "from_address", "from_name")
    def _no_header_breaks(cls, v):
        # These end up in SMTP commands / message headers; a CR or LF there is
        # header injection (and crashed the test send with a traceback).
        if v is not None and ("\r" in v or "\n" in v):
            raise ValueError("must not contain line breaks")
        return v


# -- Welcome email ------------------------------------------------------------
# Lengths mirror app.services.email_copy.WELCOME_SUBJECT_MAX / WELCOME_BODY_MAX
# / WELCOME_HTML_MAX.

class WelcomeEmailDraft(BaseModel):
    """Wording for the welcome email. Empty or missing keeps the default.

    ``format`` picks the body that is sent: ``text`` (``body``) or ``html``
    (``html``, the admin's own design). Missing means ``text``."""
    subject: Optional[str] = Field(None, max_length=200)
    body: Optional[str] = Field(None, max_length=5000)
    format: Optional[Literal["text", "html"]] = None
    html: Optional[str] = Field(None, max_length=100_000)


class WelcomeEmailUpdate(WelcomeEmailDraft):
    """Body for ``PUT /organization/welcome-email``. ``custom`` off sends BOW's
    default email; the wording is kept either way."""
    custom: bool


class WelcomeEmailSettings(BaseModel):
    custom: bool
    format: Literal["text", "html"] = "text"
    subject: Optional[str] = None
    body: Optional[str] = None
    html: Optional[str] = None
    # The default wording with placeholders, for the editor's starting point.
    default_subject: str
    default_body: str
    default_html: str
    placeholders: List[str]


class WelcomeEmailRendered(BaseModel):
    subject: str
    # The plain-text body (for an HTML email: the text part derived from it).
    body: str
    # The cleaned HTML exactly as it is sent; None for a plain-text email.
    html: Optional[str] = None


class WelcomeEmailTestResult(BaseModel):
    success: bool
    recipient: Optional[str] = None
    error: Optional[str] = None
