"""Watches: a query checked on a schedule against a rule, as its owner.

The contract under test:
- a check runs the watch's own copy of the query, as its owner, on live data;
- one trip is told once, in the owner's inbox, and starts at most one prompt run;
- a shared watch is each person's own copy; nothing runs a prompt by itself
  for anyone who did not ask for it;
- nobody watches data they cannot reach, and nobody else sees their values.

The query is real (SQLite). Only the agent's own run is stubbed.
"""
import asyncio
import sqlite3
import uuid
from datetime import datetime, timedelta

import pytest

from tests.fixtures.aio import run as _run
from tests.fixtures.http import auth_headers

RULE = {"rows": "any", "match": "all", "conditions": [{"column": "total", "type": "number", "op": "lt", "value": 100}]}


async def _seed_step(report_id, code):
    """A result in a conversation. There is no public API that makes one
    without the agent, so it is written directly."""
    from app.dependencies import async_session_maker
    from app.models.query import Query
    from app.models.report import Report
    from app.models.step import Step
    from app.models.widget import Widget
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        widget = Widget(title=f"W {suffix}", slug=f"w-{suffix}", report_id=report_id)
        db.add(widget)
        await db.flush()
        query = Query(title="Order total", report_id=report_id, widget_id=widget.id,
                      organization_id=report.organization_id, user_id=report.user_id)
        db.add(query)
        await db.flush()
        step = Step(title="Order total", slug=f"s-{suffix}", status="success", widget_id=widget.id,
                    query_id=query.id, code=code, data={"rows": [], "columns": []})
        db.add(step)
        await db.commit()
        return str(step.id)


@pytest.fixture
def world(dynamic_sqlite_db, create_data_source, create_report, create_user, login_user, whoami, test_client,
          refresh_schema, update_tables_status_delta):
    """An admin and two members; one agent only the admin and `member` reach."""
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]

    class World:
        pass

    w = World()
    w.org_id, w.admin, w.admin_id = org_id, auth_headers(token, org_id), me["id"]

    def person():
        email = f"p_{uuid.uuid4().hex[:8]}@test.com"
        test_client.post(f"/api/organizations/{org_id}/members", headers=w.admin,
                         json={"organization_id": org_id, "email": email, "role": "member"})
        create_user(email=email, password="test123")
        t = login_user(email, "test123")
        return auth_headers(t, org_id), whoami(t)["id"]

    w.member, w.member_id = person()
    w.outsider, w.outsider_id = person()
    ds = create_data_source(name=f"Shop {uuid.uuid4().hex[:6]}", type="sqlite", config={"database": dynamic_sqlite_db},
                            credentials={}, user_token=token, org_id=org_id)
    w.ds_id = ds["id"]
    refresh_schema(data_source_id=ds["id"], user_token=token, org_id=org_id)
    update_tables_status_delta(data_source_id=ds["id"], activate=["orders"], user_token=token, org_id=org_id)
    r = test_client.post(f"/api/data_sources/{ds['id']}/members", headers=w.admin,
                         json={"principal_type": "user", "principal_id": w.member_id})
    assert r.status_code == 200, r.json()
    report = create_report(title="Orders", user_token=token, org_id=org_id, data_sources=[ds["id"]])

    def step(sql="SELECT sum(amount) AS total FROM orders", body=None):
        code = body or f"def generate_df(ds_clients, excel_files):\n    return ds_clients[{ds['name']!r}].execute_query({sql!r})\n"
        return _run(_seed_step(report["id"], code))

    def total(value):
        conn = sqlite3.connect(dynamic_sqlite_db)
        conn.execute("DELETE FROM orders")
        if value is not None:
            conn.execute("INSERT INTO orders (user_id, amount) VALUES (1, ?)", (value,))
        conn.commit()
        conn.close()

    def call(method, path, headers=None, **kw):
        return getattr(test_client, method)(f"/api{path}", headers=headers or w.admin, **kw)

    def create(headers=None, **overrides):
        body = {"step_id": w.step_id, "title": "Order total", "rule": RULE, "interval_minutes": 60, **overrides}
        r = call("post", "/watches", headers, json=body)
        assert r.status_code == 200, r.json()
        return r.json()

    def check(watch_id, headers=None):
        r = call("post", f"/watches/{watch_id}/check", headers)
        assert r.status_code == 200, r.json()
        return r.json()

    def inbox(headers=None):
        return [n for n in call("get", "/notifications", headers).json()["items"] if n["source"] == "watch"]

    def share(watch_id, **body):
        r = call("put", f"/watches/{watch_id}/sharing", json={"visibility": "shared", **body})
        assert r.status_code == 200, r.json()
        return r.json()

    w.step, w.total, w.call, w.create, w.check, w.inbox, w.share = step, total, call, create, check, inbox, share
    total(500)
    w.step_id = step()
    return w


@pytest.fixture
def agent_runs(monkeypatch):
    """Every prompt run the agent was asked for."""
    from app.models.completion import Completion
    from app.services.completion_service import CompletionService
    runs = []

    async def fake(self, db, report_id, completion_data, current_user, organization, background=False, **kw):
        runs.append({"report_id": str(report_id), "user_id": str(current_user.id),
                     "content": completion_data.prompt.content})
        db.add(Completion(prompt={"content": completion_data.prompt.content}, completion={"content": "done"}, model="stub",
                          report_id=str(report_id), turn_index=0, role="system", status="success",
                          user_id=str(current_user.id)))
        await db.commit()

    monkeypatch.setattr(CompletionService, "create_completion", fake)
    return runs


def _tick():
    """Run what is due, with everything it starts, to the end."""
    from app.core import fire_and_forget
    from app.services import watch_runner

    async def go():
        await watch_runner.scheduled_watch_tick()
        while mine := [t for t in fire_and_forget._pending_tasks if t.get_loop() is asyncio.get_running_loop()]:
            await asyncio.gather(*mine, return_exceptions=True)
    _run(go())


def _make_due(watch_id, **values):
    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.watch import Watch

    async def go():
        async with async_session_maker() as db:
            await db.execute(update(Watch).where(Watch.id == watch_id).values(
                next_check_at=datetime.utcnow() - timedelta(minutes=1), **values))
            await db.commit()
    _run(go())


def test_trips_once_then_tells_when_back_to_normal(world):
    watch = world.create()
    assert world.check(watch["id"])["status"] == "normal"
    assert world.inbox() == []

    world.total(40)
    tripped = world.check(watch["id"])
    assert tripped["status"] == "tripped"
    assert tripped["last_value"]["items"] == [{"column": "total", "value": 40}]
    world.check(watch["id"])
    assert [n["type"] for n in world.inbox()] == ["watch_tripped"]

    world.total(500)
    assert world.check(watch["id"])["status"] == "normal"
    assert sorted(n["type"] for n in world.inbox()) == ["watch_normal", "watch_tripped"]

    history = world.call("get", f"/watches/{watch['id']}/checks").json()["checks"]
    assert [(c["status"], c["tripped"]) for c in history] == [
        ("normal", False), ("tripped", False), ("tripped", True), ("normal", False)]


def test_preview_types_the_columns_and_answers_the_rule(world):
    r = world.call("post", "/watches/preview", json={"step_id": world.step_id, "rule": RULE}).json()
    assert r["columns"] == [{"name": "total", "type": "number", "empty": False}]
    assert (r["result"]["matched"], r["error"], r["fixed_dates"]) == (False, None, [])


def test_the_watch_keeps_its_own_copy_of_the_query(world):
    from app.dependencies import async_session_maker
    from app.models.step import Step
    watch = world.create()

    async def rewrite():
        async with async_session_maker() as db:
            (await db.get(Step, world.step_id)).code = "def generate_df(ds_clients, excel_files):\n    raise RuntimeError('x')\n"
            await db.commit()
    _run(rewrite())
    assert world.check(watch["id"])["status"] == "normal"


def test_no_data_and_a_failing_query_are_not_back_to_normal(world):
    watch = world.create()
    world.total(40)
    world.check(watch["id"])
    world.total(None)  # the sum of nothing is empty
    for _ in range(3):
        assert world.check(watch["id"])["status"] == "no_data"
    assert sorted(n["type"] for n in world.inbox()) == ["watch_no_data", "watch_tripped"]
    world.total(500)
    assert world.check(watch["id"])["status"] == "normal"
    assert "watch_normal" in [n["type"] for n in world.inbox()]


@pytest.mark.parametrize("code,error", [
    ("def generate_df(ds_clients, excel_files):\n    return excel_files[0]\n", "watch.query_files"),
    ("def generate_df(ds_clients, excel_files):\n    return load_step('a')\n", "watch.query_steps"),
])
def test_a_result_that_cannot_change_by_itself_is_refused(world, code, error):
    r = world.call("post", "/watches", json={
        "step_id": world.step(body=code), "title": "x", "rule": RULE, "interval_minutes": 60})
    assert (r.status_code, r.json()["error_code"]) == (400, error)


@pytest.mark.parametrize("schedule,error", [
    ({}, "watch.schedule_invalid"),
    ({"interval_minutes": 60, "cron_schedule": "0 8 * * *"}, "watch.schedule_invalid"),
    ({"cron_schedule": "* * * * *"}, "watch.schedule_invalid"),
    ({"cron_schedule": "0 8 * * weekdays"}, "watch.schedule_invalid"),
    ({"cron_schedule": "0 8 31 2 *"}, "watch.schedule_invalid"),
])
def test_schedule_limits(world, schedule, error):
    r = world.call("post", "/watches", json={"step_id": world.step_id, "title": "x", "rule": RULE, **schedule})
    assert (r.status_code, r.json()["error_code"]) == (400, error)


def test_a_watch_may_check_every_two_minutes_unless_an_admin_says_otherwise(world):
    assert world.create(interval_minutes=2)["interval_minutes"] == 2
    r = world.call("put", "/organization/settings", json={"config": {"watch_min_interval_minutes": {"value": 5}}})
    assert r.status_code == 200, r.json()
    r = world.call("post", "/watches", json={"step_id": world.step_id, "title": "x", "rule": RULE, "interval_minutes": 2})
    assert (r.status_code, r.json()["error_code"]) == (400, "watch.interval_min")


def test_only_the_owner_reaches_a_watch(world):
    watch = world.create()
    for method, path in (("get", ""), ("get", "/checks"), ("post", "/check"), ("post", "/start"), ("delete", ""),
                         ("post", "/run-prompt")):
        assert world.call(method, f"/watches/{watch['id']}{path}", world.member).status_code == 404, path
    assert world.call("patch", f"/watches/{watch['id']}", world.member, json={"title": "mine"}).status_code == 404
    assert world.call("get", "/watches?everyone=true", world.member).status_code == 403


def test_an_admin_sees_that_a_watch_exists_but_not_its_values(world):
    from app.dependencies import async_session_maker
    from app.models.report import Report
    from app.models.step import Step

    async def give_away():  # the member's own conversation and result
        async with async_session_maker() as db:
            step = await db.get(Step, world.step_id)
            from app.models.query import Query
            report = await db.get(Report, (await db.get(Query, step.query_id)).report_id)
            report.user_id = world.member_id
            await db.commit()
    _run(give_away())
    watch = world.create(world.member)
    world.check(watch["id"], world.member)
    seen = {w["id"]: w for w in world.call("get", "/watches?everyone=true").json()["watches"]}[watch["id"]]
    assert seen["user_id"] == world.member_id
    assert not {"last_value", "prompt", "code", "error_message"} & set(seen)
    assert world.call("post", f"/watches/{watch['id']}/pause").json()["status"] == "paused"


def test_due_watches_are_checked_once_and_missed_ones_run_once(world):
    watch = world.create()
    _make_due(watch["id"])
    _tick()
    _tick()
    checks = world.call("get", f"/watches/{watch['id']}/checks").json()["checks"]
    assert len(checks) == 1
    after = world.call("get", f"/watches/{watch['id']}").json()
    assert datetime.fromisoformat(after["next_check_at"]) > datetime.utcnow()


def test_two_workers_never_check_the_same_watch_twice(world):
    from app.services import watch_runner
    watch = world.create()
    _make_due(watch["id"])

    async def both():
        return await asyncio.gather(*(watch_runner.check_watch(watch["id"]) for _ in range(5)))
    assert sum(_run(both())) == 1


def test_an_edit_during_a_check_wins(world, monkeypatch):
    """The check read the old rule: its answer must not overwrite the new state."""
    from app.services import watch_query, watch_runner
    world.total(40)
    watch = world.create()
    real = watch_query.run_query

    async def edited_meanwhile(db, q, user, org):
        df = await real(db, q, user, org)
        from sqlalchemy import update

        from app.dependencies import async_session_maker
        from app.models.watch import Watch
        async with async_session_maker() as other:
            await other.execute(update(Watch).where(Watch.id == watch["id"]).values(
                revision=Watch.revision + 1, claimed_until=None))
            await other.commit()
        return df

    monkeypatch.setattr(watch_query, "run_query", edited_meanwhile)
    _make_due(watch["id"])
    assert _run(watch_runner.check_watch(watch["id"])) is False
    assert world.call("get", f"/watches/{watch['id']}").json()["status"] == "waiting"
    assert world.inbox() == []


def test_paused_deleted_and_turned_off_watches_do_not_run(world):
    paused, deleted, off = world.create(), world.create(), world.create()
    world.call("patch", f"/watches/{paused['id']}", json={"is_active": False})
    world.call("delete", f"/watches/{deleted['id']}")
    world.call("put", "/organization/settings", json={"config": {"enable_watches": {"value": False}}})
    for w in (paused, deleted, off):
        _make_due(w["id"])
    _tick()
    assert world.call("get", f"/watches/{off['id']}/checks").json()["checks"] == []
    world.call("put", "/organization/settings", json={"config": {"enable_watches": {"value": True}}})
    _tick()
    assert len(world.call("get", f"/watches/{off['id']}/checks").json()["checks"]) == 1
    assert world.call("get", f"/watches/{paused['id']}/checks").json()["checks"] == []


def test_a_prompt_runs_once_per_trip_as_the_owner(world, agent_runs):
    watch = world.create(action="prompt", prompt={"content": "Find out why"}, agent_ids=[world.ds_id])
    world.total(40)
    for _ in range(2):
        _make_due(watch["id"])
        _tick()
    assert [r["user_id"] for r in agent_runs] == [world.admin_id]
    assert "Find out why" in agent_runs[0]["content"] and "40" in agent_runs[0]["content"]
    assert "watch_run_done" in [n["type"] for n in world.inbox()]
    after = world.call("get", f"/watches/{watch['id']}").json()
    assert after["prompt_report_id"] == agent_runs[0]["report_id"]
    # The session says which watch started it; other sessions leave the field out.
    session = world.call("get", f"/reports/{after['prompt_report_id']}").json()
    assert session["watch_id"] == after["id"]
    plain = world.call("post", "/reports", json={"title": "Mine", "data_sources": []}).json()
    assert "watch_id" not in world.call("get", f"/reports/{plain['id']}").json()
    assert world.call("post", f"/watches/{watch['id']}/run-prompt").status_code == 409


def _trip(world, watch_id, total=40):
    """Back to normal, then a new trip."""
    for value in (500, total):
        world.total(value)
        _make_due(watch_id)
        _tick()
    return world.call("get", f"/watches/{watch_id}").json()["trip_check_id"]


def _watch_row(watch_id, **values):
    """The stored watch, after setting `values`."""
    from app.dependencies import async_session_maker
    from app.models.watch import Watch

    async def go():
        async with async_session_maker() as db:
            w = await db.get(Watch, watch_id)
            for k, v in values.items():
                setattr(w, k, v)
            await db.commit()
            await db.refresh(w)
            return w
    return _run(go())


def _home(world):
    """The conversation the watched result is in."""
    return world.call("post", "/watches/preview", json={"step_id": world.step_id}).json()["report"]["id"]


def test_a_prompt_runs_in_its_conversation_each_time_with_the_earlier_checks(world, agent_runs):
    home = _home(world)
    watch = world.create(action="prompt", prompt={"content": "Find out why"}, agent_ids=[world.ds_id], run_report_id=home)
    assert watch["run_report"] == {"id": home, "title": "Orders", "shared": False}
    first, second = _trip(world, watch["id"], 40), _trip(world, watch["id"], 30)
    assert [r["report_id"] for r in agent_runs] == [home, home]
    told = agent_runs[1]["content"]
    assert "Checked 4 times" in told and "tripped 2 times" in told
    assert "total, latest checks, oldest first: 500, 40, 500, 30" in told
    checks = world.call("get", f"/watches/{watch['id']}/checks").json()["checks"]
    assert {c["id"]: c["report_id"] for c in checks if c["tripped"]} == {first: home, second: home}
    assert "watch_id" not in world.call("get", f"/reports/{home}").json()  # still an ordinary conversation


def test_what_the_prompt_is_told_does_not_grow_with_the_checks(world, agent_runs):
    from app.dependencies import async_session_maker
    from app.models.watch import WatchCheck
    watch = world.create(action="prompt", prompt={"content": "Find out why"})

    async def many():
        async with async_session_maker() as db:
            db.add_all([WatchCheck(watch_id=watch["id"], status="normal", matched=False, tripped=False,
                                   checked_at=datetime.utcnow() - timedelta(minutes=i + 1),
                                   value={"items": [{"column": "total", "value": 500 + i % 7}], "matched_rows": 0})
                        for i in range(1000)])
            await db.commit()
    _run(many())
    world.total(40)
    _make_due(watch["id"])
    _tick()
    told = agent_runs[0]["content"]
    assert "Checked 1001 times" in told and "tripped 1 times" in told and "500 to 506" in told
    assert len(told) < 1000


def test_the_earlier_values_stay_hidden_when_the_model_may_not_see_data(world, agent_runs):
    r = world.call("put", "/organization/settings", json={"config": {"allow_llm_see_data": {"value": False}}})
    assert r.status_code == 200, r.json()
    watch = world.create(action="prompt", prompt={"content": "Find out why"})
    _trip(world, watch["id"], 40)
    assert "Checked 2 times" in agent_runs[0]["content"]
    assert "500" not in agent_runs[0]["content"] and "40" not in agent_runs[0]["content"].split("Checked")[0]


def test_a_prompt_waits_while_its_conversation_is_answering(world, agent_runs, monkeypatch):
    from app.dependencies import async_session_maker
    from app.models.completion import Completion
    from app.services import watch_runner
    home = _home(world)
    watch = world.create(action="prompt", prompt={"content": "Find out why"}, run_report_id=home)
    seen = []

    async def answer(status):
        async with async_session_maker() as db:
            c = await db.get(Completion, seen[0]) if seen else None
            if c is None:
                c = Completion(prompt={}, completion={}, model="stub", report_id=home, turn_index=0, role="system",
                               status=status, user_id=world.admin_id)
                db.add(c)
            c.status = status
            await db.commit()
            seen.append(str(c.id))
    _run(answer("in_progress"))

    async def pause(_):
        assert agent_runs == []
        await answer("success")
    monkeypatch.setattr(watch_runner.asyncio, "sleep", pause)
    monkeypatch.setattr(watch_runner, "_beat", lambda *a: _nothing())
    _run(_prompt_of_a_trip(world, watch["id"]))
    assert [r["report_id"] for r in agent_runs] == [home]


async def _nothing():
    pass


async def _prompt_of_a_trip(world, watch_id):
    from app.dependencies import async_session_maker
    from app.models.watch import Watch, WatchCheck
    from app.services import watch_runner
    async with async_session_maker() as db:
        check = WatchCheck(watch_id=watch_id, checked_at=datetime.utcnow(), status="tripped", matched=True, tripped=True)
        db.add(check)
        await db.flush()
        (await db.get(Watch, watch_id)).trip_check_id = trip = str(check.id)
        await db.commit()
    assert await watch_runner.claim_prompt(watch_id, trip)
    await watch_runner.run_prompt(watch_id, trip)


def test_a_conversation_that_is_gone_or_not_theirs_is_not_used(world, agent_runs):
    home = _home(world)
    body = {"entity_id": None, "title": "x", "rule": RULE, "interval_minutes": 60, "action": "prompt",
            "prompt": {"content": "Find out why"}, "run_report_id": home, "step_id": world.step_id}
    watch = world.call("post", "/watches", json=body).json()
    theirs = world.call("post", "/reports", world.member, json={"title": "Theirs", "data_sources": []}).json()["id"]
    r = world.call("patch", f"/watches/{watch['id']}", json={"run_report_id": theirs})
    assert (r.status_code, r.json()["error_code"]) == (400, "watch.report_invalid")
    assert world.call("delete", f"/reports/{home}").status_code == 200
    assert world.call("get", f"/watches/{watch['id']}").json()["run_report"] is None
    _trip(world, watch["id"])
    assert len(agent_runs) == 1 and agent_runs[0]["report_id"] != home


def test_a_shared_watch_opens_a_session_of_their_own_for_each_person(world, agent_runs):
    home = _home(world)
    watch = world.create(action="prompt", prompt={"content": "Find out why"}, run_report_id=home)
    shared = world.share(watch["id"], user_ids=[world.member_id])["shared"]["id"]
    copy = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={"auto_run": True}).json()
    assert copy["run_report"] is None
    r = world.call("patch", f"/watches/{copy['id']}", world.member, json={"run_report_id": home})
    assert r.json()["error_code"] == "watch.shared_edit"
    world.total(40)
    _make_due(copy["id"])
    _tick()
    assert [r["user_id"] for r in agent_runs if r["report_id"] != home] == [world.member_id]


def test_a_prompt_runs_by_itself_only_so_often_a_day(world, agent_runs):
    r = world.call("put", "/organization/settings", json={"config": {"watch_max_runs_per_day": {"value": 2}}})
    assert r.status_code == 200, r.json()
    home = _home(world)
    a, b = (world.create(title=t, action="prompt", prompt={"content": t}, run_report_id=home) for t in ("A", "B"))
    world.call("patch", f"/watches/{b['id']}", json={"is_active": False})
    _trip(world, a["id"])
    world.call("patch", f"/watches/{a['id']}", json={"is_active": False})
    world.call("patch", f"/watches/{b['id']}", json={"is_active": True})
    _trip(world, b["id"], 40)
    trip = _trip(world, b["id"], 30)
    assert len(agent_runs) == 2
    row = next(n for n in world.inbox() if n["subject"].get("trip_check_id") == trip)
    assert (row["subject"]["run"], row["subject"]["run_limit"]) == ("offer", 2)
    assert world.call("post", f"/watches/{b['id']}/run-prompt", json={"trip_check_id": trip}).json()["report_id"] == home


def test_a_prompt_offered_for_an_earlier_trip_does_not_run_the_latest(world, agent_runs):
    watch = world.create(action="prompt", prompt={"content": "Find out why"}, auto_run=False)
    first, second = _trip(world, watch["id"], 40), _trip(world, watch["id"], 30)
    offers = {n["subject"]["trip_check_id"]: n["subject"]["run"] for n in world.inbox() if n["type"] == "watch_tripped"}
    assert offers == {first: None, second: "offer"}
    r = world.call("post", f"/watches/{watch['id']}/run-prompt", json={"trip_check_id": first})
    assert (r.status_code, r.json()["error_code"]) == (409, "watch.trip_over")
    assert agent_runs == []
    assert world.call("post", f"/watches/{watch['id']}/run-prompt", json={"trip_check_id": second}).status_code == 200


def test_a_watch_cannot_start_training_its_owner_may_not(world, agent_runs):
    shared = world.share(world.create()["id"], user_ids=[world.member_id])["shared"]["id"]
    copy = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={}).json()
    watch = world.call("post", f"/watches/{copy['id']}/duplicate", world.member, json={}).json()
    r = world.call("patch", f"/watches/{watch['id']}", world.member, json={
        "is_active": True, "auto_run": True, "action": "prompt", "agent_ids": [world.ds_id],
        "prompt": {"content": "Find out why", "mode": "training"}})
    assert r.status_code == 200, r.json()
    world.total(40)
    _make_due(watch["id"])
    _tick()
    assert agent_runs == []
    assert "automation_failed" in [n["type"] for n in world.inbox(world.member)]
    # Nothing ran, so it may be tried again.
    after = world.call("get", f"/watches/{watch['id']}", world.member).json()
    assert (after["prompt_report_id"], after["can_run_prompt"]) == (None, True)


def test_a_prompt_lost_in_a_restart_runs_again(world, agent_runs, monkeypatch):
    from app.services import watch_runner

    async def dies(*a, **kw):
        pass
    watch = world.create(action="prompt", prompt={"content": "Find out why"})
    with monkeypatch.context() as m:
        m.setattr(watch_runner, "run_prompt", dies)
        _trip(world, watch["id"])
    _tick()
    assert agent_runs == []  # it may still be waiting its turn elsewhere
    _watch_row(watch["id"], prompt_started_at=datetime.utcnow() - timedelta(hours=1))
    for _ in range(2):
        _tick()
    assert len(agent_runs) == 1
    assert "watch_run_done" in [n["type"] for n in world.inbox()]


@pytest.mark.parametrize("lost,action", [("_act", "notify"), ("_act", "prompt"), ("claim_prompt", "prompt")])
def test_a_trip_is_told_when_its_worker_died_before_telling(world, agent_runs, monkeypatch, lost, action):
    """The check is saved, then the worker dies: the owner still hears about
    that trip once, and its prompt runs once."""
    from app.services import watch_runner

    async def dies(*a, **kw):
        raise RuntimeError("the worker died")
    watch = world.create(**({"action": "prompt", "prompt": {"content": "Find out why"}} if action == "prompt" else {}))
    world.total(40)
    with monkeypatch.context() as m:
        m.setattr(watch_runner, lost, dies)
        _make_due(watch["id"])
        _tick()
    trip = world.call("get", f"/watches/{watch['id']}").json()["trip_check_id"]
    assert trip and agent_runs == []
    _tick()
    assert agent_runs == []  # another worker may still be on it
    _watch_row(watch["id"], pending_since=datetime.utcnow() - timedelta(minutes=5))
    world.total(30)  # still past the limit, so no new trip
    for _ in range(3):
        _make_due(watch["id"])
        _tick()
    told = [n for n in world.inbox() if n["type"] == "watch_tripped"]
    assert [n["subject"]["trip_check_id"] for n in told] == [trip]
    assert told[0]["subject"]["value"]["items"][0]["value"] == 40
    assert len(agent_runs) == (1 if action == "prompt" else 0)
    assert _watch_row(watch["id"]).pending_event is None


def test_back_to_normal_is_told_when_its_worker_died_before_telling(world, monkeypatch):
    from app.services import watch_runner

    async def dies(*a, **kw):
        raise RuntimeError("the worker died")
    watch = world.create()
    _trip(world, watch["id"])
    world.total(500)
    with monkeypatch.context() as m:
        m.setattr(watch_runner, "_act", dies)
        _make_due(watch["id"])
        _tick()
    _watch_row(watch["id"], pending_since=datetime.utcnow() - timedelta(minutes=5))
    for _ in range(2):
        _tick()
    assert [n["type"] for n in world.inbox()].count("watch_normal") == 1


@pytest.mark.parametrize("hosted", [False, True])
def test_a_prompt_cut_off_midway_is_reported_not_repeated(world, agent_runs, hosted):
    from sqlalchemy import delete, update

    from app.dependencies import async_session_maker
    from app.models.completion import Completion
    watch = world.create(action="prompt", prompt={"content": "Find out why"},
                         run_report_id=_home(world) if hosted else None)
    if hosted:
        _trip(world, watch["id"])  # an earlier run that ended well
    _trip(world, watch["id"])
    report_id = agent_runs[-1]["report_id"]
    ran = len(agent_runs)

    async def cut_off():
        async with async_session_maker() as db:
            await db.execute(delete(Completion).where(Completion.report_id == report_id, Completion.role == "system"))
            await db.execute(update(Completion).where(Completion.report_id == report_id).values(status="in_progress"))
            await db.commit()
    _run(cut_off())
    _watch_row(watch["id"], prompt_started_at=datetime.utcnow() - timedelta(hours=1))
    for _ in range(2):
        _tick()
    assert len(agent_runs) == ran
    assert [n["type"] for n in world.inbox()].count("automation_failed") == 1
    row = next(n for n in world.inbox() if n["type"] == "watch_tripped")
    assert (row["subject"]["run"], row["subject"]["report_id"]) == ("failed", report_id)


def test_a_new_outage_is_told_after_the_last_one_was_cleared(world):
    def outage():
        _watch_row(watch["id"], failure_streak=2)
        _make_due(watch["id"])
        _tick()
        return [n for n in world.inbox() if n["subject"].get("event") == "problem"]

    watch = world.create()
    world.total(None)
    first = outage()
    assert len(first) == 1
    assert world.call("post", f"/notifications/{first[0]['id']}/dismiss").status_code == 200
    second = outage()
    assert len(second) == 1 and second[0]["id"] != first[0]["id"]


def test_a_shared_watch_checks_as_each_person_and_runs_no_prompt_for_them(world, agent_runs):
    watch = world.create(action="prompt", prompt={"content": "Find out why", "model_id": "owner-only"}, agent_ids=[world.ds_id])
    world.share(watch["id"], user_ids=[world.member_id, world.outsider_id])
    invite = world.call("get", "/watches", world.member).json()["invites"][0]
    assert invite["has_access"] is True

    # No access to the data: told so, and turning it on is refused.
    assert world.call("get", "/watches", world.outsider).json()["invites"][0]["has_access"] is False
    r = world.call("post", f"/watches/shared/{invite['id']}/turn-on", world.outsider, json={})
    assert (r.status_code, r.json()["error_code"]) == (403, "watch.no_access")

    mine = world.call("post", f"/watches/shared/{invite['id']}/turn-on", world.member, json={}).json()
    assert (mine["auto_run"], mine["prompt"].get("model_id")) == (False, None)
    world.total(40)
    for w in (watch, mine):
        _make_due(w["id"])
    _tick()
    assert [r["user_id"] for r in agent_runs] == [world.admin_id]
    alert = world.inbox(world.member)[0]
    assert (alert["type"], alert["subject"]["run"]) == ("watch_tripped", "offer")

    # They start it themselves, once, and the session is theirs.
    assert world.call("post", f"/watches/{mine['id']}/run-prompt", world.member).status_code == 200
    assert world.call("post", f"/watches/{mine['id']}/run-prompt", world.member).status_code == 409


def test_a_person_may_turn_auto_run_on_for_their_copy(world, agent_runs):
    watch = world.create(action="prompt", prompt={"content": "Find out why"})
    shared = world.share(watch["id"], user_ids=[world.member_id])["shared"]["id"]
    mine = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={}).json()
    r = world.call("patch", f"/watches/{mine['id']}", world.member, json={"auto_run": True})
    assert (r.status_code, r.json()["auto_run"]) == (200, True)
    # Their choice, not the owner's: the owner's own stays as it was.
    world.call("patch", f"/watches/{watch['id']}", json={"auto_run": False})
    world.total(40)
    for w in (watch, mine):
        _make_due(w["id"])
    _tick()
    assert [r["user_id"] for r in agent_runs] == [world.member_id]


def test_only_an_admin_shares_and_only_the_owner_changes_a_shared_watch(world):
    watch = world.create()
    shared = world.share(watch["id"], user_ids=[world.member_id])["shared"]["id"]
    mine = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={}).json()
    assert world.call("put", f"/watches/{mine['id']}/sharing", world.member,
                      json={"visibility": "internal"}).status_code == 403
    r = world.call("patch", f"/watches/{mine['id']}", world.member, json={"title": "mine"})
    assert r.json()["error_code"] == "watch.shared_edit"

    # The owner's change reaches the copy, which starts over and says so.
    new_rule = {**RULE, "conditions": [{**RULE["conditions"][0], "value": 5}]}
    world.call("patch", f"/watches/{watch['id']}", json={"rule": new_rule})
    copy = world.call("get", f"/watches/{mine['id']}", world.member).json()
    assert copy["rule"]["conditions"][0]["value"] == 5
    assert copy["shared"]["updated"] is True
    seen = world.call("patch", f"/watches/{mine['id']}", world.member, json={"seen": True}).json()
    assert seen["shared"]["updated"] is False


def test_personal_time_survives_the_owners_edits(world):
    watch = world.create(interval_minutes=None, cron_schedule="0 8 * * 1-5")
    shared = world.share(watch["id"], visibility="internal")["shared"]["id"]
    mine = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={"personal_time": "06:30"}).json()
    assert mine["cron_schedule"] == "30 6 * * 1-5"
    world.call("patch", f"/watches/{watch['id']}", json={"cron_schedule": "0 9 * * *"})
    copy = world.call("get", f"/watches/{mine['id']}", world.member).json()
    assert (copy["cron_schedule"], copy["shared"]["cron_schedule"]) == ("30 6 * * *", "0 9 * * *")
    assert world.call("get", f"/watches/{watch['id']}").json()["cron_schedule"] == "0 9 * * *"


@pytest.mark.parametrize("how", ["private", "delete", "remove_person"])
def test_no_longer_shared_means_the_copy_is_gone(world, how):
    watch = world.create()
    shared = world.share(watch["id"], user_ids=[world.member_id])["shared"]["id"]
    mine = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={}).json()
    if how == "private":
        world.share(watch["id"], visibility="private")
    elif how == "delete":
        world.call("delete", f"/watches/{watch['id']}")
    else:
        world.share(watch["id"], user_ids=[world.outsider_id])
    assert world.call("get", f"/watches/{mine['id']}", world.member).status_code == 404
    assert world.call("get", f"/watches/{watch['id']}").status_code == (404 if how == "delete" else 200)


def test_losing_access_to_the_data_stops_the_answers(world):
    watch = world.create()
    shared = world.share(watch["id"], user_ids=[world.member_id])["shared"]["id"]
    mine = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={}).json()
    assert world.call("delete", f"/data_sources/{world.ds_id}/members/{world.member_id}").status_code == 204
    after = world.check(mine["id"], world.member)
    assert (after["status"], after["error_code"], after["last_value"]) == ("error", "access_lost", None)


def test_sharing_tells_only_people_who_can_open_the_data(world):
    def told():
        rows = world.call("get", "/notifications", world.member).json()["items"]
        return [n["title"] for n in rows if n["type"] == "share_watch"]

    first, second = world.create(), world.create(title="Second")
    world.share(first["id"], user_ids=[world.member_id])
    assert len(told()) == 1
    world.call("delete", f"/data_sources/{world.ds_id}/members/{world.member_id}")
    world.share(second["id"], user_ids=[world.member_id])
    assert len(told()) == 1
    invites = world.call("get", "/watches", world.member).json()["invites"]
    assert {i["title"]: i["has_access"] for i in invites}["Second"] is False


def test_a_transfer_needs_acceptance_and_leaves_the_old_values_behind(world):
    watch = world.create()
    world.check(watch["id"])
    t = world.call("post", "/automation-transfers", json={
        "automation_type": "watch", "automation_id": watch["id"], "to_user_id": world.outsider_id}).json()
    assert world.call("get", f"/watches/{watch['id']}").status_code == 200
    out = world.call("post", f"/automation-transfers/{t['id']}/accept", world.outsider)
    assert out.status_code == 200, out.json()
    assert world.call("get", f"/watches/{watch['id']}").status_code == 404
    taken = world.call("get", f"/watches/{watch['id']}", world.outsider).json()
    # They cannot reach the data, so it waits paused.
    assert (taken["status"], taken["last_value"]) == ("paused", None)
    assert world.call("get", f"/watches/{watch['id']}/checks", world.outsider).json()["checks"] == []


def test_someone_who_leaves_stops_checking_and_others_go_on(world):
    watch = world.create()
    shared = world.share(watch["id"], user_ids=[world.member_id])["shared"]["id"]
    mine = world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={}).json()
    members = world.call("get", f"/organizations/{world.org_id}/members").json()
    row = next(m for m in members if str((m.get("user") or {}).get("id") or m.get("user_id")) == world.member_id)
    r = world.call("delete", f"/organizations/{world.org_id}/members/{row['id']}")
    assert r.status_code in (200, 204), r.text
    for w in (watch, mine):
        _make_due(w["id"])
    _tick()
    assert len(world.call("get", f"/watches/{watch['id']}/checks").json()["checks"]) == 1
    everyone = {w["id"]: w for w in world.call("get", "/watches?everyone=true").json()["watches"]}
    assert everyone[mine["id"]]["status"] == "paused"


def test_a_person_has_a_limit_of_active_watches(world):
    world.call("put", "/organization/settings", json={"config": {"watch_max_active_per_user": {"value": 1}}})
    first = world.create()
    body = {"step_id": world.step_id, "title": "x", "rule": RULE, "interval_minutes": 60}
    assert world.call("post", "/watches", json=body).json()["error_code"] == "watch.limit"
    world.call("patch", f"/watches/{first['id']}", json={"is_active": False})
    assert world.call("post", "/watches", json=body).status_code == 200
    assert world.call("patch", f"/watches/{first['id']}", json={"is_active": True}).json()["error_code"] == "watch.limit"


# ── the agent's tools ──

def _use_tool(tool_cls, world, user_id, **tool_input):
    """One tool call as the agent makes it, by `user_id` in the conversation
    that holds the watched result."""
    async def go():
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.dependencies import async_session_maker
        from app.models.organization import Organization
        from app.models.query import Query
        from app.models.report import Report
        from app.models.step import Step
        from app.models.user import User
        async with async_session_maker() as db:
            step = await db.get(Step, world.step_id)
            query = await db.get(Query, step.query_id)
            report = (await db.execute(select(Report).options(selectinload(Report.data_sources))
                                       .where(Report.id == query.report_id))).scalar_one()
            ctx = {"db": db, "user": await db.get(User, user_id), "report": report,
                   "organization": await db.get(Organization, world.org_id)}
            values = {"result_id": str(query.id), **tool_input}
            if "watch_id" in tool_input:
                values.pop("result_id")
            events = [e async for e in tool_cls().run_stream(values, ctx)]
        return events[-1].payload["output"]
    return _run(go())


def test_the_agent_proposes_and_the_person_starts(world):
    from app.ai.tools.implementations.create_watch import CreateWatchTool
    out = _use_tool(CreateWatchTool, world, world.admin_id, title="Low total", rule=RULE, interval_minutes=60)
    assert out["success"], out
    assert (out["started"], out["matched"]) == (False, False)
    draft = world.call("get", f"/watches/{out['watch_id']}").json()
    assert draft["is_draft"] and draft["next_check_at"] is None
    started = world.call("post", f"/watches/{out['watch_id']}/start")
    assert started.status_code == 200, started.json()
    assert started.json()["is_active"] and started.json()["next_check_at"]


def test_the_agents_prompt_runs_in_the_conversation_it_was_asked_in(world):
    from app.ai.tools.implementations.create_watch import CreateWatchTool
    from app.ai.tools.implementations.edit_watch import EditWatchTool
    out = _use_tool(CreateWatchTool, world, world.admin_id, title="Low", rule=RULE, interval_minutes=2, prompt="Check why")
    assert out["success"], out

    def runs_in():
        return (world.call("get", f"/watches/{out['watch_id']}").json()["run_report"] or {}).get("id")
    assert runs_in() == _home(world)
    for new_session in (True, False):
        assert _use_tool(EditWatchTool, world, world.admin_id, watch_id=out["watch_id"], new_session=new_session)["success"]
        assert runs_in() == (None if new_session else _home(world))


def test_the_agent_is_sent_back_for_fixed_dates_and_wrong_columns(world):
    from app.ai.tools.implementations.create_watch import CreateWatchTool
    wrong = {**RULE, "conditions": [{**RULE["conditions"][0], "column": "revenue"}]}
    out = _use_tool(CreateWatchTool, world, world.admin_id, title="x", rule=wrong, interval_minutes=60)
    assert not out["success"] and "total (number)" in out["error"]
    world.step_id = world.step("SELECT sum(amount) AS total FROM orders WHERE '2026-01-01' < '2026-02-01'")
    out = _use_tool(CreateWatchTool, world, world.admin_id, title="x", rule=RULE, interval_minutes=60)
    assert not out["success"] and out["fixed_dates"] == ["2026-01-01", "2026-02-01"]
    assert world.call("get", "/watches").json()["watches"] == []


def test_the_agent_may_set_a_rule_on_a_column_that_is_empty_today(world):
    from app.ai.tools.implementations.create_watch import CreateWatchTool
    world.step_id = world.step("SELECT amount AS late FROM orders WHERE 1 = 0")
    rule = {"conditions": [{"column": "late", "type": "number", "op": "gt", "value": 2}]}
    out = _use_tool(CreateWatchTool, world, world.admin_id, title="Late", rule=rule, interval_minutes=60)
    assert out["success"], out


def test_the_agents_proposal_carries_the_figure_without_the_rows(world):
    from app.ai.tools.implementations.create_watch import CreateWatchTool
    out = _use_tool(CreateWatchTool, world, world.admin_id, title="Any", rule={"has_rows": True}, interval_minutes=60)
    assert out["value"]["matched_rows"] == 1 and "rows" not in out["value"]


def test_fields_the_agent_leaves_null_stay_as_they_are(world):
    from app.ai.tools.implementations.edit_watch import EditWatchTool
    watch = world.create(remind_every_hours=6)
    out = _use_tool(EditWatchTool, world, world.admin_id, watch_id=watch["id"], title="Renamed",
                    cron_schedule=None, interval_minutes=None, remind_every_hours=None)
    assert out["success"], out
    after = world.call("get", f"/watches/{watch['id']}").json()
    assert (after["title"], after["interval_minutes"], after["remind_every_hours"]) == ("Renamed", 60, 6)
    _use_tool(EditWatchTool, world, world.admin_id, watch_id=watch["id"], remind_every_hours=0)
    assert world.call("get", f"/watches/{watch['id']}").json()["remind_every_hours"] is None


def test_the_agent_changes_only_its_users_own_watches(world):
    from app.ai.tools.implementations.edit_watch import EditWatchTool
    watch = world.create()
    denied = _use_tool(EditWatchTool, world, world.member_id, watch_id=watch["id"], action="delete")
    assert not denied["success"]
    assert _use_tool(EditWatchTool, world, world.admin_id, watch_id=watch["id"], action="pause")["status"] == "paused"
    out = _use_tool(EditWatchTool, world, world.admin_id, watch_id=watch["id"], interval_minutes=120)
    assert (out["interval_minutes"], out["rule"]["conditions"][0]["value"]) == (120, 100)
    assert _use_tool(EditWatchTool, world, world.admin_id, watch_id=watch["id"], action="delete")["success"]
    assert world.call("get", f"/watches/{watch['id']}").status_code == 404


def test_the_agent_sees_its_users_watches_as_they_are_now(world):
    """Started or paused outside the chat, or made in another one."""
    def section(user_id):
        async def go():
            from sqlalchemy import select

            from app.ai.context.context_hub import ContextHub
            from app.dependencies import async_session_maker
            from app.models.report import Report
            from app.models.user import User
            async with async_session_maker() as db:
                hub = ContextHub.__new__(ContextHub)
                hub.db = db
                hub.report = (await db.execute(select(Report).limit(1))).scalars().first()
                hub.user = await db.get(User, user_id)
                out = await hub._build_watches_section()
                # The minimum as it is now, over what an earlier message says.
                assert not out or 'shortest_interval_minutes="1"' in out.render()
                return {w.title: w for w in out.items} if out else {}
        return _run(go())

    first, second = world.create(), world.create(title="Second")
    world.call("patch", f"/watches/{second['id']}", json={"is_active": False})
    owner = world.call("get", f"/watches/{first['id']}").json()["user_id"]
    seen = section(owner)
    assert seen[first["title"]].status.startswith("running") and seen["Second"].status == "paused"
    assert section(world.member_id) == {}

    shared = world.share(first["id"], user_ids=[world.member_id])["shared"]["id"]
    world.call("post", f"/watches/shared/{shared}/turn-on", world.member, json={})
    assert section(world.member_id)[first["title"]].shared_by
