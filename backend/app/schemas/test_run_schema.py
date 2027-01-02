from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime


class TestRunBatchCreate(BaseModel):
    case_ids: Optional[List[str]] = None
    suite_id: Optional[str] = None
    trigger_reason: Optional[str] = "manual"
    # Build system: optionally specify which instruction build to use
    # If None, uses the current main build (is_main=True)
    build_id: Optional[str] = None
    # The conversation that asked for this run. Set it and the run reports back
    # there when it finishes, exactly as an agent-initiated ``run_eval`` does —
    # without it a run started from the UI is anonymous (see the TestRun model:
    # "UI/API runs have no origin conversation and never wake anyone"), so its
    # result exists only in whatever browser tab launched it. The caller's
    # access to the report is verified server-side.
    origin_report_id: Optional[str] = None
    wake_on_finish: bool = False
    # See TestRunCreate.skip_unrunnable.
    skip_unrunnable: bool = False


class TestRunResponse(BaseModel):
    """Response schema for test run with build info."""
    id: str
    title: str
    suite_ids: str
    requested_by_user_id: Optional[str] = None
    trigger_reason: Optional[str] = None
    status: str
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    summary_json: Optional[dict] = None
    # Build system
    build_id: Optional[str] = None
    build_number: Optional[int] = None  # Denormalized for display
    
    class Config:
        from_attributes = True

