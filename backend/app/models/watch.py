from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import relationship

from app.ee.encryption import EncryptedJSON, EncryptedText
from app.models.automation_share import AutomationShare  # noqa: F401 (registers the shares relationship target)
from app.models.base import BaseSchema

ACTION_NOTIFY = "notify"
ACTION_PROMPT = "prompt"

STATUS_WAITING = "waiting"    # not checked yet (new, or its rule or query just changed)
STATUS_NORMAL = "normal"
STATUS_TRIPPED = "tripped"
STATUS_NO_DATA = "no_data"
STATUS_ERROR = "error"


class WatchDefinition:
    """What a watch checks, when, and what it does. Held by a person's own
    watch and by the shared definition its copies are made from."""

    title = Column(String, nullable=False)
    # Its own copy of the query, so an edit or a delete of the original never
    # silently changes what is watched. Never sent to a reader who may not
    # view code.
    code = Column(EncryptedText, nullable=False)
    parameters = Column(JSON, nullable=True, default=list)
    applied_params = Column(EncryptedJSON(none_as_null=True), nullable=True, default=None)
    data_source_ids = Column(JSON, nullable=False, default=list)
    # Where the query came from, for display only.
    source_step_id = Column(String(36), nullable=True)
    source_report_id = Column(String(36), nullable=True)
    source_entity_id = Column(String(36), nullable=True)

    rule = Column(JSON, nullable=False)  # app/schemas/watch_schema.py WatchRule
    trip_after = Column(Integer, nullable=False, default=1)

    # Exactly one of these: a daily time (cron, organization timezone) or an interval.
    cron_schedule = Column(String, nullable=True)
    interval_minutes = Column(Integer, nullable=True)

    action = Column(String(16), nullable=False, default=ACTION_NOTIFY)
    prompt = Column(JSON, nullable=True)  # PromptSchema-compatible JSON
    agent_ids = Column(JSON, nullable=True)
    agent_folder_ids = Column(JSON, nullable=True)
    notify_on_normal = Column(Boolean, nullable=False, default=True)
    remind_every_hours = Column(Integer, nullable=True)


class SharedWatch(WatchDefinition, BaseSchema):
    """A watch an admin shares (migration watches01). It never runs: each
    person turns it on and gets their own ``watches`` row, which checks as
    them. See app/services/shared_watch_service.py."""
    __tablename__ = "shared_watches"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    created_by = Column(String(36), ForeignKey("users.id"), nullable=True)
    # 'shared' = the people and groups in automation_shares, 'internal' = everyone.
    visibility = Column(String(20), nullable=False, default="shared")
    # Last change to what runs, and which fields: the "Updated" badge.
    revised_at = Column(DateTime, nullable=True, default=None)
    revised_fields = Column(JSON, nullable=True, default=None)

    shares = relationship(
        "AutomationShare", lazy="selectin", viewonly=True,
        primaryjoin="and_(foreign(AutomationShare.automation_id) == SharedWatch.id, "
                    "AutomationShare.automation_type == 'watch', "
                    "AutomationShare.deleted_at.is_(None))",
    )


class Watch(WatchDefinition, BaseSchema):
    """A query checked on a schedule against a simple rule, as its owner."""
    __tablename__ = "watches"
    __table_args__ = (
        Index("ix_watches_due", "is_active", "next_check_at"),
        # One live copy of a shared watch per person.
        Index("uq_watches_template_user_live", "template_id", "user_id", unique=True,
              sqlite_where=text("template_id IS NOT NULL AND deleted_at IS NULL"),
              postgresql_where=text("template_id IS NOT NULL AND deleted_at IS NULL")),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id"), nullable=False, index=True)
    # Proposed in chat and not started yet: hidden from the lists, never checked.
    is_draft = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    # Whether a trip starts the prompt by itself. The person's own choice: off
    # on a copy of a shared watch until they turn it on, so one event does not
    # start a run for everyone. Off = the alert offers "Run the prompt".
    auto_run = Column(Boolean, nullable=False, default=True)

    # The owner's conversation its prompt runs in (migration watches03). Null =
    # a new session each time, always so on a copy of a shared watch.
    run_report_id = Column(String(36), nullable=True)

    # A person's copy of a shared watch.
    template_id = Column(String(36), ForeignKey("shared_watches.id"), nullable=True, index=True)
    personal_time = Column(String(5), nullable=True)
    template_seen_at = Column(DateTime, nullable=True)

    # Scheduling: one job picks up what is due (app/services/watch_runner.py).
    next_check_at = Column(DateTime, nullable=True)
    claimed_until = Column(DateTime, nullable=True)
    # Counts edits that change what is checked: a check that started before
    # one is thrown away.
    revision = Column(Integer, nullable=False, default=0)

    status = Column(String(16), nullable=False, default=STATUS_WAITING)
    match_streak = Column(Integer, nullable=False, default=0)
    failure_streak = Column(Integer, nullable=False, default=0)
    # Set while the rule is tripped, also through "no data" and failed checks.
    tripped_at = Column(DateTime, nullable=True)
    last_notified_at = Column(DateTime, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_value = Column(EncryptedJSON(none_as_null=True), nullable=True)
    error_code = Column(String(40), nullable=True)
    error_message = Column(EncryptedText, nullable=True)
    # The latest trip, and the one prompt run it may start.
    trip_check_id = Column(String(36), nullable=True)
    prompt_started_at = Column(DateTime, nullable=True)
    prompt_report_id = Column(String(36), nullable=True)
    # What the last check found and is still to be acted on (migration watches02).
    pending_event = Column(String(16), nullable=True)
    pending_since = Column(DateTime, nullable=True)


class WatchCheck(BaseSchema):
    """One check of one watch. Kept for the organization's watch history setting."""
    __tablename__ = "watch_checks"
    __table_args__ = (Index("ix_watch_checks_watch_time", "watch_id", "checked_at"),)

    watch_id = Column(String(36), ForeignKey("watches.id", ondelete="CASCADE"), nullable=False)
    checked_at = Column(DateTime, nullable=False)
    status = Column(String(16), nullable=False)
    # What was compared, and up to a few of the rows that matched.
    value = Column(EncryptedJSON(none_as_null=True), nullable=True)
    matched = Column(Boolean, nullable=True)
    tripped = Column(Boolean, nullable=False, default=False)  # this check started the trip
    error_code = Column(String(40), nullable=True)
    report_id = Column(String(36), nullable=True)  # the session a trip started
