"""search_saved_queries: what the agent can find among saved queries.

Contract:
- A term finds a saved query by title, description or former name, as plain
  text, glob or regex, in any script; any term is enough, best match first.
- "*" or no query lists everything, in pages that together are the catalog.
- Only the run's agents are searched, and nothing describe_entity would refuse
  is named. No code or rows are returned.

Run:
    cd backend && uv run pytest tests/e2e/test_search_saved_queries_tool.py -v --db=sqlite
"""
import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest

from tests.e2e.test_entity_context_discovery import _entity, _hdr, _member, world  # noqa: F401


def _search(world, tool_input=None, *, user_id=None, agents=None):
    """The tool's (output, text the model reads) for a run on ``agents``."""
    from app.ai.tools.implementations.search_saved_queries import SearchSavedQueriesTool
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User

    async def go():
        async with async_session_maker() as db:
            ctx = {
                "db": db,
                "user": await db.get(User, user_id or world["admin"]["user_id"]),
                "organization": await db.get(Organization, world["org_id"]),
                "report": SimpleNamespace(data_sources=[
                    SimpleNamespace(id=i) for i in (agents if agents is not None else [world["music"]["id"]])]),
            }
            events = [e async for e in SearchSavedQueriesTool().run_stream(tool_input or {}, ctx)]
        assert events[-1].type == "tool.end", events[-1]
        return events[-1].payload["output"], events[-1].payload["observation"]["summary"]

    return asyncio.run(go())


def _titles(out):
    return [q["title"] for q in out["saved_queries"]]


@pytest.fixture
def catalog(test_client, world):  # noqa: F811
    token, org_id, music = world["admin"]["token"], world["org_id"], [world["music"]["id"]]
    for title, description in (
        ("Monthly churn", "Customers lost per month"),
        ("Retention", "The inverse of churn, by cohort"),
        ("Revenue by month", "Booked revenue"),
        ("Übersicht Umsatz", ""),
        ("העברות בינלאומיות", ""),
    ):
        _entity(test_client, token, org_id, title, music, description=description)
    return world


@pytest.mark.e2e
@pytest.mark.parametrize("query,expected", [
    (["churn"], ["Monthly churn", "Retention"]),              # title before description
    (["rev*month"], ["Revenue by month"]),                    # glob
    ([r"^(revenue|retention)\b"], ["Retention", "Revenue by month"]),  # regex
    (["genres"], ["Albums by Genre"]),                        # plural
    (["übersicht"], ["Übersicht Umsatz"]),
    (["העברות"], ["העברות בינלאומיות"]),
    ("booked", ["Revenue by month"]),                         # a bare string
    (["nothing-like-it", "umsatz"], ["Übersicht Umsatz"]),    # any term is enough
    (["payroll"], []),                                        # another agent's
])
def test_terms_find_saved_queries(catalog, query, expected):
    out, text = _search(catalog, {"query": query})
    assert sorted(_titles(out)) == sorted(expected)
    if query == ["churn"]:
        assert _titles(out) == expected
    assert out["total"] == len(expected) and out["catalog_total"] == 6
    assert all(t in text for t in expected)


@pytest.mark.e2e
def test_more_terms_than_needed_still_search(catalog):
    """Seen live: 13 terms over three languages failed validation."""
    out, _ = _search(catalog, {"query": ["Umsatz", "umsatz", *(f"filler{i}" for i in range(40))]})
    assert _titles(out) == ["Übersicht Umsatz"]


@pytest.mark.e2e
@pytest.mark.parametrize("query", [None, [], ["*"], "*", [".*"]])
def test_star_or_no_query_lists_everything(catalog, query):
    out, _ = _search(catalog, {"query": query} if query is not None else {})
    assert len(_titles(out)) == out["total"] == 6


@pytest.mark.e2e
def test_pages_cover_the_catalog_once_and_say_how_to_go_on(catalog):
    seen, offset = [], 0
    while True:
        out, text = _search(catalog, {"query": ["*"], "limit": 4, "offset": offset})
        seen += [q["id"] for q in out["saved_queries"]]
        offset += 4
        if offset >= out["total"]:
            assert "offset=" not in text
            break
        assert f"offset={offset}" in text
    assert len(seen) == len(set(seen)) == 6


@pytest.mark.e2e
def test_a_renamed_query_is_found_by_its_old_title(test_client, world):  # noqa: F811
    token, org_id = world["admin"]["token"], world["org_id"]
    ent = _entity(test_client, token, org_id, "Attrition", [world["music"]["id"]])
    renamed = test_client.put(f"/api/entities/{ent['id']}", json={"title": "Customer losses"}, headers=_hdr(token, org_id))
    assert renamed.status_code == 200, renamed.text
    out, _ = _search(world, {"query": ["attrition"]})
    assert _titles(out) == ["Customer losses"]


@pytest.mark.e2e
def test_the_agents_of_the_run_bound_the_search(world):  # noqa: F811
    music, other = world["music"]["id"], world["other"]["id"]
    assert _titles(_search(world, agents=[music, other])[0]) == ["Albums by Genre", "Payroll by Department"]
    assert _titles(_search(world, {"data_source_ids": [other]}, agents=[music, other])[0]) == ["Payroll by Department"]
    assert _titles(_search(world, agents=[])[0]) == []
    # Naming an agent does not bring it into the conversation.
    out, text = _search(world, {"data_source_ids": [other]}, agents=[music])
    assert out["success"] is False and "Payroll" not in text


@pytest.mark.e2e
def test_a_query_on_an_agent_the_user_cannot_reach_is_not_named(
    test_client, world, create_user, whoami, login_user,  # noqa: F811
):
    _entity(test_client, world["admin"]["token"], world["org_id"], "Payroll against royalties",
            [world["music"]["id"], world["other"]["id"]])
    member = _member(test_client, world, create_user, whoami, login_user)
    out, text = _search(world, user_id=member)
    assert _titles(out) == ["Albums by Genre"] and "royalties" not in text
    assert out["catalog_total"] == 1, "nor counted"
    assert "Payroll against royalties" in _titles(_search(world)[0])


@pytest.mark.e2e
def test_a_result_has_what_choosing_needs_and_no_rows_or_code(test_client, world):  # noqa: F811
    marker = f"secret_{uuid.uuid4().hex[:8]}"
    ent = _entity(
        test_client, world["admin"]["token"], world["org_id"], "Payments ledger", [world["music"]["id"]],
        code=f"def generate_df(ds_clients, excel_files):\n    # {marker}\n    return None",
        data={"rows": [{"a": marker}], "columns": [{"field": "a", "headerName": "a"}]},
        parameters=[{"name": "region", "type": "string", "source": "user", "required": False, "default": "EU",
                     "options": ["EU", "US"]}])
    out, text = _search(world, {"query": ["ledger"]})
    assert ent["id"] in text and "region" in text and "US" in text
    assert marker not in text and marker not in str(out)


@pytest.mark.e2e
def test_a_pattern_that_backtracks_does_not_hang(test_client, world):  # noqa: F811
    _entity(test_client, world["admin"]["token"], world["org_id"], "Long", [world["music"]["id"]],
            description="a" * 5000 + "!")
    started = time.monotonic()
    _search(world, {"query": [r"(a+)+$", r"(a|a)*b", "(unclosed"]})
    assert time.monotonic() - started < 10
