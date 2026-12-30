"""Secrets: passwords and API keys the agent may use on a person's behalf.

``secrets``      one named value, encrypted at rest. Personal (only its owner
                 uses it) or organization (shared through ``resource_grants``
                 with ``resource_type == "secret"``).
``secret_uses``  one row each time a run used a secret: who, which tool,
                 where. Never the value.

The value is write-only: nothing reads it back out of the API, and the model
only ever sees the name (app/ai/secrets.py swaps the value in at the tool
boundary). Rows are deleted for real, not soft-deleted: a removed secret
leaves no ciphertext behind.
"""
from datetime import datetime
from typing import Optional

from cryptography.fernet import Fernet
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint

from app.models.base import BaseSchema
from app.settings.config import settings

SCOPE_PERSONAL = "personal"
SCOPE_ORG = "org"
SCOPES = (SCOPE_PERSONAL, SCOPE_ORG)

# The version of the key that encrypted a row. Today there is one key
# (``bow_config.encryption_key``); the column lets a later key rotation
# re-encrypt rows one at a time instead of losing them.
CURRENT_KEY_VERSION = 1


def _fernet(key_version: int = CURRENT_KEY_VERSION) -> Fernet:
    if key_version != CURRENT_KEY_VERSION:
        raise ValueError(f"Unknown secret key version {key_version}")
    return Fernet(settings.bow_config.encryption_key)


class Secret(BaseSchema):
    __tablename__ = "secrets"
    __table_args__ = (
        # One name per namespace: the organization's, or one person's own.
        UniqueConstraint("organization_id", "scope_key", "name", name="uq_secret_name"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    # "personal" | "org"
    scope = Column(String(16), nullable=False, default=SCOPE_PERSONAL)
    # The namespace the name is unique in: "org", or the owner's user id for a
    # personal secret.
    scope_key = Column(String(36), nullable=False)
    # Personal: the person it belongs to. Organization: whoever created it
    # (they keep ``manage``).
    owner_user_id = Column(String(36), ForeignKey("users.id"), nullable=True, index=True)
    name = Column(String(64), nullable=False)
    description = Column(Text, nullable=True)
    # Organization secrets only: every member may use it, with no grant.
    is_org_wide = Column(Boolean, nullable=False, default=False)
    encrypted_value = Column(Text, nullable=False)
    key_version = Column(Integer, nullable=False, default=CURRENT_KEY_VERSION)
    value_updated_at = Column(DateTime, nullable=True)
    value_updated_by_user_id = Column(String(36), ForeignKey("users.id"), nullable=True)
    last_used_at = Column(DateTime, nullable=True)

    def set_value(self, value: str, user_id: Optional[str] = None) -> None:
        self.key_version = CURRENT_KEY_VERSION
        self.encrypted_value = _fernet().encrypt(value.encode("utf-8")).decode("ascii")
        self.value_updated_at = datetime.utcnow()
        self.value_updated_by_user_id = user_id

    def reveal(self) -> str:
        """The value. Only the agent runtime calls this (app/ai/secrets.py)."""
        return _fernet(int(self.key_version or CURRENT_KEY_VERSION)).decrypt(
            self.encrypted_value.encode("ascii")).decode("utf-8")


class SecretUse(BaseSchema):
    __tablename__ = "secret_uses"
    __table_args__ = (
        Index("ix_secret_uses_secret_created", "secret_id", "created_at"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    # No foreign key: the log outlives a deleted secret.
    secret_id = Column(String(36), nullable=False)
    secret_name = Column(String(64), nullable=False)
    secret_scope = Column(String(16), nullable=False)
    user_id = Column(String(36), nullable=True, index=True)
    report_id = Column(String(36), nullable=True)
    tool_name = Column(String(120), nullable=True)
    tool_execution_id = Column(String(36), nullable=True)
    # "browser" | "web_request" | "tool" | "code"
    channel = Column(String(24), nullable=False)
    # Where it went, when known: a site's host, a connection's name.
    target = Column(String(255), nullable=True)
