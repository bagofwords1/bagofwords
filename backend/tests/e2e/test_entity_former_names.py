"""A renamed saved query still answers to its old title and slug.

Code reaches a saved query by name: `load_entity("<title or slug>")`, in
conversations and in the steps a published dashboard copies. Renaming it must
not strand that code, nor hand it another saved query that merely contains
the old name. The saved query keeps its former titles and slugs (as agents
and connections keep their former names), and `load_entity` tries them after
every current name and before any partial match. The identity-taint analysis
resolves refs the same way, so a step reading an identity-scoped saved query
by its old name is still run per viewer.
"""
import asyncio

import pytest

from app.dependencies import async_session_maker
from app.ai.code_execution.loadables import LoadablesResolver
from app.models.entity import Entity
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from tests.e2e.test_loadables import _grid, _load, _seed

pytestmark = pytest.mark.e2e


def _run(coro):
    return asyncio.run(coro)


async def _rename(entity_id, **values):
    async with async_session_maker() as db:
        entity = await db.get(Entity, entity_id)
        for key, value in values.items():
            setattr(entity, key, value)
        await db.commit()
        await db.refresh(entity)
        return entity.previous_names


async def _resolve(ids, ref):
    async with async_session_maker() as db:
        org = await _load(db, Organization, ids["org_id"])
        report = await _load(db, Report, ids["report_id"])
        user = await _load(db, User, ids["user_id"])
        res = await LoadablesResolver(db, org, report, user).resolve([], [ref])
        return res


def test_a_renamed_title_still_answers_to_the_old_one():
    ids = _run(_seed())
    previous = _run(_rename(ids["entity_id"], title="Revenue by Month"))

    assert [e["name"] for e in previous] == ["Monthly Revenue Model"]
    res = _run(_resolve(ids, "Monthly Revenue Model"))
    assert not res["errors"], res["errors"]
    assert list(res["entities"]["Monthly Revenue Model"].columns) == ["customer_id", "revenue"]


def test_a_renamed_slug_still_answers_to_the_old_one():
    ids = _run(_seed())
    old_slug = ids["entity_slug"]
    _run(_rename(ids["entity_id"], slug=old_slug + "-v2"))

    res = _run(_resolve(ids, old_slug))
    assert not res["errors"], res["errors"]
    assert old_slug in res["entities"]


def test_renamed_back_is_not_a_former_name():
    ids = _run(_seed())
    _run(_rename(ids["entity_id"], title="Revenue by Month"))
    previous = _run(_rename(ids["entity_id"], title="Monthly Revenue Model"))

    assert [e["name"] for e in previous or []] == ["Revenue by Month"]


def test_a_former_name_beats_a_partial_match_on_another_saved_query():
    """`%Monthly Revenue%` would match the new saved query; the one that used
    to be called "Monthly Revenue Model" is the one the code meant."""
    ids = _run(_seed())
    _run(_rename(ids["entity_id"], title="Revenue by Month"))

    async def other():
        async with async_session_maker() as db:
            db.add(Entity(organization_id=ids["org_id"], owner_id=ids["user_id"], type="model",
                          title="Monthly Revenue Model (EU)", slug="monthly-revenue-eu-" + ids["entity_id"][:8],
                          code="SELECT 2", status="published",
                          data=_grid([{"x": 1}], ["x"])))
            await db.commit()

    _run(other())
    res = _run(_resolve(ids, "Monthly Revenue Model"))
    assert list(res["entities"]["Monthly Revenue Model"].columns) == ["customer_id", "revenue"]


def test_a_current_name_beats_a_former_one():
    """Another saved query that is called that name now wins over the one
    that used to be."""
    ids = _run(_seed())
    _run(_rename(ids["entity_id"], title="Revenue by Month"))

    async def taker():
        async with async_session_maker() as db:
            db.add(Entity(organization_id=ids["org_id"], owner_id=ids["user_id"], type="model",
                          title="Monthly Revenue Model", slug="taker-" + ids["entity_id"][:8],
                          code="SELECT 3", status="published", data=_grid([{"y": 1}], ["y"])))
            await db.commit()

    _run(taker())
    res = _run(_resolve(ids, "Monthly Revenue Model"))
    assert list(res["entities"]["Monthly Revenue Model"].columns) == ["y"]


def test_a_draft_saved_query_is_not_found_by_its_former_name():
    ids = _run(_seed())
    _run(_rename(ids["entity_id"], title="Revenue by Month", status="draft"))

    res = _run(_resolve(ids, "Monthly Revenue Model"))
    assert res["entities"] == {} and res["errors"]


def test_identity_taint_follows_a_former_name():
    """A step that reads a saved query with an identity parameter must run
    per viewer, also when it names the saved query by an old title."""
    from app.services.identity_taint import analyze_code_taint

    ids = _run(_seed())

    async def go():
        async with async_session_maker() as db:
            entity = await db.get(Entity, ids["entity_id"])
            entity.parameters = [{"name": "me", "source": "identity", "type": "string"}]
            entity.title = "Revenue by Month"
            await db.commit()
            return await analyze_code_taint(
                db, 'def generate_df(ds_clients, excel_files):\n    return load_entity("Monthly Revenue Model")\n',
                organization_id=ids["org_id"], report_id=None)

    assert _run(go()).identity is True
