"""Stop a run started from the query editor or a preview.

Contract (``X-Query-Run-Id`` on the run, ``POST /api/query-runs/{id}/stop``):

  * every editor and preview entry point (table preview, custom table preview,
    query editor preview, query save, viewer re-run) can be stopped by the
    user who started it: the run answers ``409 query.run_stopped``;
  * the statement is cancelled **at the source**, not just abandoned: the
    query's row on the connection's history ends ``cancelled`` with a source
    cancellation outcome, and previews count on that history like any query;
  * a stop received by another worker still reaches the run (the stop is
    written for the owning worker, which polls for it);
  * a stopped save leaves no step behind;
  * only the run's own user can stop it — even an org admin gets
    ``not_running`` for someone else's run, and that run keeps running;
  * an unknown or finished run is ``not_running``; a malformed id is a 400.

The source is a real SQLite file and the slow statement a real recursive CTE:
nothing is stubbed, so a passing test means SQLite really interrupted it.

Run:
    cd backend
    uv run pytest tests/e2e/rbac/test_query_run_stop.py -m e2e -v
"""
import asyncio
import sqlite3
import threading
import time
import uuid

import pytest
from sqlalchemy import func, select

from app.dependencies import async_session_maker
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.widget import Widget
from app.services import query_run_service

pytestmark = [pytest.mark.e2e, pytest.mark.per_request_loop]

# Minutes of work for SQLite: only a Stop ends it within the test's bounds.
SLOW_SQL = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3000000000) "
            "SELECT count(*) AS n FROM c")
WAIT_SECONDS = 30


def _headers(token, org_id, run_id=None):
    h = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    if run_id:
        h["X-Query-Run-Id"] = run_id
    return h


def _code(key: str, sql: str) -> str:
    return (
        "def generate_df(ds_clients, excel_files):\n"
        f"    return ds_clients[{key!r}].execute_query({sql!r})\n"
    )


async def _seed_query(report_id, code):
    """The widget/query/step graph a saved query has. There is no public CRUD
    API for it, so it is written directly (as test_client_key_survives_rename
    does)."""
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        widget = Widget(title=f"W {suffix}", slug=f"w-{suffix}", report_id=report_id)
        db.add(widget)
        await db.flush()
        query = Query(title=f"Q {suffix}", report_id=report_id, widget_id=widget.id,
                      organization_id=report.organization_id, user_id=report.user_id)
        db.add(query)
        await db.flush()
        step = Step(title="Step", slug=f"s-{suffix}", status="success", widget_id=widget.id,
                    query_id=query.id, code=code, data={"rows": [], "columns": []})
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        await db.commit()
        return str(query.id)


async def _step_count(query_id):
    async with async_session_maker() as db:
        return (await db.execute(select(func.count()).select_from(Step).where(Step.query_id == query_id))).scalar()


def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT)")
    con.execute("INSERT INTO customers VALUES (1, 'Ada')")
    con.execute("CREATE TABLE events (n INTEGER)")
    con.execute("INSERT INTO events VALUES (1)")
    con.commit()
    con.close()


def _make_events_slow(path):
    """After indexing, `events` becomes a view that scans billions of rows to
    return none: the preview's own catalog-built query is now the slow one."""
    con = sqlite3.connect(path)
    if con.execute("SELECT type FROM sqlite_master WHERE name = 'events'").fetchone()[0] == "view":
        con.close()
        return
    con.execute("DROP TABLE events")
    con.execute(
        "CREATE VIEW events AS WITH RECURSIVE c(n) AS "
        "(SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 3000000000) SELECT n FROM c WHERE n < 0"
    )
    con.commit()
    con.close()


@pytest.fixture
def world(tmp_path, test_client, create_user, login_user, whoami, create_data_source, create_report,
          wait_for_connection_indexing, get_connection_tables):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    db_path = str(tmp_path / f"stop_{uuid.uuid4().hex[:8]}.sqlite")
    _make_db(db_path)
    name = f"Warehouse {uuid.uuid4().hex[:6]}"
    ds = create_data_source(name=name, type="sqlite", config={"database": db_path},
                            credentials={}, user_token=token, org_id=org_id)
    h = _headers(token, org_id)
    connection_id = test_client.get(f"/api/data_sources/{ds['id']}", headers=h).json()["connections"][0]["id"]
    wait_for_connection_indexing(connection_id=connection_id, user_token=token, org_id=org_id)
    tables = {t["name"]: t for t in get_connection_tables(connection_id=connection_id, user_token=token,
                                                          org_id=org_id)}
    report = create_report(title="Stop", user_token=token, org_id=org_id, data_sources=[ds["id"]])
    on = test_client.put("/api/organization/settings",
                         json={"config": {"enable_custom_queries": {"value": True}}}, headers=h)
    assert on.status_code == 200, on.text

    class World:
        pass

    w = World()
    w.token, w.org_id, w.user_id, w.ds_name = token, org_id, me["id"], name
    w.connection_id, w.tables, w.db_path, w.report_id = connection_id, tables, db_path, report["id"]
    return w


# ── the run in flight ────────────────────────────────────────────────────────


class Flight:
    """One request running on its own thread (the browser's pending fetch)."""

    def __init__(self, send):
        self.response = None
        self.thread = threading.Thread(target=self._go, args=(send,), daemon=True)
        self.thread.start()

    def _go(self, send):
        self.response = send()

    def result(self):
        self.thread.join(WAIT_SECONDS)
        assert not self.thread.is_alive(), "the run did not end after its Stop"
        return self.response


def _running(test_client, w):
    r = test_client.get(f"/api/connections/{w.connection_id}/queries", params={"scope": "running"},
                        headers=_headers(w.token, w.org_id))
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _wait_until_running(test_client, w, flight):
    """Until the slow statement is at the source (a stop before that proves
    nothing about cancelling it there)."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        items = _running(test_client, w)
        if any(i["status"] == "running" for i in items):
            return
        assert flight.thread.is_alive(), f"the run ended before it was stopped: {flight.response.text}"
        time.sleep(0.2)
    raise AssertionError("the query never started running at the source")


def _history_row_after(test_client, w, started_after):
    """The connection's history row of the stopped query, once it is closed."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        r = test_client.get(f"/api/connections/{w.connection_id}/queries", params={"scope": "history"},
                            headers=_headers(w.token, w.org_id))
        assert r.status_code == 200, r.text
        rows = [i for i in r.json()["items"] if i["id"] not in started_after]
        done = [i for i in rows if i["status"] not in ("queued", "running")]
        if rows and len(done) == len(rows):
            return done
        time.sleep(0.2)
    raise AssertionError("the stopped query's history row never closed")


def _history_ids(test_client, w):
    r = test_client.get(f"/api/connections/{w.connection_id}/queries", params={"scope": "history"},
                        headers=_headers(w.token, w.org_id))
    return {i["id"] for i in r.json()["items"]}


def _stop(test_client, w, run_id, token=None):
    return test_client.post(f"/api/query-runs/{run_id}/stop", headers=_headers(token or w.token, w.org_id))


def _entry_points(test_client, w):
    """Each place a user can start a run, as (name, send(run_id))."""
    events_id = w.tables["events"]["id"]

    def table_preview(run_id):
        _make_events_slow(w.db_path)
        return test_client.get(f"/api/connections/{w.connection_id}/tables/{events_id}/preview",
                               headers=_headers(w.token, w.org_id, run_id))

    def custom_query_preview(run_id):
        return test_client.post(f"/api/connections/{w.connection_id}/custom-queries/preview",
                                json={"definition_sql": SLOW_SQL}, headers=_headers(w.token, w.org_id, run_id))

    def editor_preview(run_id):
        qid = asyncio.run(_seed_query(w.report_id, _code(w.ds_name, "SELECT 1 AS n")))
        return test_client.post(f"/api/queries/{qid}/preview", json={"code": _code(w.ds_name, SLOW_SQL)},
                                headers=_headers(w.token, w.org_id, run_id))

    def viewer_rerun(run_id):
        qid = asyncio.run(_seed_query(w.report_id, _code(w.ds_name, SLOW_SQL)))
        return test_client.post(f"/api/queries/{qid}/run",
                                json={"mode": "viewer", "force_refresh": True, "params": {}},
                                headers=_headers(w.token, w.org_id, run_id))

    return {"table_preview": table_preview, "custom_query_preview": custom_query_preview,
            "editor_preview": editor_preview, "viewer_rerun": viewer_rerun}


ENTRY_POINTS = ["table_preview", "custom_query_preview", "editor_preview", "viewer_rerun"]


def _assert_stopped(response):
    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "query.run_stopped", response.text


def _assert_cancelled_at_source(rows):
    assert rows, "the stopped query is not on the connection's history"
    for row in rows:
        assert row["status"] == "cancelled", row
        # SQLite interrupted the statement: the source stopped, not only BOW.
        assert "interrupt" in (row["cancel_outcome"] or ""), row


# ── tests ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_stop_cancels_the_run_at_the_source(test_client, world, entry):
    before = _history_ids(test_client, world)
    run_id = str(uuid.uuid4())
    send = _entry_points(test_client, world)[entry]
    flight = Flight(lambda: send(run_id))
    _wait_until_running(test_client, world, flight)

    stop = _stop(test_client, world, run_id)
    assert stop.status_code == 200, stop.text
    assert stop.json()["status"] == "stopping"

    _assert_stopped(flight.result())
    _assert_cancelled_at_source(_history_row_after(test_client, world, before))
    assert run_id not in query_run_service.live_run_ids()
    # Over: a second stop finds nothing to stop.
    assert _stop(test_client, world, run_id).json()["status"] == "not_running"


@pytest.mark.parametrize("entry", ["custom_query_preview", "editor_preview"])
def test_a_stop_received_by_another_worker_reaches_the_run(test_client, world, entry):
    """Another worker cannot reach this one's task: it writes the stop on the
    run's row (exactly what the stop route does there), and the owning worker
    picks it up."""
    before = _history_ids(test_client, world)
    run_id = str(uuid.uuid4())
    flight = Flight(lambda: _entry_points(test_client, world)[entry](run_id))
    _wait_until_running(test_client, world, flight)

    assert query_run_service.request_stop_in_db(run_id, world.user_id, world.org_id) is True

    _assert_stopped(flight.result())
    _assert_cancelled_at_source(_history_row_after(test_client, world, before))


@pytest.mark.parametrize("entry", ["table_preview", "custom_query_preview"])
def test_a_stopped_run_sent_again_does_not_run_again(test_client, world, entry):
    """A client may re-send the stopped request as it was (ofetch retries a GET
    that answered 409 once by default; the live loop caught exactly that). The
    re-sent request carries the spent run id: it must be refused, not start the
    query again where nobody can stop it."""
    run_id = str(uuid.uuid4())
    send = _entry_points(test_client, world)[entry]
    flight = Flight(lambda: send(run_id))
    _wait_until_running(test_client, world, flight)
    assert _stop(test_client, world, run_id).json()["status"] == "stopping"
    _assert_stopped(flight.result())

    again = Flight(lambda: send(run_id))
    again.thread.join(10)
    if again.thread.is_alive():
        # It is running the query again: end it so the suite can go on.
        _stop(test_client, world, run_id)
        again.thread.join(WAIT_SECONDS)
        pytest.fail("the re-sent run started the query again at the source")

    assert again.response.status_code == 409, again.response.text
    assert again.response.json()["error_code"] == "query.run_invalid_id", again.response.text
    assert not [i for i in _running(test_client, world) if i["status"] == "running"]


def test_a_stopped_save_leaves_no_step(test_client, world):
    qid = asyncio.run(_seed_query(world.report_id, _code(world.ds_name, "SELECT 1 AS n")))
    steps_before = asyncio.run(_step_count(qid))
    run_id = str(uuid.uuid4())
    flight = Flight(lambda: test_client.post(
        f"/api/queries/{qid}/run", json={"mode": "builder", "code": _code(world.ds_name, SLOW_SQL)},
        headers=_headers(world.token, world.org_id, run_id)))
    _wait_until_running(test_client, world, flight)

    assert _stop(test_client, world, run_id).json()["status"] == "stopping"

    _assert_stopped(flight.result())
    assert asyncio.run(_step_count(qid)) == steps_before
    # The query's default step is still the one it had.
    default = test_client.get(f"/api/queries/{qid}/default_step", headers=_headers(world.token, world.org_id))
    assert default.status_code == 200, default.text
    assert default.json()["step"]["status"] == "success"


def test_a_completed_save_still_creates_its_step(test_client, world):
    """The stop wiring must not change a save nobody stopped."""
    qid = asyncio.run(_seed_query(world.report_id, _code(world.ds_name, "SELECT 1 AS n")))
    steps_before = asyncio.run(_step_count(qid))
    r = test_client.post(f"/api/queries/{qid}/run",
                         json={"mode": "builder", "code": _code(world.ds_name, "SELECT 2 AS n")},
                         headers=_headers(world.token, world.org_id, str(uuid.uuid4())))
    assert r.status_code == 200, r.text
    assert r.json()["step"]["status"] == "success"
    assert asyncio.run(_step_count(qid)) == steps_before + 1


def test_only_the_runs_own_user_can_stop_it(test_client, world, invite_user_to_org):
    """Not even an org admin: the run is someone else's, and the answer does
    not say whether it exists."""
    other = invite_user_to_org(org_id=world.org_id, admin_token=world.token, role="admin")
    before = _history_ids(test_client, world)
    run_id = str(uuid.uuid4())
    flight = Flight(lambda: _entry_points(test_client, world)["custom_query_preview"](run_id))
    _wait_until_running(test_client, world, flight)

    denied = _stop(test_client, world, run_id, token=other["token"])
    assert denied.status_code == 200, denied.text
    assert denied.json()["status"] == "not_running"
    time.sleep(2 * query_run_service.POLL_SECONDS)  # the owning worker's poll would have seen a stop
    assert flight.thread.is_alive(), "another user's stop ended the run"

    assert _stop(test_client, world, run_id).json()["status"] == "stopping"
    _assert_stopped(flight.result())
    _assert_cancelled_at_source(_history_row_after(test_client, world, before))


@pytest.mark.parametrize("run_id", [lambda: str(uuid.uuid4()), lambda: str(uuid.uuid4()).upper()])
def test_stopping_an_unknown_run_stops_nothing(test_client, world, run_id):
    r = _stop(test_client, world, run_id())
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "not_running"


@pytest.mark.parametrize("bad", ["not-a-uuid", "1234"])
def test_a_malformed_run_id_is_refused(test_client, world, bad):
    r = _stop(test_client, world, bad)
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "query.run_invalid_id"
    # The same id on a run is refused too, rather than giving a Stop that stops nothing.
    events_id = world.tables["customers"]["id"]
    run = test_client.get(f"/api/connections/{world.connection_id}/tables/{events_id}/preview",
                          headers=_headers(world.token, world.org_id, bad))
    assert run.status_code == 400, run.text
    assert run.json()["error_code"] == "query.run_invalid_id"


def test_a_preview_without_a_run_id_still_runs_and_is_recorded(test_client, world):
    """Older clients send no run id: the preview runs as before, and still
    counts on the connection's history."""
    before = _history_ids(test_client, world)
    r = test_client.get(f"/api/connections/{world.connection_id}/tables/{world.tables['customers']['id']}/preview",
                        headers=_headers(world.token, world.org_id))
    assert r.status_code == 200, r.text
    assert r.json()["rows"]
    rows = _history_row_after(test_client, world, before)
    assert [row["status"] for row in rows] == ["success"]
    assert rows[0]["source"] == "table_preview"
