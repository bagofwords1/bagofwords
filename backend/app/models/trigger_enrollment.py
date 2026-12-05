from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, UniqueConstraint

from app.models.base import BaseSchema


class TriggerEnrollment(BaseSchema):
    """One person who turned a shared trigger on for themselves (migration trigshare01).

    The trigger (a ``webhooks`` row in spawn mode) stays its owner's: one URL,
    one secret, one classifier decision per event. Each enrollment adds a run
    per accepted event, created AS this person, with their own agents, folders,
    quota and default model. The row records nothing of the trigger's own
    setup, so the person never sees its URL, secret or captured events.
    """
    __tablename__ = "trigger_enrollments"
    __table_args__ = (
        UniqueConstraint("webhook_id", "user_id", name="uq_trigger_enrollment_user"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    webhook_id = Column(String(36), ForeignKey("webhooks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    is_active = Column(Boolean, nullable=False, default=False)
    # When the person last looked at the trigger: an owner's later change to
    # what it runs shows them an "Updated" badge until they look again.
    seen_at = Column(DateTime, nullable=True, default=None)
