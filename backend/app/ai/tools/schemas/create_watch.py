from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.watch_schema import WatchRule


class CreateWatchInput(BaseModel):
    """Input schema for the create_watch tool."""

    title: str = Field(..., min_length=1, max_length=120, description="A short name (2-5 words), e.g. 'Daily orders'.")
    result_id: Optional[str] = Field(None, description=(
        "The result to watch: a query_id or viz_id from a create_data result in this conversation. "
        "Give this or entity_id."))
    entity_id: Optional[str] = Field(None, description="Watch a saved query instead: its id from <entities>.")
    rule: WatchRule = Field(..., description=(
        "When it trips. Use the exact column names the result returned. For 'any row at all' set has_rows=true."))
    interval_minutes: Optional[int] = Field(None, ge=1, le=60 * 24 * 7, description=(
        "Check every N minutes. Give this or cron_schedule, not both."))
    cron_schedule: Optional[str] = Field(None, description=(
        "Check at a time of day: a 5-field cron with one minute and one hour, in the organization's time zone, "
        "e.g. '0 8 * * 1-5' for weekdays at 8:00."))
    prompt: Optional[str] = Field(None, description=(
        "Only when the user asked for work to be done on a trip, not only to be told: the full, self-contained "
        "prompt to run. It runs in this conversation, as a new turn. Leave out to notify."))
    new_session: bool = Field(False, description=(
        "Set true only when the user wants each run in a conversation of its own instead of this one."))
    trip_after: int = Field(1, ge=1, le=20, description="Trip only after this many matching checks in a row.")
    notify_on_normal: bool = Field(True, description="Also tell the user when it is back to normal.")
    remind_every_hours: Optional[int] = Field(None, ge=1, le=720, description="Remind every N hours while it stays tripped.")
    keep_fixed_dates: bool = Field(False, description=(
        "Set true only when the user asked for those exact dates, e.g. 'since 1 December'."))


class CreateWatchOutput(BaseModel):
    success: bool
    watch_id: Optional[str] = None
    title: Optional[str] = None
    started: bool = False
    rule: Optional[dict] = None
    value: Optional[dict] = None
    matched: Optional[bool] = None
    cron_schedule: Optional[str] = None
    interval_minutes: Optional[int] = None
    action: Optional[Literal["notify", "prompt"]] = None
    prompt: Optional[str] = None
    trip_after: Optional[int] = None
    notify_on_normal: Optional[bool] = None
    remind_every_hours: Optional[int] = None
    fixed_dates: List[str] = Field(default_factory=list)
    error: Optional[str] = None
