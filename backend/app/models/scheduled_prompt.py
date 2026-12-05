from sqlalchemy import Column, String, ForeignKey, Boolean, JSON, DateTime, Text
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
    # What a run does: 'prompt' (default) runs the agent with `prompt`;
    # 'broadcast' fires the linked broadcast (docs/design/broadcasts-plan.md
    # §7): re-runs its saved steps and sends, or waits for approval.
    target_type = Column(String(20), nullable=False, default="prompt", server_default="prompt")
    broadcast_id = Column(String(36), nullable=True, index=True)

    report = relationship("Report", back_populates="scheduled_prompts", lazy='selectin')
    user = relationship("User", lazy='select')
    completions = relationship("Completion", back_populates="scheduled_prompt", lazy='select')
