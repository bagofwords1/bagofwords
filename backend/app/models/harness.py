from sqlalchemy import Boolean, Column, ForeignKey, JSON, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from app.models.base import BaseSchema


# The agents a harness applies to. No rows = a global harness.
harness_data_source_association = Table(
    "harness_data_sources",
    BaseSchema.metadata,
    Column("harness_id", String(36), ForeignKey("harnesses.id"), primary_key=True),
    Column("data_source_id", String(36), ForeignKey("data_sources.id"), primary_key=True),
    UniqueConstraint("harness_id", "data_source_id", name="uq_harness_data_source"),
)


class Harness(BaseSchema):
    """A named set of AI-setting overrides for an agent run (app/ai/harness.py).

    Scope, one of:
      - global: no agents attached. ``is_default`` makes it the harness every
        conversation runs with unless another applies; ``is_public`` lets any
        member pick it in the prompt box.
      - agents: attached to one or more agents (``data_sources``). It applies to
        conversations with those agents, and whoever can use the agent runs
        with it.

    ``config`` holds only the settings this harness changes, ``{key: value}``;
    everything else follows the organization's AI settings.
    """
    __tablename__ = "harnesses"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    owner_user_id = Column(String(36), ForeignKey("users.id"), nullable=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    config = Column(JSON, nullable=False, default=dict)
    is_default = Column(Boolean, nullable=False, default=False)
    is_public = Column(Boolean, nullable=False, default=False)

    data_sources = relationship(
        "DataSource",
        secondary=harness_data_source_association,
        lazy="selectin",
    )
