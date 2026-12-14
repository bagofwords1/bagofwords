from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String

from app.models.base import Base


class RateLimitEvent(Base):
    """One accepted request, counted by the sliding-window rate limits in
    ``app.services.rate_limit_service``.

    Two scopes today:
      * ``prompt``  — a user's prompt (subject = user id), limited per user by
        the organization's ``prompt_rate_limit_per_*`` settings;
      * ``webhook`` — an inbound webhook delivery (subject = organization id),
        limited per organization by ``webhook_rate_limit_per_*``.

    Deliberately lean (no BaseSchema: no uuid, no updated_at/deleted_at, no
    foreign keys): it is written once per accepted request and only ever read
    by the one index below. Rows are written only while a limit is configured,
    and only for accepted requests, so the rows inside any window are bounded
    by that window's limit — the count is a short index range scan whatever
    the size of the table. Rows older than the widest window (one day) are
    useless; the daily maintenance job prunes them.

    Postgres is the only store shared by every worker and replica (there is no
    Redis), hence a table rather than an in-process counter.
    """
    __tablename__ = "rate_limit_events"
    __table_args__ = (
        Index(
            "ix_rate_limit_events_lookup",
            "scope", "organization_id", "subject_id", "occurred_at",
        ),
        Index("ix_rate_limit_events_occurred_at", "occurred_at"),
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    scope = Column(String(16), nullable=False)            # prompt | webhook
    organization_id = Column(String(36), nullable=False)
    subject_id = Column(String(36), nullable=False)       # user id (prompt) / organization id (webhook)
    occurred_at = Column(DateTime, nullable=False)        # UTC, naive (matches the rest of the schema)
