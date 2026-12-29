"""Two agents may each have a saved query with the same title.

`load_entity("Revenue")` then reads the one of the agents the code runs with
(its dashboard's, else its conversation's), never the namesake on another
agent, whatever order the rows are stored in, and also not when theirs is gone:
then it fails. Between several that fit
equally, the oldest: a new saved query never takes over a name existing code
uses. The identity-taint analysis and describe_entity follow the same rule,
and code being written now is asked for an id where the name is not clear.
"""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import insert

from app.ai.code_execution.loadables import LoadablesResolver
from app.dependencies import async_session_maker
from app.models.data_source import DataSource
from app.models.entity import Entity
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.report import Report
from app.models.report_data_source_association import report_data_source_association
from app.models.user import User
from tests.e2e.test_loadables import _grid, _load, _seed
from tests.fixtures.aio import run as _run

pytestmark = pytest.mark.e2e

OLD, NEW = datetime(2026, 1, 1), datetime(2026, 6, 1)


async def _two_agents(copy_first: bool, title="Revenue", private_copy=False):
    """The original on one agent and its younger namesake on another. The
    original's slug is the title in lower case, as a saved query's is."""
    ids = await _seed()
    tag = uuid.uuid4().hex[:6]
    async with async_session_maker() as db:
        sales = DataSource(name=f"Sales {tag}", organization_id=ids["org_id"], is_public=True)
        copy = DataSource(name=f"Sales copy {tag}", organization_id=ids["org_id"], is_public=not private_copy)
        # A member, so the public agents are open to them.
        db.add_all([sales, copy, Membership(user_id=ids["user_id"], organization_id=ids["org_id"], role="member")])
        await db.commit()
        ids["sales"], ids["copy"] = str(sales.id), str(copy.id)

        async def add(key, agent, slug, created):
            row = Entity(organization_id=ids["org_id"], owner_id=ids["user_id"], type="model", title=title,
                         slug=slug, code="SELECT 1", status="published", global_status="approved",
                         created_at=created, data=_grid([{key: 1}], [key]), data_sources=[agent])
            db.add(row)
            await db.commit()
            ids[key] = str(row.id)

        base = title.lower().replace(" ", "-")
        rows = [("original", sales, base, OLD), ("namesake", copy, f"{base}-2", NEW)]
        for row in (reversed(rows) if copy_first else rows):
            await add(*row)
    return ids


async def _load_in(ids, ref, agents=(), run_agents=None):
    """What load_entity(ref) reads in a conversation with these agents."""
    async with async_session_maker() as db:
        if agents:
            await db.execute(insert(report_data_source_association),
                             [{"report_id": ids["report_id"], "data_source_id": ids[a]} for a in agents])
            await db.commit()
        resolver = LoadablesResolver(
            db, await _load(db, Organization, ids["org_id"]), await _load(db, Report, ids["report_id"]),
            await _load(db, User, ids["user_id"]),
            run_agent_ids=None if run_agents is None else {ids[a] for a in run_agents})
        res = await resolver.resolve([], [ref])
    return (list(res["entities"][ref].columns)[0] if ref in res["entities"] else None), res["errors"]


@pytest.mark.parametrize("copy_first", [False, True])
@pytest.mark.parametrize("title", ["Revenue", "Monthly revenue", "הכנסות"])
@pytest.mark.parametrize("agents, expected", [
    (("sales",), "original"),
    (("copy",), "namesake"),
    (("sales", "copy"), "original"),  # both fit: the oldest
    ((), "original"),                 # no agents attached: the oldest
])
def test_saved_code_reads_its_own_agents_query(copy_first, title, agents, expected):
    ids = _run(_two_agents(copy_first, title))
    assert _run(_load_in(ids, title, agents)) == (expected, [])


def test_an_id_always_reads_that_query():
    ids = _run(_two_agents(False))
    assert _run(_load_in(ids, ids["namesake"], ("sales",), ("sales",))) == ("namesake", [])


def test_a_rename_does_not_hand_the_name_to_another_agents_query():
    ids = _run(_two_agents(False))

    async def rename():
        async with async_session_maker() as db:
            row = await db.get(Entity, ids["original"])
            row.title, row.slug = "Income", "income"
            await db.commit()

    _run(rename())
    assert _run(_load_in(ids, "Revenue", ("sales",))) == ("original", [])


def test_a_name_with_like_wildcards_is_only_itself():
    """`_` matches any character in LIKE."""
    ids = _run(_two_agents(False, "q1_sales"))

    async def other():
        async with async_session_maker() as db:
            db.add(Entity(organization_id=ids["org_id"], owner_id=ids["user_id"], type="model", title="q1-sales",
                          slug="q1-sales", code="SELECT 1", status="published", data=_grid([{"other": 1}], ["other"]),
                          created_at=OLD - timedelta(days=1)))
            await db.commit()

    _run(other())
    assert _run(_load_in(ids, "q1_sales")) == ("original", [])


@pytest.mark.parametrize("run_agent, expected", [("sales", "original"), ("copy", "namesake")])
def test_new_code_in_a_one_agent_conversation_uses_the_name(run_agent, expected):
    ids = _run(_two_agents(True))
    assert _run(_load_in(ids, "Revenue", (run_agent,), (run_agent,))) == (expected, [])


def test_new_code_with_both_agents_is_asked_for_an_id():
    ids = _run(_two_agents(False))
    read, (error,) = _run(_load_in(ids, "Revenue", ("sales", "copy"), ("sales", "copy")))
    assert read is None
    assert ids["original"] in error and ids["namesake"] in error


def test_new_code_in_an_auto_conversation_is_asked_for_the_id_a_rerun_would_miss():
    """Nothing is attached to an Auto conversation, so a rerun of the saved
    code would read the oldest: the name is refused, with this run's query."""
    ids = _run(_two_agents(False))
    read, (error,) = _run(_load_in(ids, "Revenue", (), ("copy",)))
    assert read is None
    assert ids["namesake"] in error and ids["original"] not in error
    # The oldest is what a rerun reads anyway: the name is fine.
    assert _run(_load_in(ids, "Revenue", (), ("sales",))) == ("original", [])


@pytest.mark.parametrize("change", [{"deleted_at": NEW}, {"status": "draft"}])
@pytest.mark.parametrize("ref", ["Revenue", "revenue"])
def test_code_does_not_move_to_another_agents_query_when_its_own_is_gone(change, ref):
    """Nor to one that merely contains the name (the seed's "Monthly Revenue
    Model", on no agent)."""
    ids = _run(_two_agents(False))

    async def gone():
        async with async_session_maker() as db:
            row = await db.get(Entity, ids["namesake"])
            row.published_at = OLD
            for key, value in change.items():
                setattr(row, key, value)
            await db.commit()

    _run(gone())
    read, (error,) = _run(_load_in(ids, ref, ("copy",)))
    assert read is None
    assert "no matching published entity" in error and ids["original"] not in error
    # By id it is still read, from any agent.
    assert _run(_load_in(ids, ids["original"], (), ("copy",))) == ("original", [])


def test_a_partial_name_stays_on_the_codes_own_agents():
    ids = _run(_two_agents(False, title="Margin by region"))
    assert _run(_load_in(ids, "Margin", ("copy",))) == ("namesake", [])


def test_new_code_is_told_the_id_of_another_agents_query():
    ids = _run(_two_agents(False, title="Margin"))

    async def only_original():
        async with async_session_maker() as db:
            (await db.get(Entity, ids["namesake"])).deleted_at = NEW
            await db.commit()

    _run(only_original())
    read, (error,) = _run(_load_in(ids, "Margin", ("copy",), ("copy",)))
    assert read is None and ids["original"] in error


def test_a_query_on_no_agent_is_read_by_name_from_any():
    ids = _run(_two_agents(False))

    async def shared():
        async with async_session_maker() as db:
            db.add(Entity(organization_id=ids["org_id"], owner_id=ids["user_id"], type="model", title="Targets",
                          slug="targets", code="SELECT 1", status="published", data=_grid([{"targets": 1}], ["targets"])))
            await db.commit()

    _run(shared())
    assert _run(_load_in(ids, "Targets", ("copy",), ("copy",))) == ("targets", [])


def test_an_agent_the_user_cannot_reach_is_not_named():
    ids = _run(_two_agents(False, private_copy=True))
    assert _run(_load_in(ids, "Revenue", ("sales",), ("sales",))) == ("original", [])
    read, errors = _run(_load_in(ids, "Revenue", ("copy",), ("copy",)))
    assert not any(ids["namesake"] in e for e in errors)


def test_rows_stored_from_another_agents_per_viewer_query_stay_tainted():
    """A step that read one by name, before a name stopped reaching other
    agents, still holds its owner's rows."""
    from app.services.identity_taint import analyze_code_taint

    async def go():
        ids = await _two_agents(False)
        async with async_session_maker() as db:
            (await db.get(Entity, ids["namesake"])).deleted_at = NEW
            (await db.get(Entity, ids["original"])).parameters = [
                {"name": "me", "source": "identity", "type": "string"}]
            await db.execute(insert(report_data_source_association),
                             [{"report_id": ids["report_id"], "data_source_id": ids["copy"]}])
            await db.commit()
            return (await analyze_code_taint(
                db, 'def generate_df(ds_clients, excel_files):\n    return load_entity("Revenue")\n',
                organization_id=ids["org_id"], report_id=ids["report_id"])).identity

    assert _run(go()) is True


def test_identity_taint_follows_the_agents_own_query():
    """Only the namesake is per-viewer: a step on its agent is tainted, a step
    on the original's is not."""
    from app.services.identity_taint import analyze_code_taint

    async def tainted(agent):
        ids = await _two_agents(False)
        async with async_session_maker() as db:
            row = await db.get(Entity, ids["namesake"])
            row.parameters = [{"name": "me", "source": "identity", "type": "string"}]
            await db.execute(insert(report_data_source_association),
                             [{"report_id": ids["report_id"], "data_source_id": ids[agent]}])
            await db.commit()
            return (await analyze_code_taint(
                db, 'def generate_df(ds_clients, excel_files):\n    return load_entity("Revenue")\n',
                organization_id=ids["org_id"], report_id=ids["report_id"])).identity

    assert _run(tainted("copy")) is True
    assert _run(tainted("sales")) is False


@pytest.mark.parametrize("attached, expected", [
    (("copy",), ["namesake"]), (("sales",), ["original"]), (("sales", "copy"), ["namesake", "original"]),
])
def test_describe_entity_finds_the_conversations_own_query(attached, expected):
    from app.ai.tools.implementations.describe_entity import DescribeEntityTool

    ids = _run(_two_agents(False))

    async def go():
        async with async_session_maker() as db:
            rows = await DescribeEntityTool()._find_entities(
                db, ids["org_id"], "Revenue", ids["user_id"], {ids[a] for a in attached})
            return sorted(k for k in ("original", "namesake") if ids[k] in {str(r.id) for r in rows})

    assert _run(go()) == expected


def test_describe_entity_does_not_offer_an_agent_the_user_cannot_reach():
    from app.ai.tools.implementations.describe_entity import DescribeEntityTool

    ids = _run(_two_agents(False, private_copy=True))

    async def go():
        async with async_session_maker() as db:
            return [str(r.id) for r in await DescribeEntityTool()._find_entities(
                db, ids["org_id"], "Revenue", ids["user_id"], ())]

    assert _run(go()) == [ids["original"]]


@pytest.mark.parametrize("copy_first", [False, True])
@pytest.mark.parametrize("ref", ["Revenue", "Reven"])
def test_mcp_describe_reads_the_query_the_caller_may_use(copy_first, ref):
    from app.ai.tools.mcp.entities import DescribeEntityMCPTool

    ids = _run(_two_agents(copy_first, private_copy=True))

    async def go():
        async with async_session_maker() as db:
            out = await DescribeEntityMCPTool().execute(
                {"name_or_id": ref}, db, await _load(db, User, ids["user_id"]),
                await _load(db, Organization, ids["org_id"]))
            return out["entity_id"], out["error_message"]

    assert _run(go()) == (ids["original"], None)


def test_mcp_describe_asks_for_an_id_when_the_caller_may_use_both():
    from app.ai.tools.mcp.entities import DescribeEntityMCPTool

    ids = _run(_two_agents(False))

    async def go():
        async with async_session_maker() as db:
            return await DescribeEntityMCPTool().execute(
                {"name_or_id": "Revenue"}, db, await _load(db, User, ids["user_id"]),
                await _load(db, Organization, ids["org_id"]))

    out = _run(go())
    assert out["success"] is False
    assert ids["original"] in out["error_message"] and ids["namesake"] in out["error_message"]
