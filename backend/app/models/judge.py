from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint

from app.ee.encryption import EncryptedText
from app.models.base import BaseSchema


class JudgeQuestion(BaseSchema):
    """An organization's own yes/no check on finished answers.

    Asked with the built-in checks (app/ai/agents/judge/checks.py). "Yes" is
    always a problem. ``harness_id`` NULL = asked about every answer; otherwise
    only about answers given with that harness.
    """
    __tablename__ = "judge_questions"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    harness_id = Column(String(36), ForeignKey("harnesses.id"), nullable=True, index=True)
    question = Column(String(300), nullable=False)
    yes_when = Column(Text, nullable=True)
    position = Column(Integer, nullable=False, default=0)


class RunJudgement(BaseSchema):
    """What the judge said about one agent run: one row per run.

    A run with no row was never judged (the judge was off, or the run predates
    it). ``status`` and ``reaction`` are copied to ``agent_executions`` by the
    diagnosis rollup, which is what lists and filters read.
    """
    __tablename__ = "run_judgements"

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False, index=True)
    agent_execution_id = Column(
        String(36), ForeignKey("agent_executions.id", ondelete="CASCADE"), nullable=False, unique=True)
    report_id = Column(String(36), nullable=True, index=True)
    # passed | flagged | confirmed | unconfirmed | not_scored
    status = Column(String(16), nullable=False)
    # Why a run was not scored: run_failed | stopped | no_model | judge_failed | no_answer
    reason = Column(String(24), nullable=True)
    # Version of the built-in questions (checks.JUDGE_VERSION).
    version = Column(Integer, nullable=False)
    first_model = Column(String(255), nullable=True)
    first_model_kind = Column(String(16), nullable=True)   # decision | chat
    second_model = Column(String(255), nullable=True)
    # What was running, so a change in scores can be traced to its cause.
    agent_model = Column(String(255), nullable=True)
    harness_id = Column(String(36), nullable=True)
    instruction_versions = Column(JSON(none_as_null=True), nullable=True)  # [{"id", "version_id"}]
    answered = Column(String(16), nullable=True)   # answered | partial | unanswered
    quality = Column(Integer, nullable=True)       # 1-5, for trends only
    # What the next message said about this answer: corrects | frustrated | satisfied | none
    reaction = Column(String(16), nullable=True)
    # Signs found without a model: many_errors, many_calls, no_rows, thumbs_down, ...
    signals = Column(JSON(none_as_null=True), nullable=True)
    # A passing run picked at random for the second look.
    sampled = Column(Boolean, nullable=False, default=False)
    second_at = Column(DateTime, nullable=True)
    # Problems and signals the second look has already considered, so it runs
    # again only when something new turns up (a correction, a thumbs down).
    second_seen = Column(JSON(none_as_null=True), nullable=True)


class RunJudgeCheck(BaseSchema):
    """One question of a judgement and its answer."""
    __tablename__ = "run_judge_checks"
    __table_args__ = (
        UniqueConstraint("agent_execution_id", "check_key", name="uq_run_judge_checks_run_key"),
        Index("ix_run_judge_checks_issue", "organization_id", "issue", "verdict"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id"), nullable=False)
    agent_execution_id = Column(
        String(36), ForeignKey("agent_executions.id", ondelete="CASCADE"), nullable=False, index=True)
    # A built-in key (checks.CHECKS) or "custom:<judge question id>".
    check_key = Column(String(64), nullable=False)
    source = Column(String(16), nullable=False, default="builtin")   # builtin | organization | harness
    # The question as it read when it was asked (custom questions only).
    question = Column(EncryptedText, nullable=True)
    answer = Column(String(24), nullable=True)
    probability = Column(Float, nullable=True)           # of that answer
    probabilities = Column(JSON(none_as_null=True), nullable=True)   # {value: probability}
    # Set when the answer is a problem (checks.ISSUES); NULL = this check passed.
    issue = Column(String(24), nullable=True)
    found_by = Column(String(8), nullable=True)          # first | second | rule
    # The second look: confirmed | rejected | unsure; NULL = not looked at.
    verdict = Column(String(12), nullable=True)
    quote = Column(EncryptedText, nullable=True)
    why = Column(EncryptedText, nullable=True)
    cause = Column(String(24), nullable=True)
    suggested_fix = Column(EncryptedText, nullable=True)
    tool_execution_id = Column(String(36), nullable=True)
