from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class BroadcastDetailInput(BaseModel):
    step_id: str = Field(..., description="A create_data step with MANY rows per person (e.g. their open deals).")
    key_column: str = Field(..., description="Column in that step holding the same key as the recipients table.")
    mode: Literal["file", "inline"] = Field("file", description="file = an .xlsx of their rows (≤1,000); inline = their rows (≤10) in the message: with ai_prompt the model writes them into its text, as ai_prompt asks; without it they are added as a small table.")
    limit: Optional[int] = None
    filename: Optional[str] = None


_CRON_HELP = (
    "A 5-field cron: 'minute hour day-of-month month day-of-week', in the organization's timezone. The minute "
    "must be a single number (at most hourly). Day of week: 0=Sunday ... 6=Saturday. Examples: '0 18 * * 4' = "
    "every Thursday at 18:00, '0 8 10 * *' = the 10th of every month at 08:00, '0 9 * * 0-4' = Sunday to "
    "Thursday at 09:00."
)


class BroadcastScheduleInput(BaseModel):
    cron: str = Field(..., description=_CRON_HELP)
    mode: Literal["saved", "agent"] = Field(
        "saved", description="saved = rerun the broadcast's saved queries on fresh data (the usual choice); "
                             "agent = have the agent redo the analysis each time (only when the question itself "
                             "must be re-asked).")


class CreateBroadcastInput(BaseModel):
    """Send one message to many people, each optionally with their own numbers.

    Two shapes:
    - **Personal**: ``recipients_step_id`` is the FINAL create_data step of the
      analysis, one row per person, with a unique ``key_column`` (an email, or
      an id matched to a member attribute via ``match_attribute``) and the
      facts for that person (their value, team average, rank...). Optional
      columns: ``send`` (false skips the row), ``reason``, ``angle``,
      ``subject``/``body`` (used as written). ``recipients_step_id`` may be
      omitted: the newest table with ``key_column`` is used.
    - **Same message**: ``audience_groups`` / ``audience_emails`` with no
      recipients step; ``shared_step_ids`` give everyone the same data.

    The user reviews samples on a card and approves or asks for changes.

    Revising (``broadcast_id`` given) changes only the fields passed. ``None``
    is "not passed", so every optional field defaults to it: the tool runner
    fills defaults in before the tool sees the call, and any other default
    would be indistinguishable from a value the model chose. An empty list or
    string removes what was there.
    """

    title: str = Field(..., description="Short name, e.g. 'Weekly quota update'.")
    broadcast_id: Optional[str] = Field(None, description="Revise this existing broadcast (after the user asked for changes) instead of creating a new one. Only the fields you pass change; the rest stay as they are. Pass an empty list or string to remove one (details=[] or ai_prompt='').")
    recipients_step_id: Optional[str] = Field(None, description="Omit to use the newest table in this conversation that has key_column; when revising, omit to keep the current table, and pass the new table's id after rebuilding it. Otherwise the step_id (or query/visualization id) of the create_data table with one row per person, copied from its result; never write an id from memory.")
    key_column: Optional[str] = Field(None, description="Unique column identifying the person (email or id).")
    match_attribute: Optional[str] = Field(None, description="Member attribute the key matches (e.g. salesforce_owner_id). Omit when the key is an email.")
    run_as_recipient: Optional[bool] = Field(None, description="Rerun the steps as each recipient (row-level security / viewer.* params). Detected automatically when omitted.")
    audience_groups: Optional[List[str]] = Field(None, description="Group names (same message for everyone, or the audience when running as each recipient).")
    audience_emails: Optional[List[str]] = Field(None, description="Member emails.")
    shared_step_ids: Optional[List[str]] = Field(None, description="Steps shown the same to everyone (e.g. team leaderboard).")
    details: Optional[List[BroadcastDetailInput]] = Field(None, description="Steps with many rows per person.")
    subject: Optional[str] = Field(None, description="Subject; may use {{column}} merge fields and {{first_name}}.")
    template: Optional[str] = Field(None, description="Fixed text with {{column}} merge fields; put {{ai}} where the AI-written part goes. Leave empty for a fully AI-written message.")
    ai_prompt: Optional[str] = Field(None, description="Instructions for the model that writes each person's message from their row (tone, what to highlight, length).")
    channels: Optional[List[Literal["in_app", "email", "slack", "whatsapp"]]] = Field(
        None,
        description="Default for a new broadcast: in_app and email. in_app for members, then the first external channel that reaches each person, in this order. whatsapp goes out only within 24h of the person's last message to the bot; otherwise it waits for them to write, and after the org's WhatsApp wait (7 days by default) goes by the next channel listed (put email after whatsapp).")
    schedule: Optional[BroadcastScheduleInput] = Field(
        None, description="Send it again on a schedule ('every Thursday at 18:00', 'monthly on the 10th'). Saved "
                          "on the broadcast itself; each scheduled run writes the messages and waits for someone "
                          "to approve them, unless the Broadcast panel is set to send scheduled runs "
                          "without approval. To change only the schedule of an existing broadcast, use "
                          "schedule_broadcast instead.")


class RunBroadcastInput(BaseModel):
    """Run an existing broadcast again, optionally on a new recipients step
    (scheduled 'rerun the agent' mode). The run always waits for a person to
    approve it."""

    broadcast_id: str
    recipients_step_id: Optional[str] = Field(None, description="The new create_data step to send from, if the analysis was redone.")


class ScheduleBroadcastInput(BaseModel):
    """Set, change or remove the schedule of an existing broadcast. Nothing is
    sent now; each scheduled run writes the messages and waits for approval,
    unless the Broadcast panel is set to send scheduled runs without it."""

    broadcast_id: str = Field(..., description="The broadcast to schedule (see <broadcasts> in the context).")
    cron: Optional[str] = Field(..., description=_CRON_HELP + " null removes the schedule.")
    mode: Literal["saved", "agent"] = Field("saved", description=BroadcastScheduleInput.model_fields["mode"].description)


class ScheduleBroadcastOutput(BaseModel):
    success: bool
    broadcast_id: Optional[str] = None
    cron: Optional[str] = None
    mode: Optional[str] = None
    message: Optional[str] = None


class BroadcastSampleOut(BaseModel):
    delivery_id: str
    recipient: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None
    status: str
    checks: List[Dict[str, Any]] = Field(default_factory=list)


class CreateBroadcastOutput(BaseModel):
    success: bool
    # "sending", "scheduled", "rejected" and "timed_out" are only in results
    # saved when the tool still waited for the answer.
    status: Literal["awaiting_review", "waiting_approval", "invalid", "permission_denied", "disabled", "failed",
                    "draft", "sending", "scheduled", "rejected", "timed_out"]
    message: Optional[str] = None
    broadcast_id: Optional[str] = None
    run_id: Optional[str] = None
    feedback: Optional[str] = None
    to_send: int = 0
    skipped: int = 0
    unreachable: int = 0
    failed: int = 0
    samples: List[BroadcastSampleOut] = Field(default_factory=list)
