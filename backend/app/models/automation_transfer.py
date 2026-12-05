from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, String

from app.models.base import BaseSchema

TRANSFER_PENDING = "pending"
TRANSFER_ACCEPTED = "accepted"
TRANSFER_DECLINED = "declined"
TRANSFER_CANCELLED = "cancelled"


class AutomationTransfer(BaseSchema):
    """A request to hand an automation to a new owner (migration trigshare01).

    Nothing changes hands until ``to_user_id`` accepts: an automation runs as
    its owner, on their access and quota, so nobody is made to own one without
    agreeing. ``automation_type``/``automation_id`` follow automation_shares
    (a trigger's webhooks.id, or a shared scheduled task's id).
    """
    __tablename__ = "automation_transfers"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    automation_type = Column(String(32), nullable=False)
    automation_id = Column(String(36), nullable=False, index=True)
    from_user_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    to_user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status = Column(String(16), nullable=False, default=TRANSFER_PENDING)
    # Triggers only: issue a new secret (and, for secret-URL triggers, a new
    # URL) on accept, so the previous owner's copy of it stops working.
    rotate_secret = Column(Boolean, nullable=False, default=False)
    decided_at = Column(DateTime, nullable=True, default=None)
    # What the new owner could not use and was dropped on accept:
    # {"agents": [...names], "folders": n, "project": name, "model": true}
    dropped = Column(JSON, nullable=True, default=None)
