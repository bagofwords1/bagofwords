from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, UniqueConstraint

from app.models.base import BaseSchema

# The kinds of automation a share row can point at. One table for all of them,
# so every kind shares the same audience model (people, groups or the whole
# organization) and the same access checks (app/services/automation_shares.py).
AUTOMATION_SCHEDULED_TASK = "scheduled_task"   # shared_scheduled_tasks.id
AUTOMATION_TRIGGER = "trigger"                  # webhooks.id (spawn-mode triggers)
AUTOMATION_WATCH = "watch"
AUTOMATION_TYPES = (AUTOMATION_SCHEDULED_TASK, AUTOMATION_TRIGGER, AUTOMATION_WATCH)


class AutomationShare(BaseSchema):
    """One person or one group an automation is shared with (migration sharedtask01).

    ``automation_id`` points at a different table for each ``automation_type``,
    so it has no foreign key: the owning service removes the rows when it
    removes the automation. ``organization_id`` keeps every row scoped to its
    organization on its own.
    """
    __tablename__ = "automation_shares"
    __table_args__ = (
        UniqueConstraint("automation_type", "automation_id", "user_id", name="uq_automation_share_user"),
        UniqueConstraint("automation_type", "automation_id", "group_id", name="uq_automation_share_group"),
        CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_automation_shares_one_principal",
        ),
        Index("ix_automation_shares_automation", "automation_type", "automation_id"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    automation_type = Column(String(32), nullable=False)
    automation_id = Column(String(36), nullable=False)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    group_id = Column(String(36), ForeignKey("groups.id", ondelete="CASCADE"), nullable=True, index=True)
