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


class HarnessAvailable(BaseModel):
    """What the prompt box offers for a conversation: the harnesses this person
    may pick, and the one that runs when they pick none."""
    items: List[HarnessOption] = Field(default_factory=list)
    automatic: Optional[HarnessOption] = None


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


class HarnessCatalog(BaseModel):
    groups: List[str]
    settings: List[HarnessSettingSchema]


class HarnessGrant(BaseModel):
    principal_type: Literal["user", "group"]
    principal_id: str
    permission: Literal["use", "manage"]
    name: Optional[str] = None


class HarnessAccessUpdate(BaseModel):
    grants: List[HarnessGrant] = Field(default_factory=list)


class HarnessAccess(BaseModel):
    is_public: bool = False
    grants: List[HarnessGrant] = Field(default_factory=list)


class HarnessPrincipal(BaseModel):
    """A person or group a harness can be shared with."""
    principal_type: Literal["user", "group"]
    principal_id: str
    name: str
