from sqlalchemy import Boolean, Column, ForeignKey, Integer, JSON, String, Table, Text, UniqueConstraint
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
    # What this harness changes on the organization's custom decisions it may
    # change: ``{decision_id: "off" | "tell" | "block" | "record"}``.
    decision_overrides = Column(JSON, nullable=True, default=dict)

    data_sources = relationship(
        "DataSource",
        secondary=harness_data_source_association,
        lazy="selectin",
    )


class HarnessDecision(BaseSchema):
    """A custom decision (app/ai/custom_decisions.py): a yes/no question the
    decision model answers before a turn or a step, and what a yes does.

    ``harness_id`` NULL = the organization's own, asked in every conversation;
    otherwise the decision belongs to that harness. ``is_locked`` (organization
    decisions only) stops any harness from turning it off or changing its
    action.
    """
    __tablename__ = "harness_decisions"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    harness_id = Column(String(36), ForeignKey("harnesses.id"), nullable=True, index=True)
    question = Column(String(300), nullable=False)
    yes_when = Column(Text, nullable=True)
    when = Column(String(8), nullable=False, default="turn")
    sensitivity = Column(String(8), nullable=False, default="medium")
    action = Column(String(16), nullable=False, default="record")
    # use_model: an LLM model id. add_agent: a data source (agent) id.
    action_target_id = Column(String(36), nullable=True)
    # clean_context: the kinds of result it covers; NULL = all of them.
    clean_kinds = Column(JSON(none_as_null=True), nullable=True)
    # The model that answers this decision; NULL = the run's decision model.
    answered_by_model_id = Column(String(36), nullable=True)
    # Whether a yes shows in the conversation; NULL = the action's default.
    show_in_conversation = Column(Boolean, nullable=True)
    note = Column(Text, nullable=True)
    reads_result = Column(Boolean, nullable=False, default=False)
    reads_instructions = Column(Boolean, nullable=False, default=False)
    is_locked = Column(Boolean, nullable=False, default=False)
    position = Column(Integer, nullable=False, default=0)
