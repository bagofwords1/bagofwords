from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.watch_schema import WatchRule


class EditWatchInput(BaseModel):
    """Input schema for the edit_watch tool. Omitted fields stay as they are."""

    watch_id: str = Field(..., min_length=1, description="The watch's id, from the <watches> block or a create_watch result.")
    action: Literal["change", "pause", "resume", "delete"] = Field("change", description=(
        "'change' applies the fields below. 'delete' only when the user asked to delete it."))
    title: Optional[str] = Field(None, min_length=1, max_length=120)
    rule: Optional[WatchRule] = Field(None, description="The whole new rule, not only what changed.")
    interval_minutes: Optional[int] = Field(None, ge=1, le=60 * 24 * 7, description="Switches to checking every N minutes.")
    cron_schedule: Optional[str] = Field(None, description="Switches to a time of day (5-field cron, one minute and one hour).")
    prompt: Optional[str] = Field(None, description="Run this prompt on a trip. An empty string goes back to only notifying.")
    new_session: Optional[bool] = Field(None, description=(
        "Where its prompt runs: true = a new session each time, false = this conversation."))
    trip_after: Optional[int] = Field(None, ge=1, le=20)
    notify_on_normal: Optional[bool] = None
    remind_every_hours: Optional[int] = Field(None, ge=0, le=720, description="0 turns reminders off.")


class EditWatchOutput(BaseModel):
    success: bool
    watch_id: Optional[str] = None
    title: Optional[str] = None
    action: Optional[str] = None
    status: Optional[str] = None
    rule: Optional[dict] = None
    cron_schedule: Optional[str] = None
    interval_minutes: Optional[int] = None
    error: Optional[str] = None
