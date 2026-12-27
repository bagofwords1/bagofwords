"""What a monitoring request costs does not depend on how many folder
conversations the org has ever had.

Every console endpoint first works out which folder conversations the caller
may open, out of the org's whole history. That must take the same number of
queries with one folder conversation as with many, for a full admin and for a
manager of some agents alike, and still give the same answer: the runs the
caller may see are listed, the others are not.
"""
from contextlib import contextmanager
from datetime import datetime

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from tests.e2e.rbac.test_mcp_folder_scope import World
from tests.utils.framing_sites import is_framing_sites_refresh

pytestmark = pytest.mark.e2e

RUNS = "diagnosis/runs?start=2000-01-01T00:00:00Z&end=2100-01-01T00:00:00Z&limit=100"


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key):
    return World(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key)


def _headers(actor, org):
    return {"Authorization": f"Bearer {actor['token']}", "X-Organization-Id": str(org)}


@contextmanager
def counted_sql():
    """The request's own statements only, see is_framing_sites_refresh."""
    statements = []

    def _before(conn, cursor, statement, parameters, context, executemany):
        if not is_framing_sites_refresh():
            statements.append(statement)

    event.listen(Engine, "before_cursor_execute", _before)
    try:
        yield statements
    finally:
        event.remove(Engine, "before_cursor_execute", _before)


def expose(runs):
    """Record which agent each run was given, as a live run does."""
    import asyncio
    from app.dependencies import async_session_maker
    from app.services.folder_monitoring import record_exposed_agents

    async def go():
        async with async_session_maker() as db:
            for run, agent in runs.items():
                await record_exposed_agents(db, run, [agent])

    asyncio.run(go())


@pytest.mark.parametrize("viewer", ["admin", "manager"])
def test_console_cost_is_flat_in_folder_history(world, seed_agent_executions, viewer):
    sales, hr = world.folder("Sales"), world.folder("HR")
    crm, payroll = world.agent("crm", sales), world.agent("payroll", hr)
    member = world.user()
    world.share(sales, member, "Viewer")
    world.share(hr, member, "Viewer")
    if viewer == "admin":
        actor = world.admin
    else:
        # Manages the Sales agent only, and may see the Sales folder.
        actor = world.user()
        world.share(sales, actor, "Viewer")
        world.grant_role(actor, [{"resource_type": "data_source", "resource_id": crm, "permissions": ["manage"]}])

    agent_of = {sales: crm, hr: payroll}

    def folder_conversation(folder, i):
        # Authored by someone else: the viewer's own conversations are always
        # theirs, so only other people's exercise the access check.
        made = world.api(member, "POST", "reports", {"title": f"folder chat {i}", "agent_folder_ids": [folder],
                                                     "data_sources": [agent_of[folder]]})
        return made.json()["id"]

    def request():
        with counted_sql() as statements:
            resp = world.api(actor, "GET", "console/" + RUNS)
        return len(statements), {r["id"] for r in resp.json()["items"]}

    now = datetime.utcnow()
    [in_sales] = seed_agent_executions(world.org, folder_conversation(sales, 0), [
        {"user_id": member["user_id"], "prompt": "a run in a Sales chat", "created_at": now},
    ])
    [in_hr] = seed_agent_executions(world.org, folder_conversation(hr, 0), [
        {"user_id": member["user_id"], "prompt": "a run in an HR chat", "created_at": now},
    ])
    expose({in_sales: crm, in_hr: payroll})
    request()  # warm any one-off lookups (org settings, caches)
    few, visible = request()

    for i in range(1, 9):
        folder_conversation(sales if i % 2 else hr, i)
    many, visible_after = request()

    expected = {str(in_sales), str(in_hr)} if viewer == "admin" else {str(in_sales)}
    assert visible & {str(in_sales), str(in_hr)} == expected
    assert visible_after == visible
    assert many == few, f"{few} queries with 2 folder conversations, {many} with 10"


def record_knowledge(report_id, folder_id, items):
    """What a run records about the folder files and rules it answered with
    (direct writes: only a live agent run produces these rows)."""
    import asyncio
    from sqlalchemy import insert
    from app.dependencies import async_session_maker
    from app.models.report import folder_report_knowledge

    async def go():
        async with async_session_maker() as db:
            await db.execute(insert(folder_report_knowledge).values(
                [dict(report_id=report_id, folder_id=folder_id, kind=k, item_id=i) for k, i in items]))
            await db.commit()

    asyncio.run(go())


def test_recorded_folder_knowledge_still_decides_and_costs_the_same(world, seed_agent_executions):
    """A console admin who is not a full admin: every folder conversation is
    rechecked against the files and rules it was answered with. Those that
    used something the viewer can no longer read are left out, whichever
    conversations were checked before them, and many such conversations cost
    the same queries as a few."""
    import uuid

    sales, hr = world.folder("Sales"), world.folder("HR")
    world.agent("crm", sales)
    world.agent("payroll", hr)
    member, viewer = world.user(), world.user()
    for folder in (sales, hr):
        world.share(folder, member, "Viewer")
        world.share(folder, viewer, "Viewer")
    role = world.api(world.admin, "POST", f"organizations/{world.org}/roles",
                     {"name": f"console {uuid.uuid4().hex[:6]}", "permissions": ["manage_settings"]}).json()["id"]
    world.api(world.admin, "POST", f"organizations/{world.org}/role-assignments",
              {"role_id": role, "principal_type": "user", "principal_id": viewer["user_id"]})
    # A file in the Sales folder that both can read: recorded by a Sales
    # conversation it is fine, recorded as if from HR it is not in that
    # folder's library, so a folder mix-up shows either way.
    glossary = world.http.post(f"/api/folders/{sales}/knowledge/files", headers=_headers(world.admin, world.org),
                               files={"file": ("glossary.txt", b"Paid channel glossary", "text/plain")})
    assert glossary.is_success, glossary.text
    glossary = glossary.json()["id"]

    def gone():
        return str(uuid.uuid4())

    # (folder, what it recorded — fresh ids every time —, may the viewer see it)
    shapes = {
        "folder only": (hr, lambda f: [("folder", f)], True),
        "readable file": (sales, lambda f: [("folder", f), ("files", glossary)], True),
        "file from another folder": (hr, lambda f: [("folder", f), ("files", glossary)], False),
        "unreadable file": (sales, lambda f: [("folder", f), ("files", gone())], False),
        # A rule since removed for everyone is no reason to refuse ...
        "removed rule": (hr, lambda f: [("folder", f), ("instructions", gone())], True),
        # ... but its recorded revision must still exist to show the content.
        "removed rule, lost revision": (
            sales, lambda f: [("folder", f), ("instructions", gone()), ("revision", gone())], False),
    }

    def conversation(shape):
        folder, recorded, _ = shapes[shape]
        rid = world.api(member, "POST", "reports", {"title": shape, "agent_folder_ids": [folder]}).json()["id"]
        record_knowledge(rid, folder, recorded(folder))
        [run] = seed_agent_executions(world.org, rid, [
            {"user_id": member["user_id"], "prompt": shape, "created_at": datetime.utcnow()},
        ])
        return str(run)

    def request():
        with counted_sql() as statements:
            resp = world.api(viewer, "GET", "console/" + RUNS)
        return len(statements), {r["id"] for r in resp.json()["items"]}

    runs = {conversation(shape): shape for shape in shapes}
    request()  # warm any one-off lookups (org settings, caches)
    few, visible = request()
    assert {runs[r] for r in visible} == {s for s, (_, _, ok) in shapes.items() if ok}

    # More of every kind, in the opposite order, so each kind is also checked
    # after the others filled the cache.
    for _ in range(2):
        for shape in reversed(list(shapes)):
            runs[conversation(shape)] = shape
    many, visible = request()
    assert len(runs) == 18
    assert sorted(runs[r] for r in visible) == sorted(s for s in runs.values() if shapes[s][2])
    assert many == few, f"{few} queries with 6 folder conversations, {many} with 18"
