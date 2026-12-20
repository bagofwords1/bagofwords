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


class HarnessCreate(HarnessBase):
    pass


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
