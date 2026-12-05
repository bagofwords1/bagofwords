from sqlalchemy import Column, String, ForeignKey, Boolean, JSON, DateTime, Text, Index, text
from sqlalchemy.orm import relationship
from app.models.base import BaseSchema


def describe_schedule(cron_schedule, run_once_at) -> str:
    """The schedule as plain text for LLM context. A one-time task's cron is
    only a placeholder, so it is described by its instant instead."""
    if run_once_at is not None:
        return f"One-time at {run_once_at.isoformat(timespec='minutes')} UTC"
    return cron_schedule


class ScheduledPrompt(BaseSchema):
    __tablename__ = 'scheduled_prompts'
    __table_args__ = (
        # One live copy of a shared task per person (sharedtask01): two
        # "Turn on" clicks at once must not leave two copies running.
        Index('uq_scheduled_prompts_template_user_live', 'template_id', 'user_id', unique=True,
              sqlite_where=text('template_id IS NOT NULL AND deleted_at IS NULL'),
              postgresql_where=text('template_id IS NOT NULL AND deleted_at IS NULL')),
    )
    agent_folder_ids = Column(JSON, nullable=True)

    report_id = Column(String(36), ForeignKey('reports.id'), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey('users.id'), nullable=False)
    # Display name for the task. Nullable: rows created before titles existed
    # fall back to the host report's title (or a prompt snippet) in the UI.
    title = Column(String, nullable=True)
    prompt = Column(JSON, nullable=False)  # PromptSchema-compatible JSON: {"content": "...", ...}
    cron_schedule = Column(String, nullable=False)
    # One-time task: the UTC instant it runs at. When set, the task fires once
    # (an APScheduler date job) and deactivates itself, and cron_schedule holds
    # the ONE_TIME_CRON placeholder. Null = recurring on cron_schedule.
    run_once_at = Column(DateTime, nullable=True, default=None)
    # Routing: False (default) = run in the host report, keeping cross-run
    # memory (trend commentary via past_observations). True = spawn a fresh
    # report per run — clean dated snapshots, no context growth. Mirrors the
    # trigger webhooks' spawn mode (docs/design/agent-triggers.md §6.3).
    spawn_new_report = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    last_run_at = Column(DateTime, nullable=True, default=None)
    notification_subscribers = Column(JSON, nullable=True, default=None)  # [{type, id/address}]
    # The agents this task's runs use, as data source ids. NULL = the host
    # report's agents (the behavior before tasks had their own). Each run
    # re-checks access, so an agent the task's owner lost is skipped.
    data_source_ids = Column(JSON, nullable=True, default=None)
    # Set when this row is someone's own copy of a shared scheduled task: the
    # definition's prompt, agents and cadence are copied here, and only
    # is_active and personal_time belong to the person.
    template_id = Column(String(36), ForeignKey('shared_scheduled_tasks.id'), nullable=True, index=True)
    # The person's own time of day ("HH:MM", org timezone) replacing the
    # shared definition's; null = the definition's time.
    personal_time = Column(String(5), nullable=True, default=None)
    # When the person last saw their shared task's definition; an edit after
    # this shows them an "Updated" badge.
    template_seen_at = Column(DateTime, nullable=True, default=None)
    # What a run does: 'prompt' (default) runs the agent with `prompt`;
    # 'broadcast' fires the linked broadcast (docs/design/broadcasts-plan.md
    # §7): re-runs its saved steps and sends, or waits for approval.
    target_type = Column(String(20), nullable=False, default="prompt", server_default="prompt")
    broadcast_id = Column(String(36), nullable=True, index=True)

    report = relationship("Report", back_populates="scheduled_prompts", lazy='selectin')
    user = relationship("User", lazy='select')
    completions = relationship("Completion", back_populates="scheduled_prompt", lazy='select')
