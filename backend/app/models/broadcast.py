"""Broadcasts: one message definition sent to many people, each optionally
with their own data (docs/design/broadcasts-plan.md).

- ``Broadcast``        the definition: audience or recipients table, shared and
                       detail inputs, message, channels, schedule linkage.
- ``BroadcastRun``     one firing (manual, tool or scheduled task): samples,
                       approval, writing, sending.
- ``BroadcastDelivery`` one row per recipient per run: their facts, draft,
                       final text, checks, channel, status. The audit record
                       and the anchor for replies.
- ``BroadcastShare``   editors / viewers (users or groups).
- ``BroadcastDeliveryReport`` a delivery attached to a recipient's report
                       (in-app follow-up questions and Slack/email replies).
"""
from sqlalchemy import Column, String, ForeignKey, Boolean, JSON, DateTime, Integer, Text, Index, true as sa_true
from sqlalchemy.orm import relationship

from app.models.base import BaseSchema
from app.ee.encryption import EncryptedJSON
from app.ee.encryption.types import EncryptedText


# Broadcast.status
STATUS_DRAFT = "draft"        # created, never approved
STATUS_ACTIVE = "active"      # approved at least once; scheduled runs may fire
STATUS_PAUSED = "paused"      # paused by a person or after repeated expiries

# BroadcastRun.status
RUN_SAMPLED = "sampled"                    # samples written, waiting for the author
RUN_WAITING_APPROVAL = "waiting_approval"  # a scheduled run that needs a person
RUN_APPROVED = "approved"                  # approved for a later send time
RUN_WRITING = "writing"
RUN_SENDING = "sending"
RUN_SENT = "sent"
RUN_PARTIALLY_SENT = "partially_sent"      # some messages sent, some failed
RUN_EXPIRED = "expired"
RUN_FAILED = "failed"
RUN_CANCELLED = "cancelled"
RUN_OPEN_STATUSES = {RUN_SAMPLED, RUN_WAITING_APPROVAL, RUN_APPROVED, RUN_WRITING, RUN_SENDING}

# BroadcastDelivery.status
DELIVERY_PENDING = "pending"          # will be written after approval
DELIVERY_SKIPPED = "skipped"          # send = false in the recipients table
DELIVERY_UNREACHABLE = "unreachable"  # no matching user and no allowed address
DELIVERY_DRAFTED = "drafted"          # text written, checks passed
DELIVERY_SENT = "sent"
DELIVERY_FAILED = "failed"
DELIVERY_LEFT_OUT = "left_out"        # a reviewer took this person out of the send
# Nothing reached the person yet: their WhatsApp copy waits for them to write
# to the bot (the 24-hour window), then falls back to the next channel.
DELIVERY_QUEUED = "queued"
# Rows that are not going out in this run.
DELIVERY_HELD = (DELIVERY_SKIPPED, DELIVERY_UNREACHABLE, DELIVERY_LEFT_OUT)

CHANNEL_IN_APP = "in_app"
CHANNEL_EMAIL = "email"
CHANNEL_SLACK = "slack"
CHANNEL_WHATSAPP = "whatsapp"
CHANNELS = (CHANNEL_IN_APP, CHANNEL_EMAIL, CHANNEL_SLACK, CHANNEL_WHATSAPP)
# External channels reach a person one at a time, in the broadcast's order.
EXTERNAL_CHANNELS = (CHANNEL_EMAIL, CHANNEL_SLACK, CHANNEL_WHATSAPP)


class Broadcast(BaseSchema):
    __tablename__ = "broadcasts"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    report_id = Column(String(36), ForeignKey("reports.id"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id"), nullable=False, index=True)  # owner
    title = Column(String, nullable=False)
    status = Column(String(20), nullable=False, default=STATUS_DRAFT)

    # Audience: either a recipients table (one row per person, key column)
    # or groups/users picked directly (same message for everyone).
    recipients_step_id = Column(String(36), ForeignKey("steps.id"), nullable=True)
    key_column = Column(String, nullable=True)
    match_attribute = Column(String, nullable=True)  # membership.attr key, tried before email
    # Run the bound steps once per recipient, as that person (identity
    # params / row-level security), with the owner's credentials. Detected
    # from identity params when the broadcast is created; editable.
    run_as_recipient = Column(Boolean, nullable=False, default=False)
    audience_group_ids = Column(JSON, nullable=True)
    audience_user_ids = Column(JSON, nullable=True)
    shared_step_ids = Column(JSON, nullable=True)     # [step_id]
    details = Column(JSON, nullable=True)             # [{step_id, key_column, mode: file|inline, limit}]

    # {"subject": str, "template": str, "ai_prompt": str|None}
    message = Column(JSON, nullable=False, default=dict)
    channels = Column(JSON, nullable=False, default=lambda: [CHANNEL_IN_APP])
    llm_model_id = Column(String(36), nullable=True)
    auto_send = Column(Boolean, nullable=False, default=False)
    # Email the approvers (and, on pause, the owner) next to the bell notice.
    email_approvers = Column(Boolean, nullable=False, default=True, server_default=sa_true())

    # Every change to what is sent bumps version and clears approved_version.
    version = Column(Integer, nullable=False, default=1)
    approved_version = Column(Integer, nullable=True)
    consecutive_expired = Column(Integer, nullable=False, default=0)
    unsubscribed_emails = Column(JSON, nullable=True)  # external addresses that opted out

    scheduled_prompt_id = Column(String(36), nullable=True, index=True)

    runs = relationship("BroadcastRun", back_populates="broadcast", lazy="select",
                        order_by="BroadcastRun.created_at.desc()")
    shares = relationship("BroadcastShare", back_populates="broadcast", lazy="selectin")


class BroadcastRun(BaseSchema):
    __tablename__ = "broadcast_runs"

    broadcast_id = Column(String(36), ForeignKey("broadcasts.id"), nullable=False, index=True)
    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)
    trigger = Column(String(20), nullable=False, default="manual")  # manual | tool | scheduled
    triggered_by_user_id = Column(String(36), nullable=True)
    status = Column(String(24), nullable=False, default=RUN_SAMPLED)

    total = Column(Integer, nullable=False, default=0)        # rows / audience size
    to_send = Column(Integer, nullable=False, default=0)      # minus skipped and unreachable
    written = Column(Integer, nullable=False, default=0)
    sent = Column(Integer, nullable=False, default=0)
    failed = Column(Integer, nullable=False, default=0)
    skipped = Column(Integer, nullable=False, default=0)
    unreachable = Column(Integer, nullable=False, default=0)
    queued = Column(Integer, nullable=False, default=0)       # WhatsApp copies waiting for the window
    # Per channel: {channel: {sent, queued, failed, expired, until}}. A person
    # may be reached on several channels, so these count messages, not people.
    channel_counts = Column(JSON, nullable=True)

    approved_by_user_id = Column(String(36), nullable=True)
    approvals = Column(JSON, nullable=True)       # [{user_id, at}] (second approver)
    approved_at = Column(DateTime, nullable=True)
    send_at = Column(DateTime, nullable=True)     # approved for a later time
    expires_at = Column(DateTime, nullable=True)
    data_at = Column(DateTime, nullable=True)     # when the input steps ran
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    columns = Column(JSON, nullable=True)   # recipient data columns, to compare runs
    warnings = Column(JSON, nullable=True)  # [{code, text}]: what looks different from the last send

    broadcast = relationship("Broadcast", back_populates="runs", lazy="selectin")


class BroadcastDelivery(BaseSchema):
    __tablename__ = "broadcast_deliveries"
    __table_args__ = (
        Index("ix_bcast_delivery_run_status", "run_id", "status"),
        Index("ix_bcast_delivery_user", "user_id", "organization_id"),
    )

    run_id = Column(String(36), ForeignKey("broadcast_runs.id"), nullable=False, index=True)
    broadcast_id = Column(String(36), ForeignKey("broadcasts.id"), nullable=False, index=True)
    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False)
    position = Column(Integer, nullable=False, default=0)

    recipient_key = Column(String, nullable=True)
    user_id = Column(String(36), ForeignKey("users.id"), nullable=True)
    email = Column(String, nullable=True)
    display_name = Column(String, nullable=True)
    match_rule = Column(String(20), nullable=True)   # attribute | email | group | user | external
    channel = Column(String(20), nullable=True)

    status = Column(String(20), nullable=False, default=DELIVERY_PENDING)
    skip_reason = Column(Text, nullable=True)
    is_sample = Column(Boolean, nullable=False, default=False)

    # Recipient data and text are encrypted at rest, like Step.data.
    facts = Column(EncryptedJSON(none_as_null=True), nullable=True)        # the recipient row ({} for audience broadcasts)
    detail_rows = Column(EncryptedJSON(none_as_null=True), nullable=True)  # {step_id: [rows]} filtered to this person
    subject = Column(EncryptedText, nullable=True)
    body = Column(EncryptedText, nullable=True)
    short_body = Column(EncryptedText, nullable=True)
    generated_subject = Column(EncryptedText, nullable=True)
    generated_body = Column(EncryptedText, nullable=True)
    edited = Column(Boolean, nullable=False, default=False)
    edited_by_user_id = Column(String(36), nullable=True)
    checks = Column(JSON, nullable=True)     # [{name, ok, detail}]

    attachments = Column(JSON, nullable=True)  # [{file_id?, path, filename, rows}]
    external_message_id = Column(String, nullable=True, index=True)  # email Message-ID
    slack_ts = Column(String, nullable=True, index=True)             # Slack DM message ts
    # WhatsApp: set while the copy waits for the person's 24-hour window (the
    # fallback deadline); cleared once it is sent, replaced or fallen back.
    queued_until = Column(DateTime, nullable=True, index=True)
    whatsapp_sent_at = Column(DateTime, nullable=True)
    channel_results = Column(JSON, nullable=True)  # {channel: {status, error}}
    notification_id = Column(String(36), nullable=True)
    sent_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)


class BroadcastShare(BaseSchema):
    __tablename__ = "broadcast_shares"

    broadcast_id = Column(String(36), ForeignKey("broadcasts.id"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id"), nullable=True, index=True)
    group_id = Column(String(36), ForeignKey("groups.id"), nullable=True, index=True)
    role = Column(String(10), nullable=False, default="edit")  # edit | view

    broadcast = relationship("Broadcast", back_populates="shares")


class BroadcastDeliveryReport(BaseSchema):
    __tablename__ = "broadcast_delivery_reports"

    delivery_id = Column(String(36), ForeignKey("broadcast_deliveries.id"), nullable=False, index=True)
    report_id = Column(String(36), ForeignKey("reports.id"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.id"), nullable=True)
    channel = Column(String(20), nullable=True)  # in_app | slack | email
