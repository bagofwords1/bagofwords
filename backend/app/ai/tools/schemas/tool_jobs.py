"""Schemas for the background-run tools (docs/design/background-tool-execution.md)."""
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class ToolJobStatusInput(BaseModel):
    job_id: str = Field(..., description="The job_id a running_in_background result gave you.")


class ToolJobStatusOutput(BaseModel):
    success: bool
    job_id: Optional[str] = None
    tool_name: Optional[str] = None
    status: Optional[str] = None
    elapsed_s: Optional[int] = None
    progress: Optional[Dict[str, Any]] = None
    result_summary: Optional[str] = None
    error: Optional[str] = None


class DebugSlowProbeInput(BaseModel):
    steps: int = Field(5, ge=1, le=10_000, description="Progress steps to emit.")
    step_s: float = Field(1.0, ge=0.0, le=120.0, description="Seconds per step.")
    fail_at: Optional[int] = Field(None, ge=1, description="Fail at this step (1-based).")
