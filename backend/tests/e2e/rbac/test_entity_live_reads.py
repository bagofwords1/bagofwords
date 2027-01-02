"""Live saved queries: every read of a live query's rows runs it.

A saved query (entity) with ``auto_refresh_enabled`` is *live*
(app/services/entity_live.py). Whoever reads its rows - the agent's
describe_entity, load_entity in generated code, the agent's per-turn
context, the query's own page - gets rows run now (or within the query's
optional max age), never the stored snapshot. A query that is not live
keeps serving its stored rows, as before.

Each test changes the source table between the run that stored the
snapshot and the read, so a stale read is visible as the old value.

Run:
    cd backend && uv run pytest tests/e2e/rbac/test_entity_live_reads.py -m e2e -v
"""
import asyncio
import os
import random
import sqlite3
import tempfile
import uuid
from datetime import datetime, timedelta

import pytest

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.user import User
from tests.fixtures.http import auth_headers as _hdr

CODE = """
def generate_df(ds_clients, excel_files):
    client = ds_clients[sorted(ds_clients)[0]]
    return client.execute_query("SELECT label, value FROM readings ORDER BY label")
"""


def _set_value(path, value):
    """The source changes: the one reading now has `value`."""
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM readings")
    conn.execute("INSERT INTO readings VALUES ('gauge', ?)", (value,))
    conn.commit()
    conn.close()


def _values(grid):
    return [int(r["value"]) for r in (grid or {}).get("rows") or []]


@pytest.fixture
def world(bootstrap_admin, sqlite_data_source, invite_user_to_org, grant_resource,
          update_tables_status_delta, wait_for_connection_indexing):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE readings (label TEXT, value INTEGER)")
    conn.commit()
    conn.close()
    _set_value(path, 1)
    ds = sqlite_data_source(name=f"meters_{uuid.uuid4().hex[:4]}", user_token=admin["token"],
                            org_id=org_id, database=path)
    wait_for_connection_indexing(connection_id=ds["connections"][0]["id"],
                                 user_token=admin["token"], org_id=org_id)
    update_tables_status_delta(data_source_id=ds["id"], activate=["readings"],
                               user_token=admin["token"], org_id=org_id)
    member = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                   principal_id=member["user_id"], permissions=["access"],
                   user_token=admin["token"], org_id=org_id)
    yield {"admin": admin, "member": member, "org_id": org_id, "ds": ds, "path": path}
    try:
        os.unlink(path)
    except OSError:
        pass


def _entity(test_client, w, **live):
    """A published query on the meters agent, its snapshot stored by a run."""
    resp = test_client.post(
        "/api/entities/global",
        json={"type": "model", "title": f"Meter {uuid.uuid4().hex[:6]}",
              "slug": f"meter-{uuid.uuid4().hex[:8]}", "code": CODE, "data": {},
              "status": "published", "data_source_ids": [w["ds"]["id"]], **live},
        headers=_hdr(w["admin"]["token"], w["org_id"]),
    )
    assert resp.status_code == 200, resp.text
    run = test_client.post(f"/api/entities/{resp.json()['id']}/run", json={},
                           headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert run.status_code == 200, run.text
    return run.json()


def _get(test_client, w, ent, who="admin"):
    resp = test_client.get(f"/api/entities/{ent['id']}", headers=_hdr(w[who]["token"], w["org_id"]))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _new_value(old):
    """A value the source did not hold before (never the snapshot's)."""
    return old + random.randint(2, 900)


def _describe(w, ent, who="admin"):
    from app.ai.tools.implementations.describe_entity import DescribeEntityTool

    async def run():
        async with async_session_maker() as db:
            org = await db.get(Organization, w["org_id"])
            user = await db.get(User, w[who]["user_id"])
            settings = await org.get_settings(db)
            events = [e async for e in DescribeEntityTool().run_stream(
                {"name_or_id": ent["id"], "should_create": True},
                {"db": db, "organization": org, "user": user, "settings": settings},
            )]
            return events[-1].payload

    return asyncio.run(run())


def _load_entity(w, ent, who="admin"):
    from app.ai.code_execution.loadables import LoadablesResolver

    async def run():
        async with async_session_maker() as db:
            org = await db.get(Organization, w["org_id"])
            user = await db.get(User, w[who]["user_id"])
            resolved = await LoadablesResolver(db, org, None, user).resolve([], [ent["id"]])
            assert not resolved["errors"], resolved["errors"]
            return resolved["entities"][ent["id"]]

    return asyncio.run(run())


def _context_item(w, ent, who="admin"):
    from app.ai.context.builders.entity_context_builder import EntityContextBuilder

    async def run():
        async with async_session_maker() as db:
            org = await db.get(Organization, w["org_id"])
            user = await db.get(User, w[who]["user_id"])
            section = await EntityContextBuilder(db, org, None, user=user).build_for_turn(
                top_k=10, require_source_assoc=True, keywords=[ent["title"]],
                data_source_ids=[w["ds"]["id"]],
            )
            return section

    section = asyncio.run(run())
    items = [i for i in section.items if i.id == ent["id"]]
    assert items, "the query is offered to the agent"
    return items[0], section.render()


# ── setting it ───────────────────────────────────────────────────────────


@pytest.mark.e2e
def test_the_live_setting_is_saved_and_changed_like_any_other_field(test_client, world):
    w = world
    h = _hdr(w["admin"]["token"], w["org_id"])
    ent = _entity(test_client, w, auto_refresh_enabled=True,
                  auto_refresh_interval=15, auto_refresh_interval_unit="minutes")
    got = _get(test_client, w, ent)
    assert got["auto_refresh_enabled"] is True
    assert (got["auto_refresh_interval"], got["auto_refresh_interval_unit"]) == (15, "minutes")

    # A save that does not send the setting leaves it as it was.
    assert test_client.put(f"/api/entities/{ent['id']}", json={"title": "Renamed meter"}, headers=h).status_code == 200
    assert _get(test_client, w, ent)["auto_refresh_enabled"] is True

    # Clearing the max age (every read runs), then turning it off.
    resp = test_client.put(f"/api/entities/{ent['id']}", json={
        "auto_refresh_interval": None, "auto_refresh_interval_unit": None}, headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["auto_refresh_interval"] is None
    resp = test_client.put(f"/api/entities/{ent['id']}", json={"auto_refresh_enabled": False}, headers=h)
    assert resp.status_code == 200 and resp.json()["auto_refresh_enabled"] is False

    # The listing carries it too (the queries tree marks live rows).
    listed = test_client.get("/api/entities", headers=h).json()
    assert any(e["id"] == ent["id"] and e["auto_refresh_enabled"] is False for e in listed)


@pytest.mark.e2e
@pytest.mark.parametrize("bad", [
    {"auto_refresh_interval": 5},                                            # no unit
    {"auto_refresh_interval_unit": "hours"},                                 # no interval
    {"auto_refresh_interval": 5, "auto_refresh_interval_unit": "fortnights"},
    {"auto_refresh_interval": 0, "auto_refresh_interval_unit": "minutes"},
])
def test_an_incomplete_or_unknown_max_age_is_refused(test_client, world, bad):
    w = world
    ent = _entity(test_client, w)
    resp = test_client.put(f"/api/entities/{ent['id']}", json={"auto_refresh_enabled": True, **bad},
                           headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert resp.status_code == 422, resp.text
    assert _get(test_client, w, ent)["auto_refresh_enabled"] is False


# ── reading it ───────────────────────────────────────────────────────────


@pytest.mark.e2e
@pytest.mark.parametrize("who", ["admin", "member"])
@pytest.mark.parametrize("live", [True, False])
def test_describe_entity_serves_current_rows_only_for_a_live_query(test_client, world, live, who):
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=live)
    stored = _values(ent["data"])
    new = _new_value(stored[0])
    _set_value(w["path"], new)

    payload = _describe(w, ent, who)
    out = payload["output"]
    assert out["success"], out["errors"]
    if live:
        assert _values(out["data"]) == [new], "a live query is run when the agent loads it"
        assert payload["observation"].get("live") is True
    else:
        assert _values(out["data"]) == stored, "a query that is not live serves its stored rows"
        assert "live" not in payload["observation"]


@pytest.mark.e2e
@pytest.mark.parametrize("who", ["admin", "member"])
@pytest.mark.parametrize("live", [True, False])
def test_load_entity_reads_a_live_upstream_current(test_client, world, live, who):
    """Generated code, dashboards and other queries reach a query through
    load_entity: a live one is run for the reader there too."""
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=live)
    stored = _values(ent["data"])
    new = _new_value(stored[0])
    _set_value(w["path"], new)

    df = _load_entity(w, ent, who)
    got = [int(v) for v in df["value"].tolist()]
    assert got == ([new] if live else stored)


@pytest.mark.e2e
def test_a_live_query_reuses_a_result_within_its_max_age(test_client, world):
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=True,
                  auto_refresh_interval=1, auto_refresh_interval_unit="hours")
    first = _new_value(_values(ent["data"])[0])
    _set_value(w["path"], first)
    # The member's first read runs (they have no result yet)...
    assert [int(v) for v in _load_entity(w, ent, "member")["value"]] == [first]
    # ...and a read within the hour reuses it, even after the source moved.
    _set_value(w["path"], _new_value(first))
    assert [int(v) for v in _load_entity(w, ent, "member")["value"]] == [first]


@pytest.mark.e2e
@pytest.mark.parametrize("live", [True, False])
def test_the_agent_context_shows_stored_rows_only_for_a_query_that_is_not_live(test_client, world, live):
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=live)
    stored = _values(ent["data"])
    item, rendered = _context_item(w, ent)
    assert item.live is live
    entity_xml = rendered[rendered.index(f'id="{ent["id"]}"'):]
    entity_xml = entity_xml[:entity_xml.index("</entity>")]
    if live:
        assert item.data is None and "<sample" not in entity_xml, "no stored rows for a live query"
        assert 'live="true"' in entity_xml
    else:
        assert str(stored[0]) in entity_xml, "the stored sample is shown"
        assert 'refreshed_at="' in entity_xml, "with the time it was produced"


# ── the query's page ─────────────────────────────────────────────────────


@pytest.mark.e2e
def test_opening_a_live_query_runs_it_and_a_query_that_is_not_live_is_left_alone(test_client, world):
    w = world
    h = _hdr(w["admin"]["token"], w["org_id"])
    plain = _entity(test_client, w)
    live = _entity(test_client, w, auto_refresh_enabled=True)
    new = _new_value(max(_values(plain["data"]) + _values(live["data"])))
    _set_value(w["path"], new)

    before = _get(test_client, w, plain)
    opened = test_client.post(f"/api/entities/{plain['id']}/run", json={"auto": True}, headers=h)
    assert opened.status_code == 200, opened.text
    assert _values(opened.json()["data"]) == _values(before["data"]) != [new]
    assert _get(test_client, w, plain)["last_refreshed_at"] == before["last_refreshed_at"]

    opened = test_client.post(f"/api/entities/{live['id']}/run", json={"auto": True}, headers=h)
    assert opened.status_code == 200, opened.text
    assert _values(opened.json()["data"]) == [new]
    # The admin's page-open run refreshes the shared rows for every reader.
    assert _values(_get(test_client, w, live, "member")["data"]) == [new]


@pytest.mark.e2e
def test_opening_a_live_query_within_its_max_age_does_not_run_it(test_client, world):
    w = world
    h = _hdr(w["admin"]["token"], w["org_id"])
    ent = _entity(test_client, w, auto_refresh_enabled=True,
                  auto_refresh_interval=2, auto_refresh_interval_unit="days")
    stored = _values(ent["data"])
    _set_value(w["path"], _new_value(stored[0]))
    opened = test_client.post(f"/api/entities/{ent['id']}/run", json={"auto": True}, headers=h)
    assert opened.status_code == 200, opened.text
    assert _values(opened.json()["data"]) == stored, "rows within the max age are shown as they are"


@pytest.mark.e2e
def test_a_member_opening_a_live_query_gets_current_rows_of_their_own(test_client, world):
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=True)
    stored = _values(ent["data"])
    new = _new_value(stored[0])
    _set_value(w["path"], new)
    shared_before = _get(test_client, w, ent)

    opened = test_client.post(f"/api/entities/{ent['id']}/run", json={"auto": True},
                              headers=_hdr(w["member"]["token"], w["org_id"]))
    assert opened.status_code == 200, opened.text
    assert opened.json()["run_scope"] == "personal"
    assert _values(opened.json()["data"]) == [new]
    shared_after = _get(test_client, w, ent)
    assert (shared_after["last_refreshed_at"], _values(shared_after["data"])) == \
        (shared_before["last_refreshed_at"], stored), "a member's read never rewrites the shared rows"


@pytest.mark.e2e
def test_an_auto_run_carries_no_values_or_edits(test_client, world):
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=True)
    resp = test_client.post(f"/api/entities/{ent['id']}/run", json={"auto": True, "title": "x"},
                            headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert resp.status_code == 400, resp.text


# ── a failed run ─────────────────────────────────────────────────────────


@pytest.mark.e2e
@pytest.mark.parametrize("live", [True, False])
def test_a_failed_run_keeps_the_rows_and_the_time_they_were_produced(test_client, world, live):
    """A failure must not make old rows look freshly refreshed: that fooled
    a live query's max age and expired every reader's cached result."""
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=live)
    before = _get(test_client, w, ent)
    conn = sqlite3.connect(w["path"])
    conn.execute("DROP TABLE readings")
    conn.commit()
    conn.close()

    run = test_client.post(f"/api/entities/{ent['id']}/run", json={},
                           headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert run.status_code >= 400, run.text
    after = _get(test_client, w, ent)
    assert after["last_refreshed_at"] == before["last_refreshed_at"]
    assert _values(after["data"]) == _values(before["data"])


@pytest.mark.e2e
def test_a_live_query_that_fails_is_reported_without_its_old_rows(test_client, world):
    w = world
    ent = _entity(test_client, w, auto_refresh_enabled=True)
    conn = sqlite3.connect(w["path"])
    conn.execute("DROP TABLE readings")
    conn.commit()
    conn.close()
    out = _describe(w, ent)["output"]
    assert out["success"] is False and out["errors"]
    assert not _values(out.get("data")), "old rows are never passed off as current"
    assert out["data_profile"]["row_count"] == 0


@pytest.mark.e2e
@pytest.mark.parametrize("live", [
    {"auto_refresh_enabled": True},
    {"auto_refresh_enabled": True, "auto_refresh_interval": 3, "auto_refresh_interval_unit": "hours"},
    {},
])
def test_save_query_from_a_chat_result_keeps_the_live_setting(test_client, world, live):
    """The report's Save Query dialog (POST /entities/from_step) carries the
    setting like the query editor does; leaving it out saves a normal query."""
    from tests.e2e.rbac.test_rbac_entity_creation import _create_report, _run, _seed_step

    w = world
    report_id = _create_report(test_client, w["admin"]["token"], w["org_id"], [w["ds"]["id"]])
    step_id = _run(_seed_step(report_id))
    resp = test_client.post(f"/api/entities/from_step/{step_id}",
                            json={"title": f"saved {uuid.uuid4().hex[:6]}", "publish": True, **live},
                            headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert resp.status_code == 200, resp.text
    got = _get(test_client, w, resp.json())
    assert got["auto_refresh_enabled"] is bool(live.get("auto_refresh_enabled"))
    assert got["auto_refresh_interval"] == live.get("auto_refresh_interval")
    assert got["auto_refresh_interval_unit"] == live.get("auto_refresh_interval_unit")


# ── results for values a reader chose ────────────────────────────────────

FACTOR = {"name": "factor", "type": "number", "label": "Factor", "default": 1, "required": False, "source": "input"}


def _factor_code(extra=0):
    return f"""
def generate_df(ds_clients, excel_files, params):
    client = ds_clients[sorted(ds_clients)[0]]
    df = client.execute_query("SELECT label, value FROM readings ORDER BY label")
    df["value"] = df["value"] * int(params["factor"]) + {extra}
    return df
"""


def _factor_entity(test_client, w):
    return _entity(test_client, w, code=_factor_code(), parameters=[FACTOR])


def _run(test_client, w, ent, who="member", **body):
    resp = test_client.post(f"/api/entities/{ent['id']}/run", json=body, headers=_hdr(w[who]["token"], w["org_id"]))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _edit(test_client, w, ent, **fields):
    resp = test_client.put(f"/api/entities/{ent['id']}", json=fields, headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _tool(w, ent, who="member", **args):
    from app.ai.tools.implementations.describe_entity import DescribeEntityTool

    async def run():
        async with async_session_maker() as db:
            org = await db.get(Organization, w["org_id"])
            user = await db.get(User, w[who]["user_id"])
            events = [e async for e in DescribeEntityTool().run_stream(
                {"name_or_id": ent["id"], **args},
                {"db": db, "organization": org, "user": user, "settings": await org.get_settings(db)})]
            return events[-1].payload

    return asyncio.run(run())


def _age_results(ent, hours):
    """Time passes: this query's per-reader results are `hours` older."""

    from sqlalchemy import select

    from app.models.entity_user_result import EntityUserResult

    async def run():
        async with async_session_maker() as db:
            rows = (await db.execute(
                select(EntityUserResult).where(EntityUserResult.entity_id == ent["id"]))).scalars().all()
            assert rows
            for row in rows:
                row.last_run_at = row.last_run_at - timedelta(hours=hours)
            await db.commit()

    asyncio.run(run())


@pytest.mark.e2e
@pytest.mark.parametrize("edit", ["code", "parameters"])
def test_an_edited_query_never_answers_from_a_result_of_the_old_one(test_client, world, edit):
    w = world
    ent = _factor_entity(test_client, w)
    assert _values(_run(test_client, w, ent, params={"factor": 3})["data"]) == [3]

    if edit == "code":
        _edit(test_client, w, ent, code=_factor_code(extra=100))
        expected = [103]
    else:
        # Only the declaration changes; the source did too, which shows the run.
        _edit(test_client, w, ent, parameters=[{**FACTOR, "default": 2}])
        _set_value(w["path"], 5)
        expected = [15]
    assert _values(_run(test_client, w, ent, params={"factor": 3})["data"]) == expected
    assert _tool(w, ent, params={"factor": 3})["output"]["data_preview"]["rows"][0]["value"] == expected[0]


@pytest.mark.e2e
def test_an_edit_whose_run_failed_leaves_no_old_rows_to_read(test_client, world):
    """Saved code that no longer runs: the stored rows are another query's."""
    w = world
    ent = _factor_entity(test_client, w)
    _edit(test_client, w, ent, code=_factor_code(extra=100))  # saved, never run
    got = _tool(w, ent)
    assert got["output"]["data_preview"]["rows"][0]["value"] == 101
    assert _load_entity(w, ent, "member")["value"].tolist() == [101]

    _edit(test_client, w, ent, code="def generate_df(ds_clients, excel_files, params):\n    return undefined_name\n")
    got = _tool(w, ent)
    assert got["output"]["success"] is False
    assert not got["output"]["data_preview"].get("rows")
    shown = _get(test_client, w, ent)
    assert not (shown["data"] or {}).get("rows") and shown["last_refreshed_at"] is None


@pytest.mark.e2e
def test_an_edit_shows_no_old_rows_and_opening_the_page_runs_it(test_client, world):
    """Recent rows of the old code are not current rows of the new one."""
    w = world
    _set_value(w["path"], 7)
    ent = _entity(test_client, w, auto_refresh_enabled=True,
                  auto_refresh_interval=2, auto_refresh_interval_unit="days")
    saved = _edit(test_client, w, ent, code=CODE.replace("SELECT label, value", "SELECT label, value + 100 AS value"))
    assert (_values(saved["data"]), saved["last_refreshed_at"]) == ([], None)
    for who in ("admin", "member"):
        assert _values(_run(test_client, w, ent, who, auto=True)["data"]) == [107]
    # Run once: now it is recent.
    _set_value(w["path"], 8)
    assert _values(_run(test_client, w, ent, "admin", auto=True)["data"]) == [107]
    assert _values(_edit(test_client, w, ent, title="Renamed")["data"]) == [107]


@pytest.mark.e2e
def test_a_rename_keeps_the_result(test_client, world):
    w = world
    ent = _factor_entity(test_client, w)
    _run(test_client, w, ent, params={"factor": 3})
    _set_value(w["path"], 7)
    _edit(test_client, w, ent, title="Another name", description="Why it exists")
    assert _values(_run(test_client, w, ent, params={"factor": 3})["data"]) == [3]


@pytest.mark.e2e
def test_saving_the_same_parameters_keeps_the_result(test_client, world):
    """Parameters stored in a shorter form than the editor sends back."""
    w = world
    ent = _factor_entity(test_client, w)
    _store(ent, parameters=[{"name": "factor", "type": "number", "default": 1}])
    _run(test_client, w, ent, "admin")
    assert _values(_edit(test_client, w, ent, parameters=[{**FACTOR, "label": None}])["data"]) == [1]
    assert _values(_edit(test_client, w, ent, parameters=[{**FACTOR, "default": 2}])["data"]) == []


@pytest.mark.e2e
def test_an_editor_running_code_they_have_not_saved_gets_its_rows(test_client, world, invite_user_to_org, grant_resource):
    """Each reader of this query has rows of their own, so the run is not
    stored as the shared result."""
    w = {**world, "editor": invite_user_to_org(org_id=world["org_id"], admin_token=world["admin"]["token"])}
    grant_resource(resource_type="data_source", resource_id=w["ds"]["id"], principal_type="user",
                   principal_id=w["editor"]["user_id"], permissions=["access", "create_entities"],
                   user_token=w["admin"]["token"], org_id=w["org_id"])
    viewer = {"name": "viewer", "type": "string", "source": "identity", "identity_binding": "viewer.email"}
    ent = _entity(test_client, w, code=_factor_code(), parameters=[FACTOR, viewer])
    ran = _run(test_client, w, ent, "editor", code=_factor_code(extra=100))
    assert (_values(ran["data"]), ran["run_scope"]) == ([101], "personal")
    assert ran["last_refreshed_at"]
    assert _values(_get(test_client, w, ent)["data"]) == [1]


@pytest.mark.e2e
def test_a_query_stored_with_an_old_value_can_still_be_edited(test_client, world):
    """The editor sends the whole row back."""
    w = world
    ent = _entity(test_client, w)
    _store(ent, type="table", title="")
    old = {"type": "table", "title": "", "code": ent["code"]}
    assert _edit(test_client, w, ent, **old, description="Now described")["description"] == "Now described"
    for change in ({"type": "chart"}, {"title": " "}, {"code": ""}):
        resp = test_client.put(f"/api/entities/{ent['id']}", json={**old, **change},
                               headers=_hdr(w["admin"]["token"], w["org_id"]))
        assert (resp.status_code, resp.json()["detail"][0]["loc"]) == (422, ["body", *change]), resp.text
    assert _edit(test_client, w, ent, **{**old, "type": "metric", "title": "Named"})["type"] == "metric"


def _store(ent, **values):
    """The row as an earlier release may have stored it."""
    from sqlalchemy import update

    from app.models.entity import Entity

    async def run():
        async with async_session_maker() as db:
            await db.execute(update(Entity).where(Entity.id == ent["id"]).values(**values))
            await db.commit()

    asyncio.run(run())


def _time(body):
    return datetime.fromisoformat(body["last_refreshed_at"][:19])


@pytest.mark.e2e
def test_a_result_for_chosen_values_is_dated_and_grows_old(test_client, world):
    w = world
    ent = _factor_entity(test_client, w)
    first = _run(test_client, w, ent, params={"factor": 3})
    _set_value(w["path"], 7)

    # Reused, and it says so: to the person by its time, to the agent in words.
    again = _run(test_client, w, ent, params={"factor": 3})
    assert _values(again["data"]) == [3]
    assert abs(_time(again) - _time(first)) < timedelta(seconds=5)
    seen = _tool(w, ent, params={"factor": 3})["observation"]
    assert seen["data_as_of"] in seen["summary"] and "should_rerun" in seen["reused_result"]
    # Asking for current data runs it.
    fresh = _tool(w, ent, params={"factor": 3}, should_rerun=True)
    assert fresh["output"]["data_preview"]["rows"][0]["value"] == 21
    assert "reused_result" not in fresh["observation"]

    # A Run click never shows an earlier result.
    _set_value(w["path"], 8)
    assert _values(_run(test_client, w, ent, params={"factor": 3}, force_refresh=True)["data"]) == [24]

    # An old one is not reused.
    _set_value(w["path"], 9)
    _age_results(ent, hours=2)
    assert _values(_run(test_client, w, ent, params={"factor": 3})["data"]) == [27]


@pytest.mark.e2e
def test_a_failed_reuse_is_reported_as_a_failure(test_client, world):
    """The agent asks for a chart of a saved query that does not run: the call
    failed, and nothing says a visualization exists."""
    w = world
    ent = _factor_entity(test_client, w)
    _edit(test_client, w, ent, code="def generate_df(ds_clients, excel_files, params):\n    return undefined_name\n")
    got = _tool(w, ent, should_create=True, params={"factor": 2})
    seen = got["observation"]
    assert got["output"]["success"] is False
    assert seen["success"] is False and seen["error"]["message"]
    assert "created visualization" not in seen["summary"]
    assert "no visualization was created" in seen["summary"]

    from app.ai.agent_v2 import _observation_error_message, _observation_failed
    assert _observation_failed(seen) and _observation_error_message(seen)
