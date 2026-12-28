from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime
from app.schemas.base import OptionalNaiveUTCInput, OptionalUTCDatetime


class ApiKeyCreate(BaseModel):
    name: str = Field(default="Default", max_length=255)
    expires_at: OptionalNaiveUTCInput = None


class ApiKeyResponse(BaseModel):
    id: str
    name: str
    key_prefix: str
    created_at: datetime
    expires_at: OptionalUTCDatetime = None
    last_used_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ApiKeyCreated(ApiKeyResponse):
    """Response when creating a new API key - includes the full key (shown only once)"""
    key: str


class ApiKeyPolicy(BaseModel):
    """GET /api_keys/policy: what the org allows for personal API keys."""
    # Org setting allow_user_api_keys. False: no new keys, and existing
    # personal keys do not authenticate until it is turned back on.
    personal_keys_allowed: bool
    # Org setting mcp_enabled (the whole MCP endpoint, tokens and OAuth).
    mcp_enabled: bool
    # Org setting api_key_max_lifetime_days: the longest a new personal key may
    # live. None = no limit (a key may never expire).
    max_lifetime_days: Optional[int] = None
