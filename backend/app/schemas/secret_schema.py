"""API shapes for secrets (app/models/secret.py). No shape carries a value
out: ``value`` exists on the create and update bodies only."""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

SecretScope = Literal["personal", "org"]


class SecretCreate(BaseModel):
    scope: SecretScope = "personal"
    name: str = Field(..., min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=500)
    value: str = Field(..., min_length=1, max_length=16000)
    is_org_wide: bool = False


class SecretUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=500)
    # Replaces the stored value. Omit to keep it.
    value: Optional[str] = Field(default=None, min_length=1, max_length=16000)
    is_org_wide: Optional[bool] = None


class SecretSchema(BaseModel):
    id: str
    scope: SecretScope
    name: str
    description: Optional[str] = None
    is_org_wide: bool = False
    owner_user_id: Optional[str] = None
    owner_name: Optional[str] = None
    value_updated_at: Optional[datetime] = None
    value_updated_by_name: Optional[str] = None
    last_used_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    can_manage: bool = False
    # Organization list only: who it is shared with, as display names.
    shared_with: List[str] = Field(default_factory=list)


class SharedSecretSchema(BaseModel):
    """An organization secret the caller may use, as their profile shows it."""
    id: str
    name: str
    description: Optional[str] = None
    # How it reaches them: "everyone", "direct", "group", "role" or "admin".
    via: str = "direct"
    via_name: Optional[str] = None
    # True when the caller's own secret of the same name is used instead.
    shadowed: bool = False


class MySecrets(BaseModel):
    personal: List[SecretSchema] = Field(default_factory=list)
    shared: List[SharedSecretSchema] = Field(default_factory=list)
    can_create_org: bool = False


class SecretGrant(BaseModel):
    principal_type: Literal["user", "group", "role"]
    principal_id: str
    permission: Literal["use", "manage"]
    name: Optional[str] = None


class SecretAccessUpdate(BaseModel):
    grants: List[SecretGrant] = Field(default_factory=list)


class SecretAccess(BaseModel):
    is_org_wide: bool = False
    grants: List[SecretGrant] = Field(default_factory=list)


class SecretPrincipal(BaseModel):
    principal_type: Literal["user", "group", "role"]
    principal_id: str
    name: str


class SecretUseSchema(BaseModel):
    id: str
    user_name: Optional[str] = None
    tool_name: Optional[str] = None
    channel: str
    target: Optional[str] = None
    report_id: Optional[str] = None
    created_at: Optional[datetime] = None
