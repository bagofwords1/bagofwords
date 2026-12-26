from sqlalchemy import JSON, Column, ForeignKey, Index, String, UniqueConstraint

from app.models.base import BaseSchema


class WhatsAppInboundMessage(BaseSchema):
    """A WhatsApp message waiting to be grouped with the ones sent with it.

    WhatsApp delivers every photo of an album as its own webhook, possibly to
    different backend workers. They wait here for a few seconds so that they
    reach the agent as one message (app/services/whatsapp_inbound_buffer.py).

    A row is unclaimed until a flush stamps ``batch_id`` on it; claimed rows
    lose their payload and stay for a day so a redelivery is recognized.
    """

    __tablename__ = "whatsapp_inbound_messages"
    __table_args__ = (
        UniqueConstraint("platform_id", "message_id", name="uq_whatsapp_inbound_message"),
        Index("ix_whatsapp_inbound_chat", "platform_id", "wa_id", "batch_id"),
        Index("ix_whatsapp_inbound_created_at", "created_at"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    platform_id = Column(String(36), ForeignKey("external_platforms.id", ondelete="CASCADE"), nullable=False)
    wa_id = Column(String(255), nullable=False)
    message_id = Column(String(255), nullable=False)
    # The webhook payload cut down to this one message.
    payload = Column(JSON, nullable=True)
    batch_id = Column(String(36), nullable=True)
