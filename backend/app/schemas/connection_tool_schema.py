"""
Connection tool schemas for MCP/API tool management.
"""
from typing import Optional, List

from pydantic import BaseModel


class ConnectionToolSchema(BaseModel):
    """Schema for tool list view."""
    id: str
    name: str
    description: Optional[str] = None
    is_enabled: bool
    policy: str
    policy_locked: bool = False
    effect: Optional[str] = None
    source: Optional[str] = None
    connection_id: str
    input_schema: Optional[dict] = None
    output_schema: Optional[dict] = None
    # The policies this tool may be set to, from the one backend rule set
    # (tool_policy_service.policy_options). Every surface offers these.
    allowed_policies: List[str] = []
    # Why no run is offered this tool at the connection level, or None
    # (tool_availability.UNAVAILABLE_*: the org switch, switched off, denied).
    unavailable_reason: Optional[str] = None

    class Config:
        from_attributes = True


class ConnectionToolUpdate(BaseModel):
    """Schema for updating a single tool."""
    is_enabled: Optional[bool] = None
    policy: Optional[str] = None
    policy_locked: Optional[bool] = None


class BatchToolUpdate(BaseModel):
    """Schema for batch enabling/disabling tools."""
    tool_ids: List[str]
    is_enabled: bool
