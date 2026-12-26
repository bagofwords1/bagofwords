from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class HarnessAgentRef(BaseModel):
    id: str
    name: str


class HarnessBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    # Only the settings this harness changes: {setting key: value}.
    config: Dict[str, Any] = Field(default_factory=dict)
    # The agents it applies to; empty = a global harness.
    data_source_ids: List[str] = Field(default_factory=list)
    # Global harnesses only. Default: every conversation runs with it unless
    # another harness applies. Public: any member may pick it.
    is_default: bool = False
    is_public: bool = False

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("name is required")
        return v


class HarnessUpdate(BaseModel):
    """Omitted fields are left as they are."""
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=2000)
    config: Optional[Dict[str, Any]] = None
    data_source_ids: Optional[List[str]] = None
    is_default: Optional[bool] = None
    is_public: Optional[bool] = None


class HarnessSchema(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    scope: Literal["global", "agents"]
    agents: List[HarnessAgentRef] = Field(default_factory=list)
    is_default: bool = False
    is_public: bool = False
    owner_user_id: Optional[str] = None
    can_manage: bool = False
    # Apps whose chat runs with it. Counted when one harness is read, not in lists.
    app_count: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class HarnessOption(BaseModel):
    """A harness as the prompt box lists it."""
    id: str
    name: str
    description: Optional[str] = None
    scope: Literal["global", "agents"]
    is_default: bool = False
    # The caller may edit it (the prompt box offers a quick edit).
    can_manage: bool = False


class HarnessAvailable(BaseModel):
    """What the prompt box offers for a conversation: the harnesses this person
    may pick, and the one that runs when they pick none."""
    items: List[HarnessOption] = Field(default_factory=list)
    automatic: Optional[HarnessOption] = None
    # The caller may create harnesses (the prompt box offers "New harness").
    can_create: bool = False


class HarnessSettingSchema(BaseModel):
    key: str
    group: str
    type: Literal["boolean", "integer", "choice", "text"]
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    choices: List[str] = Field(default_factory=list)
    zero_is_unlimited: bool = False
    max_length: Optional[int] = None
    name: str
    description: str = ""
    organization_value: Any = None
    locked: bool = False
    # "system" (deployment or licence) or "organization" (an admin's lock).
    lock: Optional[Literal["system", "organization"]] = None
    # "off" | "lower" | "order": the setting has a strict direction.
    strict: Optional[str] = None
    # "decision_model": the value is a decision model's id; offer a picker.
    picker: Optional[str] = None
    # Superseded: still honoured where set, no longer offered elsewhere.
    retired: bool = False


class HarnessCatalog(BaseModel):
    groups: List[str]
    settings: List[HarnessSettingSchema]


class HarnessGrant(BaseModel):
    principal_type: Literal["user", "group", "role"]
    principal_id: str
    permission: Literal["use", "manage"]
    name: Optional[str] = None


class HarnessAccessUpdate(BaseModel):
    grants: List[HarnessGrant] = Field(default_factory=list)


class HarnessAccess(BaseModel):
    is_public: bool = False
    grants: List[HarnessGrant] = Field(default_factory=list)


class HarnessPrincipal(BaseModel):
    """A person, group or role a harness can be shared with."""
    principal_type: Literal["user", "group", "role"]
    principal_id: str
    name: str


class HarnessOrgDefault(BaseModel):
    """The organization default: the base every harness starts from. Its values
    are the organization's AI settings; ``locked`` are the settings no harness
    may change."""
    groups: List[str]
    settings: List[HarnessSettingSchema]
    locked: List[str] = Field(default_factory=list)
    can_edit: bool = False


class HarnessOrgDefaultUpdate(BaseModel):
    # {setting key: value}: the organization's values to change.
    config: Dict[str, Any] = Field(default_factory=dict)
    # The complete list of locked setting keys; None leaves the locks as they are.
    locked: Optional[List[str]] = None


# ── custom decisions ─────────────────────────────────────────────────────

DecisionWhen = Literal["turn", "step"]
DecisionSensitivity = Literal["low", "medium", "high"]
DecisionAction = Literal["tell", "block", "record", "use_model", "add_agent", "start_fresh", "clean_context"]
CleanKind = Literal["tables", "files", "searches", "instructions"]


class HarnessDecisionBase(BaseModel):
    question: str = Field(..., min_length=3, max_length=300)
    yes_when: Optional[str] = Field(default=None, max_length=1000)
    when: DecisionWhen = "turn"
    sensitivity: DecisionSensitivity = "medium"
    action: DecisionAction = "record"
    # What the agent is told (tell) or the message shown (block).
    note: Optional[str] = Field(default=None, max_length=500)
    reads_result: bool = False
    reads_instructions: bool = False
    # Organization decisions only: no harness may turn it off or change it.
    is_locked: bool = False
    # use_model: the model to run on. add_agent: the agent to put in focus.
    target_id: Optional[str] = Field(default=None, max_length=36)
    # The model that answers this decision; None = the run's decision model.
    answered_by: Optional[str] = Field(default=None, max_length=36)
    # Whether a yes shows in the conversation; None = the action's default
    # (a block or a record stays out of it).
    show_in_conversation: Optional[bool] = None
    # clean_context: the kinds of result it covers; None or all four = everything.
    clean_kinds: Optional[List[CleanKind]] = Field(default=None, max_length=4)


class HarnessDecisionCreate(HarnessDecisionBase):
    pass


class HarnessCreate(HarnessBase):
    # Its own decisions, saved with it: a guardrail harness never exists
    # without its guardrail. At most custom_decisions.MAX_DECISIONS.
    decisions: List[HarnessDecisionCreate] = Field(default_factory=list, max_length=20)


class HarnessDecisionUpdate(BaseModel):
    question: Optional[str] = Field(default=None, min_length=3, max_length=300)
    yes_when: Optional[str] = Field(default=None, max_length=1000)
    when: Optional[DecisionWhen] = None
    sensitivity: Optional[DecisionSensitivity] = None
    action: Optional[DecisionAction] = None
    note: Optional[str] = Field(default=None, max_length=500)
    reads_result: Optional[bool] = None
    reads_instructions: Optional[bool] = None
    is_locked: Optional[bool] = None
    target_id: Optional[str] = Field(default=None, max_length=36)
    answered_by: Optional[str] = Field(default=None, max_length=36)
    show_in_conversation: Optional[bool] = None
    # clean_context: the kinds of result it covers; None or all four = everything.
    clean_kinds: Optional[List[CleanKind]] = Field(default=None, max_length=4)


class HarnessDecisionSchema(HarnessDecisionBase):
    id: str
    source: Literal["organization", "harness"]
    target_name: Optional[str] = None
    answered_by_name: Optional[str] = None
    # On a harness, for an organization decision: what this harness changed
    # it to ("off" or an action), and the action it runs with here.
    override: Optional[Literal["off", "tell", "block", "record"]] = None
    effective_action: Optional[Literal["off", "tell", "block", "record", "use_model", "add_agent", "start_fresh", "clean_context"]] = None


class HarnessDecisionOverride(BaseModel):
    # None puts the decision back to what the organization set.
    action: Optional[Literal["off", "tell", "block", "record"]] = None


class HarnessDecisions(BaseModel):
    """The custom decisions of one harness, or of the organization
    (``own`` only). ``inherited`` are the organization's, as this harness
    runs them."""
    own: List[HarnessDecisionSchema] = Field(default_factory=list)
    inherited: List[HarnessDecisionSchema] = Field(default_factory=list)
    can_edit: bool = False
    limit: int = 20
