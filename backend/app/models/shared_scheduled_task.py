from sqlalchemy import Column, DateTime, ForeignKey, JSON, String
from sqlalchemy.orm import relationship

from app.models.automation_share import AutomationShare  # noqa: F401 (registers the shares relationship target)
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
    # Who published it. They manage it while they are a full admin of the
    # organization; once they leave or lose that role, its admins do.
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
    # in automation_shares, 'internal' = everyone in the organization.
    visibility = Column(String(20), nullable=False, default="shared", server_default="shared")
    # Last change to what runs (title, prompt, schedule, agents) and which of
    # those fields changed: the "Updated" badge people see on their copy.
    revised_at = Column(DateTime, nullable=True, default=None)
    revised_fields = Column(JSON, nullable=True, default=None)

    # Who it is shared with: automation_shares rows of type 'scheduled_task'.
    # Read-only here; app/services/automation_shares.py writes them.
    shares = relationship(
        "AutomationShare", lazy="selectin", viewonly=True,
        primaryjoin="and_(foreign(AutomationShare.automation_id) == SharedScheduledTask.id, "
                    "AutomationShare.automation_type == 'scheduled_task', "
                    "AutomationShare.deleted_at.is_(None))",
    )
