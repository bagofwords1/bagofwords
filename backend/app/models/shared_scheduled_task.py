from sqlalchemy import CheckConstraint, Column, ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.models.base import BaseSchema


class SharedScheduledTask(BaseSchema):
    """A scheduled task an admin publishes for others to run (migration sharedtask01).

    The definition never runs by itself: it has no host report and no cron job.
    Each person it is shared with turns it on for themselves, which creates a
    personal ``scheduled_prompts`` row (``template_id`` = this id) on a report
    they own. That row runs AS them — their agents, rows, quota and model —
    through the ordinary scheduled-prompt path. Editing the definition is
    copied onto every personal row; deleting it turns them all off.
    """
    __tablename__ = "shared_scheduled_tasks"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    # Who published it. Informational only: the definition outlives its
    # author, and any full admin of the organization may manage it.
    created_by = Column(String(36), ForeignKey("users.id"), nullable=True)
    title = Column(String, nullable=False)
    prompt = Column(JSON, nullable=False)  # PromptSchema-compatible JSON
    # Recurring only, with a fixed minute and hour ("30 8 * * 1-5"): that is
    # what a person's own time of day replaces. Every run gets a fresh report
    # (spawn_new_report), so each one re-checks the person's agent access.
    cron_schedule = Column(String, nullable=False)
    data_source_ids = Column(JSON, nullable=True, default=None)
    agent_folder_ids = Column(JSON, nullable=True, default=None)
    # Who may turn it on, as on a dashboard: 'shared' = the people and groups
    # in scheduled_task_shares, 'internal' = everyone in the organization.
    visibility = Column(String(20), nullable=False, default="shared", server_default="shared")

    shares = relationship("ScheduledTaskShare", lazy="selectin", cascade="all, delete-orphan",
                          primaryjoin="and_(ScheduledTaskShare.task_id == SharedScheduledTask.id, "
                                      "ScheduledTaskShare.deleted_at.is_(None))")


class ScheduledTaskShare(BaseSchema):
    """One person or one group a shared scheduled task is shared with."""
    __tablename__ = "scheduled_task_shares"
    __table_args__ = (
        UniqueConstraint("task_id", "user_id", name="uq_scheduled_task_share_user"),
        UniqueConstraint("task_id", "group_id", name="uq_scheduled_task_share_group"),
        CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_scheduled_task_shares_one_principal",
        ),
    )

    task_id = Column(String(36), ForeignKey("shared_scheduled_tasks.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    group_id = Column(String(36), ForeignKey("groups.id", ondelete="CASCADE"), nullable=True, index=True)
