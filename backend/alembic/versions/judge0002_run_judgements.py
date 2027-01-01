"""Judge: per-check results, custom questions, and no more made-up scores

New tables: `run_judgements` (one row per judged run), `run_judge_checks` (one
row per question asked about it) and `judge_questions` (an organization's own
questions). `agent_executions` gets the few columns Diagnosis filters on.

It also clears scores on `completions` that no judge ever gave: 4 was the
column default on every new row, and 3 was written when the judge was off.
The diagnosis rollup re-indexes the affected runs on the next start.

Revision ID: judge0002
Revises: stepstmts01
Create Date: 2027-01-01
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "judge0002"
down_revision: str | None = "stepstmts01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN_COLUMNS = (
    sa.Column("judge_status", sa.String(length=16), nullable=True),
    sa.Column("judge_version", sa.Integer(), nullable=True),
    sa.Column("user_reaction", sa.String(length=16), nullable=True),
    sa.Column("harness_id", sa.String(length=36), nullable=True),
)
SCORES = (("response_score", "response"), ("instructions_effectiveness", "instructions"), ("context_effectiveness", "context"))


def _base_columns():
    return [
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
    ]


def _clear_made_up_scores() -> None:
    bind = op.get_bind()
    completions = sa.table(
        "completions",
        sa.column("role", sa.String), sa.column("created_at", sa.DateTime), sa.column("judge_json", sa.JSON),
        *[sa.column(name, sa.Integer) for name, _ in SCORES],
    )
    text = sa.cast(completions.c.judge_json, sa.Text)
    judged = sa.and_(completions.c.judge_json.isnot(None), text != "null")
    # Scores written before the judge stored its reasons cannot be told from
    # the default, so rows older than the first stored reason keep theirs.
    first = bind.execute(sa.select(sa.func.min(completions.c.created_at)).where(judged)).scalar()
    unjudged = sa.or_(completions.c.judge_json.is_(None), text == "null")
    never_scored = completions.c.role != "user"
    if first is not None:
        never_scored = sa.or_(never_scored, completions.c.created_at >= first)
    bind.execute(
        completions.update()
        .where(unjudged, never_scored, *[completions.c[name] == 4 for name, _ in SCORES])
        .values({name: None for name, _ in SCORES})
    )
    for name, key in SCORES:
        # Judged on something else (a run that failed before its answer), so
        # this score is still the default; or 3 with no reason: judge was off.
        bind.execute(
            completions.update()
            .where(judged, sa.or_(
                sa.and_(completions.c[name] == 4, text.notlike(f'%"{key}": {{%')),
                sa.and_(completions.c[name] == 3, text.like(f'%"{key}": {{"score": 3, "reasoning": ""}}%')),
            ))
            .values({name: None})
        )


def upgrade() -> None:
    # First: it is the slow part, and nothing below it waits on other tables
    # while agent_executions is locked.
    _clear_made_up_scores()
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("judge_questions"):
        op.create_table(
            "judge_questions",
            *_base_columns(),
            sa.Column("harness_id", sa.String(length=36), nullable=True),
            sa.Column("question", sa.String(length=300), nullable=False),
            sa.Column("yes_when", sa.Text(), nullable=True),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_judge_questions_organization"),
            sa.ForeignKeyConstraint(["harness_id"], ["harnesses.id"], name="fk_judge_questions_harness"),
        )
        op.create_index("ix_judge_questions_id", "judge_questions", ["id"], unique=True)
        op.create_index("ix_judge_questions_organization_id", "judge_questions", ["organization_id"])
        op.create_index("ix_judge_questions_harness_id", "judge_questions", ["harness_id"])
    if not inspector.has_table("run_judgements"):
        op.create_table(
            "run_judgements",
            *_base_columns(),
            sa.Column("agent_execution_id", sa.String(length=36), nullable=False),
            sa.Column("report_id", sa.String(length=36), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("reason", sa.String(length=24), nullable=True),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("first_model", sa.String(length=255), nullable=True),
            sa.Column("first_model_kind", sa.String(length=16), nullable=True),
            sa.Column("second_model", sa.String(length=255), nullable=True),
            sa.Column("agent_model", sa.String(length=255), nullable=True),
            sa.Column("harness_id", sa.String(length=36), nullable=True),
            sa.Column("instruction_versions", sa.JSON(), nullable=True),
            sa.Column("answered", sa.String(length=16), nullable=True),
            sa.Column("quality", sa.Integer(), nullable=True),
            sa.Column("reaction", sa.String(length=16), nullable=True),
            sa.Column("signals", sa.JSON(), nullable=True),
            sa.Column("sampled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("second_at", sa.DateTime(), nullable=True),
            sa.Column("second_seen", sa.JSON(), nullable=True),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_run_judgements_organization"),
            sa.ForeignKeyConstraint(["agent_execution_id"], ["agent_executions.id"],
                                    name="fk_run_judgements_execution", ondelete="CASCADE"),
            sa.UniqueConstraint("agent_execution_id", name="uq_run_judgements_execution"),
        )
        op.create_index("ix_run_judgements_id", "run_judgements", ["id"], unique=True)
        op.create_index("ix_run_judgements_organization_id", "run_judgements", ["organization_id"])
        op.create_index("ix_run_judgements_report_id", "run_judgements", ["report_id"])
    if not inspector.has_table("run_judge_checks"):
        op.create_table(
            "run_judge_checks",
            *_base_columns(),
            sa.Column("agent_execution_id", sa.String(length=36), nullable=False),
            sa.Column("check_key", sa.String(length=64), nullable=False),
            sa.Column("source", sa.String(length=16), nullable=False, server_default="builtin"),
            sa.Column("question", sa.Text(), nullable=True),
            sa.Column("answer", sa.String(length=24), nullable=True),
            sa.Column("probability", sa.Float(), nullable=True),
            sa.Column("probabilities", sa.JSON(), nullable=True),
            sa.Column("issue", sa.String(length=24), nullable=True),
            sa.Column("found_by", sa.String(length=8), nullable=True),
            sa.Column("verdict", sa.String(length=12), nullable=True),
            sa.Column("quote", sa.Text(), nullable=True),
            sa.Column("why", sa.Text(), nullable=True),
            sa.Column("cause", sa.String(length=24), nullable=True),
            sa.Column("suggested_fix", sa.Text(), nullable=True),
            sa.Column("tool_execution_id", sa.String(length=36), nullable=True),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_run_judge_checks_organization"),
            sa.ForeignKeyConstraint(["agent_execution_id"], ["agent_executions.id"],
                                    name="fk_run_judge_checks_execution", ondelete="CASCADE"),
            sa.UniqueConstraint("agent_execution_id", "check_key", name="uq_run_judge_checks_run_key"),
        )
        op.create_index("ix_run_judge_checks_id", "run_judge_checks", ["id"], unique=True)
        op.create_index("ix_run_judge_checks_agent_execution_id", "run_judge_checks", ["agent_execution_id"])
        op.create_index("ix_run_judge_checks_issue", "run_judge_checks", ["organization_id", "issue", "verdict"])

    present = {c["name"] for c in inspector.get_columns("agent_executions")}
    for column in RUN_COLUMNS:
        if column.name not in present:
            op.add_column("agent_executions", column)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    present = {c["name"] for c in inspector.get_columns("agent_executions")}
    gone = [c.name for c in RUN_COLUMNS if c.name in present]
    if gone:
        with op.batch_alter_table("agent_executions") as batch_op:
            for name in gone:
                batch_op.drop_column(name)
    for table in ("run_judge_checks", "run_judgements", "judge_questions"):
        if inspector.has_table(table):
            op.drop_table(table)
