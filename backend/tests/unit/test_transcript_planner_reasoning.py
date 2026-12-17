"""The conversation history shows the planner only its own reasoning.

While a tool runs, its own model may reason out loud, and that text is
appended to the calling step's display reasoning (create_data's code
generator streams into the step that called it). It is written for the
tool's own instructions ("output only the generate_df function"). Replayed
to the planner as its own "Thinking:", it made a model that reasons out
loud answer with the tool's code instead of calling the next tool.

Invariant: every rendering of history (``build`` and ``build_context``)
carries each plan decision's reasoning exactly once and none of the text a
tool appended to a step's display reasoning. A step with no saved decision
keeps its own text.

The turn being written is the exception. With the durable transcript its
calls reach the planner natively, in order, and the rendered history drops
them; its reasoning rendered here would arrive after their results, as a
stale plan to make the same call again. So the live turn renders no
reasoning, while every earlier turn keeps it.
"""

# Model imports intentionally follow the Alembic registry bootstrap below.
# ruff: noqa: E402
from __future__ import annotations

import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select

# Completion blocks and plan decisions are internal agent persistence rows
# with no public API to create them, so this test seeds them directly against
# the same model graph Alembic registers.
_env_src = (Path(__file__).resolve().parents[2] / "alembic" / "env.py").read_text()
for _stmt in re.findall(
    r"^from app\.models\S* import \([^)]*\)|^from app\.models[^\n]+",
    _env_src,
    re.M,
):
    exec(_stmt)  # noqa: S102 -- test-only, mirrors alembic/env.py verbatim

from app.ai.context.builders.message_context_builder import MessageContextBuilder
from app.dependencies import async_session_maker
from app.models.agent_execution import AgentExecution
from app.models.completion import Completion
from app.models.completion_block import CompletionBlock
from app.models.organization import Organization
from app.models.plan_decision import PlanDecision
from app.models.report import Report
from app.models.user import User

pytestmark = pytest.mark.db  # opens real sessions — see tests/unit/conftest.py


@pytest_asyncio.fixture
async def db():
    async with async_session_maker() as session:
        yield session
        await session.rollback()


async def _seed(db, *, planner: list[str], tool: list[str], orphan: str):
    """One answered turn: decision i has planner reasoning planner[i]; its
    step's display reasoning has tool[i] appended, and a second tool step of
    the same decision carries tool[i] alone. One step has no saved decision."""
    user = User(name="Analyst", email=f"analyst-{uuid.uuid4()}@example.test", hashed_password="not-used")
    db.add(user)
    await db.flush()
    organization = Organization(name=f"Reasoning org {uuid.uuid4()}")
    db.add(organization)
    await db.flush()
    report = Report(
        title="Checkout",
        slug=f"reasoning-{uuid.uuid4()}",
        user_id=str(user.id),
        organization_id=str(organization.id),
    )
    db.add(report)
    await db.flush()
    db.add(Completion(
        prompt={"content": "Build the on-call checkout tool."}, completion={}, status="success",
        model="test", role="user", message_type="ai_completion",
        report_id=str(report.id), user_id=str(user.id),
    ))
    system = Completion(
        prompt={"content": ""}, completion={"content": "Done."}, status="success",
        model="test", role="system", message_type="ai_completion", report_id=str(report.id),
    )
    db.add(system)
    await db.flush()
    execution = AgentExecution(
        completion_id=str(system.id), organization_id=str(organization.id),
        user_id=str(user.id), report_id=str(report.id), status="success",
    )
    db.add(execution)
    await db.flush()
    index = 0
    for loop, (mine, theirs) in enumerate(zip(planner, tool)):
        decision = PlanDecision(
            agent_execution_id=str(execution.id), seq=loop, loop_index=loop,
            reasoning=mine, action_name="create_data",
        )
        db.add(decision)
        await db.flush()
        for display in (f"{mine}\n\n{theirs}", theirs):
            db.add(CompletionBlock(
                completion_id=str(system.id), agent_execution_id=str(execution.id),
                source_type="decision", plan_decision_id=str(decision.id),
                block_index=index, loop_index=loop, title="Step", status="completed",
                reasoning=display,
            ))
            index += 1
    db.add(CompletionBlock(
        completion_id=str(system.id), agent_execution_id=str(execution.id),
        source_type="decision", block_index=index, loop_index=len(planner),
        title="Step", status="completed", reasoning=orphan,
    ))
    await db.commit()
    return SimpleNamespace(
        organization_id=str(organization.id), report_id=str(report.id), system_id=str(system.id)
    )


async def _histories(db, scenario) -> list[str]:
    db.expunge_all()
    organization = SimpleNamespace(
        id=scenario.organization_id,
        settings=SimpleNamespace(config={"allow_llm_see_data": {"value": True}}),
    )
    report = (await db.execute(select(Report).where(Report.id == scenario.report_id))).scalar_one()
    rendered = (await MessageContextBuilder(db, organization, report).build(max_messages=20)).render()
    db.expunge_all()
    report = (await db.execute(select(Report).where(Report.id == scenario.report_id))).scalar_one()
    context = await MessageContextBuilder(db, organization, report).build_context(max_messages=20)
    return [rendered, context]


@pytest.mark.asyncio
@pytest.mark.parametrize("steps", [1, 3])
async def test_history_carries_planner_reasoning_once_and_no_tool_reasoning(db, steps):
    planner = [f"Planner weighs option {uuid.uuid4().hex[:8]} for step {i}." for i in range(steps)]
    tool = [
        f"We need to output only the Python function code {uuid.uuid4().hex[:8]}, no markdown."
        for _ in range(steps)
    ]
    orphan = f"Streaming thought {uuid.uuid4().hex[:8]} before any decision was saved."
    scenario = await _seed(db, planner=planner, tool=tool, orphan=orphan)

    for history in await _histories(db, scenario):
        for text in planner:
            assert history.count(text) == 1, (text, history)
        for text in tool:
            assert text not in history, history
        assert orphan in history


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [True, False])
async def test_the_turn_being_written_renders_no_reasoning(db, live):
    planner = [f"So let's call create_data {uuid.uuid4().hex[:8]} for step {i}." for i in range(2)]
    tool = [f"Tool text {uuid.uuid4().hex[:8]}." for _ in range(2)]
    orphan = f"Streaming thought {uuid.uuid4().hex[:8]}."
    scenario = await _seed(db, planner=planner, tool=tool, orphan=orphan)

    db.expunge_all()
    organization = SimpleNamespace(
        id=scenario.organization_id,
        settings=SimpleNamespace(config={"allow_llm_see_data": {"value": True}}),
    )
    report = (await db.execute(select(Report).where(Report.id == scenario.report_id))).scalar_one()
    builder = MessageContextBuilder(db, organization, report)
    builder.use_durable_transcript = True
    builder.live_completion_id = scenario.system_id if live else str(uuid.uuid4())
    history = (await builder.build(max_messages=20)).render()

    for text in planner + [orphan]:
        assert history.count(text) == (0 if live else 1), (text, history)
