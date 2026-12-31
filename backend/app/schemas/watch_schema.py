from datetime import datetime
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.completion_schema import PromptSchema


class WatchCondition(BaseModel):
    column: str = Field(..., min_length=1, description="A column the query returns.")
    type: Literal["number", "text", "date", "bool"] = Field(..., description="The column's type.")
    op: str = Field(..., description=(
        "number: lt, gt, eq, ne. text: eq, ne, contains, not_contains. "
        "date: older_than, before, after. bool: is_true, is_false."))
    value: Any = Field(None, description=(
        "What to compare with. older_than: how many `unit`s. before/after: YYYY-MM-DD. bool: leave out."))
    unit: Optional[Literal["hours", "days"]] = Field(None, description="Only for older_than.")

    @model_validator(mode="after")
    def _check(self):
        from app.services.watch_rules import OPERATORS

        if self.op not in OPERATORS[self.type]:
            raise ValueError(f"'{self.op}' is not a condition for a {self.type} column "
                             f"(use {', '.join(OPERATORS[self.type])})")
        if self.type == "bool":
            self.value = None
        elif self.type == "number" or self.op == "older_than":
            try:
                self.value = float(self.value)
            except (TypeError, ValueError):
                raise ValueError(f"'{self.column}' needs a number") from None
            if self.op == "older_than" and self.value <= 0:
                raise ValueError("older_than needs a number above 0")
            if self.value.is_integer():
                self.value = int(self.value)
        elif self.type == "date":
            try:
                datetime.fromisoformat(str(self.value))
            except ValueError:
                raise ValueError(f"'{self.column}' needs a date (YYYY-MM-DD)") from None
            self.value = str(self.value)
        else:
            self.value = str(self.value if self.value is not None else "").strip()
            if not self.value:
                raise ValueError(f"'{self.column}' needs a value")
        self.unit = (self.unit or "days") if self.op == "older_than" else None
        return self


class WatchRule(BaseModel):
    has_rows: bool = Field(False, description="Trip when the query returns any row at all; no conditions then.")
    match: Literal["all", "any"] = "all"
    rows: Literal["latest", "any", "sum", "avg"] = Field("any", description=(
        "Which rows the conditions read: the latest row (by the first date column), any row, "
        "or the total or average of all rows (number columns only)."))
    conditions: List[WatchCondition] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _check(self):
        if self.has_rows:
            self.conditions = []
            return self
        if not self.conditions:
            raise ValueError("Add a condition")
        if self.rows in ("sum", "avg") and any(c.type != "number" for c in self.conditions):
            raise ValueError("A total or an average needs number columns")
        return self


class WatchSource(BaseModel):
    """Where to copy the query from. Code is never taken from the request."""
    step_id: Optional[str] = None
    entity_id: Optional[str] = None
    watch_id: Optional[str] = None  # an existing watch: its own copy

    @model_validator(mode="after")
    def _one(self):
        if sum(bool(v) for v in (self.step_id, self.entity_id, self.watch_id)) != 1:
            raise ValueError("Give one of step_id, entity_id or watch_id")
        return self


class WatchPreviewRequest(WatchSource):
    rule: Optional[WatchRule] = None


class _WatchFields(BaseModel):
    @field_validator("prompt", mode="after", check_fields=False)
    @classmethod
    def _prompt(cls, v):
        if v is None:
            return None
        from app.utils.reasoning_effort import normalize_prompt_json_effort
        PromptSchema(**v)
        return normalize_prompt_json_effort(v)


class WatchCreate(_WatchFields, WatchSource):
    title: str = Field(..., min_length=1, max_length=120)
    rule: WatchRule
    trip_after: int = Field(1, ge=1, le=20)
    cron_schedule: Optional[str] = None
    interval_minutes: Optional[int] = Field(None, ge=1, le=60 * 24 * 7)
    action: Literal["notify", "prompt"] = "notify"
    prompt: Optional[dict] = None
    agent_ids: List[str] = Field(default_factory=list, max_length=50)
    agent_folder_ids: List[str] = Field(default_factory=list, max_length=50)
    notify_on_normal: bool = True
    remind_every_hours: Optional[int] = Field(None, ge=1, le=24 * 30)
    auto_run: bool = True
    run_report_id: Optional[str] = None  # the person's conversation the prompt runs in; null = a new session each time


class WatchUpdate(_WatchFields):
    """Omitted = unchanged."""
    title: Optional[str] = Field(None, min_length=1, max_length=120)
    rule: Optional[WatchRule] = None
    trip_after: Optional[int] = Field(None, ge=1, le=20)
    cron_schedule: Optional[str] = None
    interval_minutes: Optional[int] = Field(None, ge=1, le=60 * 24 * 7)
    action: Optional[Literal["notify", "prompt"]] = None
    prompt: Optional[dict] = None
    agent_ids: Optional[List[str]] = Field(None, max_length=50)
    agent_folder_ids: Optional[List[str]] = Field(None, max_length=50)
    notify_on_normal: Optional[bool] = None
    remind_every_hours: Optional[int] = Field(None, ge=1, le=24 * 30)  # null = off
    is_active: Optional[bool] = None
    auto_run: Optional[bool] = None
    run_report_id: Optional[str] = None  # null = a new session each time
    personal_time: Optional[str] = None  # copies of a shared daily watch; null = its own time
    seen: Optional[bool] = None


class WatchRunPrompt(BaseModel):
    trip_check_id: Optional[str] = None  # the trip it was offered for; none = the latest


class WatchSharing(BaseModel):
    visibility: Literal["private", "shared", "internal"]
    user_ids: List[str] = Field(default_factory=list)
    group_ids: List[str] = Field(default_factory=list)


class WatchTurnOn(BaseModel):
    personal_time: Optional[str] = None
    auto_run: bool = False


class WatchDuplicate(BaseModel):
    title: Optional[str] = Field(None, max_length=120)
    turn_off_copy: bool = True
