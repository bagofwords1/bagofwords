from sqlalchemy import Column, DateTime, Index, String, UniqueConstraint

from app.ee.encryption import EncryptedJSON
from app.models.base import Base


class LLMAnswerCache(Base):
    """One validated answer of `llm.*` in generated code: one value, one
    question, one model (app/ai/code_execution/answer_store.py).

    Persistent so that a run cut off by a timeout, Stop or a restart keeps the
    answers it already paid for (they are saved as they arrive), and so that a
    refresh on any worker, after any deploy, pays only for values it has not
    seen.

    Keyed by hashes only: the value itself is never stored, and ``answer`` is
    encrypted at rest. Rows are scoped to one organization and never read
    across organizations. ``model_fingerprint`` hashes what decides the
    model's behaviour (wire model id, format, path), so a pinned version
    change misses instead of reusing stale answers.

    Deliberately lean (no BaseSchema, no foreign keys, like rate_limit_events):
    written in bulk with ON CONFLICT DO NOTHING, read through the unique index.
    Rows go when they are older than the org's ``sandbox_llm_cache_days`` (and
    its report retention window, when shorter), when their model or
    organization is deleted (the nightly purge, answer_store.purge_expired).
    """
    __tablename__ = "llm_answer_cache"
    __table_args__ = (
        UniqueConstraint("organization_id", "model_record_id", "model_fingerprint", "spec_hash", "value_hash",
                         name="uq_llm_answer_cache_key"),
        Index("ix_llm_answer_cache_org_created", "organization_id", "created_at"),
        Index("ix_llm_answer_cache_model", "model_record_id"),
    )

    id = Column(String(36), primary_key=True)
    organization_id = Column(String(36), nullable=False)
    model_record_id = Column(String(36), nullable=False)
    model_fingerprint = Column(String(64), nullable=False)
    spec_hash = Column(String(64), nullable=False)
    value_hash = Column(String(64), nullable=False)
    answer = Column(EncryptedJSON, nullable=False)
    created_at = Column(DateTime, nullable=False)       # UTC, naive (matches the rest of the schema)
