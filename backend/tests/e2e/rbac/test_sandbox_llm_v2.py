"""`llm.decide` on DataFrames, v2: decision models at table scale.

Contract (docs/feedback-loops/2026-12-14-sandbox-llm-decisions-v2.md):
- llm.decide asks every question about a row in ONE decision request per
  distinct row (split only by the model's max_questions);
- answers are cached per (model, question, value) in the database as they
  arrive: a second question set over the same rows sends only the new
  questions; classify/filter/score and decide share answers; a new process
  (empty in-memory cache) sends nothing for answers it has; a run stopped
  half-way keeps what it received and the re-run sends only the rest;
- failures are not cached; refusals are;
- every request goes through one limiter per (org, model): 429s back off
  (Retry-After honoured) and intermittent 5xx retry, without failing values;
- a call whose estimated time exceeds the run's remaining budget is refused
  before any request, unless the run may continue in the background;
- progress is reported at most once a second with done never going down;
- the org's default decision model is validated and is what decide uses.

Boundaries faked: the decision HTTP server (tests/mocks/fake_decision_server.py)
and the Anthropic client. Everything else - DB, access, sandbox child, RPC - is real.
"""
from __future__ import annotations

import asyncio
import json
import time
import types

import pytest

from tests.e2e.rbac.test_sandbox_llm import (  # noqa: F401 - fixtures
    _add_decision_model,
    _build,
    _fresh_answer_cache,
    _h,
    _models,
    _set,
    _user_id,
    access_license,
    fake_chat,
    fake_decisions,
    run_code,
    world,
)

QUESTIONS = {
    "refund": {"type": "predicate", "q": "Does the customer ask for a refund?"},
    "topic": {"type": "choice", "q": "What is the ticket about?", "choices": ["billing", "shipping", "product"]},
    "urgency": {"type": "score", "q": "How urgent is it?", "low": 1, "high": 5},
}


def _answer(state, q):
    """Deterministic answers from the row: tickets mentioning 'refund' ask for
    one; topic from keywords; urgency = number of '!' (level index)."""
    text = json.dumps(state) if isinstance(state, dict) else str(state)
    t, instr = q.get("type"), q.get("instructions") or ""
    if t == "noul":
        return 0.97 if "refund" in text else 0.04
    if t == "choice":
        for k in (q.get("criteria") or {}):
            if k in text:
                return k
        return "product"
    if t == "score":
        return min(4, text.count("!"))
    return None


def _decision(w, **cfg) -> dict:
    """A decision model with extra config (max_questions, max_concurrency ...)."""
    if not cfg:
        return _add_decision_model(w)
    r = w.client.post("/api/llm/providers", json={
        "name": f"decide-{w.sfx}-{len(cfg)}", "provider_type": "custom",
        "credentials": {"base_url": "https://decisions.example.com/v1", "api_key": "dummy-key"},
        "models": [{"model_id": "jev-1.14.0", "name": f"Decider {w.sfx}", "is_custom": True,
                    "model_kind": "decision", "config": {"decision_format": "systemone", **cfg}}],
    }, headers=_h(w.t, w.org))
    assert r.status_code == 200, r.json()
    return _models(w.client, w.t, w.org, kind="decision")[0]


def _tickets(n: int) -> list:
    topics = ["billing", "shipping", "product"]
    return [{"id": i, "text": f"ticket {i} about {topics[i % 3]}" + (" refund please" if i % 4 == 0 else "")
             + "!" * (i % 5), "amount": round(i * 1.5, 2)} for i in range(n)]


def ask(w, op, values, spec, *, model=None, clear_lru=False, setup=None, user=None):
    """Run one llm call on the trusted side, as the sandbox's RPC would.
    Returns (result, helpers, progress events)."""
    from app.ai.code_execution import sandbox_llm

    if clear_lru:
        sandbox_llm.ANSWER_CACHE.clear()
    events: list = []

    async def _go():
        _, helpers = await _build(w.org, _user_id(user or w.admin))
        llm = helpers.llm
        llm.progress_sink = lambda e: events.append({**e, "_t": time.monotonic()})
        if setup:
            setup(llm)
        try:
            res = await llm.acall(op, {"values": values, "spec": spec, "model": model})
        finally:
            await llm.drain()
        return res, helpers

    res, helpers = asyncio.run(_go())
    return res, helpers, events


def _wire_question_counts(server) -> list:
    return [len(r["json"]["questions"]) for r in server.requests]


# ── one request per row, all questions ──────────────────────────────────────

def test_decide_on_a_dataframe_asks_every_question_in_one_request_per_distinct_row(world, fake_chat, fake_decisions):
    _decision(world)
    fake_decisions.answer_with(_answer)
    rows = _tickets(40)
    code = f'''
def generate_df(ds_clients, excel_files, llm):
    df = pd.DataFrame({rows!r} * 3)  # every row three times
    out = llm.decide(df[["text", "amount"]], {QUESTIONS!r}, with_proba=True)
    return df.join(out)
'''
    df, _, helpers = run_code(world.org, _user_id(world.admin), code)
    assert len(df) == 120
    # One request per distinct row, each carrying all three questions.
    assert fake_decisions.calls == 40
    assert _wire_question_counts(fake_decisions) == [3] * 40
    # The row went over the wire as a JSON object of the selected columns.
    state = fake_decisions.requests[0]["json"]["state"]
    assert isinstance(state, dict) and set(state) == {"text", "amount"}
    # Answers are the row's own, aligned to the index, with probabilities.
    for _, r in df.iterrows():
        assert bool(r["refund"]) == ("refund" in r["text"])
        assert r["topic"] in r["text"]
        assert float(r["urgency"]) == 1 + min(4, r["text"].count("!"))
        assert r["refund_p"] in (0.97, 0.04)
    assert df["refund"].dtype == bool
    assert fake_chat.requests == []
    line = helpers.llm.observation_line()
    assert line.startswith("llm: 40 values (0 cached), 40 requests")


def test_questions_beyond_the_model_limit_split_into_the_fewest_requests(world, fake_decisions):
    _decision(world, max_questions=2)
    fake_decisions.answer_with(_answer)
    qs = {f"q{k}": {"type": "predicate", "q": f"is it about thing {k}?"} for k in range(5)}
    res, _, _ = ask(world, "decide", [r["text"] for r in _tickets(10)], {"questions": qs})
    assert res["requests"] == fake_decisions.calls == 10 * 3  # ceil(5 / 2) per value
    assert sorted(_wire_question_counts(fake_decisions)) == sorted([2, 2, 1] * 10)
    assert all(set(a) == set(qs) and all(a[n]["a"] is not None for n in qs) for a in res["answers"])


# ── the answer cache ─────────────────────────────────────────────────────────

def test_a_new_question_over_the_same_rows_sends_only_that_question(world, fake_decisions):
    _decision(world)
    fake_decisions.answer_with(_answer)
    values = [r["text"] for r in _tickets(30)]
    two = {k: QUESTIONS[k] for k in ("refund", "topic")}
    first, _, _ = ask(world, "decide", values, {"questions": two})
    assert first["requests"] == 30 and first["sent"] == 30
    n = fake_decisions.calls
    second, _, _ = ask(world, "decide", values, {"questions": QUESTIONS})
    assert fake_decisions.calls - n == 30
    assert _wire_question_counts(fake_decisions)[n:] == [1] * 30  # only urgency
    assert second["cached"] == 0 and second["sent"] == 30
    assert [a["refund"] for a in second["answers"]] == [a["refund"] for a in first["answers"]]
    # Asked a third time: everything is cached.
    n = fake_decisions.calls
    third, _, _ = ask(world, "decide", values, {"questions": QUESTIONS})
    assert fake_decisions.calls == n and third["cached"] == 30 and third["requests"] == 0


def test_classify_filter_and_decide_share_answers(world, fake_decisions):
    _decision(world)
    fake_decisions.answer_with(_answer)
    values = [r["text"] for r in _tickets(12)]
    ask(world, "decide", values, {"questions": QUESTIONS})
    n = fake_decisions.calls
    res, _, _ = ask(world, "filter", values, {"condition": QUESTIONS["refund"]["q"]})
    assert fake_decisions.calls == n and res["cached"] == 12
    assert [a["a"] for a in res["answers"]] == ["refund" in v for v in values]
    res, _, _ = ask(world, "classify", values, {"labels": QUESTIONS["topic"]["choices"],
                                               "instructions": QUESTIONS["topic"]["q"]})
    assert fake_decisions.calls == n and res["cached"] == 12
    # ...and the other way round: decide reuses a classify answer.
    ask(world, "score", values + ["brand new!"], {"criterion": "how angry", "low": 1, "high": 5})
    n = fake_decisions.calls
    res, _, _ = ask(world, "decide", values, {"questions": {"anger": {"type": "score", "q": "how angry",
                                                                       "low": 1, "high": 5}}})
    assert fake_decisions.calls == n and res["cached"] == 12


def test_answers_survive_a_new_process_and_are_not_shared_across_orgs(world, fake_decisions, bootstrap_admin):
    _decision(world)
    fake_decisions.answer_with(_answer)
    values = [r["text"] for r in _tickets(25)]
    first, _, _ = ask(world, "decide", values, {"questions": QUESTIONS})
    n = fake_decisions.calls
    # A restarted backend has an empty in-memory cache: the table answers.
    again, helpers, _ = ask(world, "decide", values, {"questions": QUESTIONS}, clear_lru=True)
    assert fake_decisions.calls == n
    assert again["cached"] == 25 and helpers.llm.store.db_hits == 25 * 3
    assert again["answers"] == first["answers"]
    # The table rows are encrypted at rest and keyed by hashes, not text.
    from sqlalchemy import text as sql
    from app.dependencies import async_session_maker

    async def _raw():
        async with async_session_maker() as db:
            return (await db.execute(sql("SELECT spec_hash, value_hash, answer FROM llm_answer_cache "
                                         "WHERE organization_id = :o"), {"o": str(world.org)})).all()
    raw = asyncio.run(_raw())
    assert len(raw) == 25 * 3
    blob = " ".join(str(c) for r in raw for c in r)
    assert "ticket" not in blob and "refund" not in blob.lower()


def test_a_run_stopped_half_way_keeps_its_answers_and_the_rerun_sends_only_the_rest(world, fake_decisions):
    _decision(world, max_concurrency=8)
    fake_decisions.answer_with(_answer).delay(0.05)
    values = [r["text"] for r in _tickets(300)]

    async def _stopped():
        _, helpers = await _build(world.org, _user_id(world.admin))
        task = asyncio.ensure_future(helpers.llm.acall("decide", {"values": values,
                                                                  "spec": {"questions": QUESTIONS}}))
        # Half way by what was answered, not by the clock: a busy machine can
        # take more than a second to get the first answers.
        while fake_decisions.status_counts.get(200, 0) <= 20 and not task.done():
            await asyncio.sleep(0.01)
        task.cancel()  # the user pressed Stop / the sandbox died
        with pytest.raises(asyncio.CancelledError):
            await task
        await helpers.llm.drain()

    asyncio.run(_stopped())
    first_ok = fake_decisions.status_counts.get(200, 0)
    assert 20 < first_ok < 300
    n = fake_decisions.calls
    res, _, _ = ask(world, "decide", values, {"questions": QUESTIONS}, clear_lru=True)
    resent = fake_decisions.calls - n
    # Every answer received before Stop was saved; only the rest is sent.
    assert res["cached"] == first_ok
    assert resent == 300 - first_ok
    assert res["failed"] == 0 and all(a is not None for a in res["answers"])


def test_running_out_of_time_mid_call_says_how_far_it_got(world, fake_decisions):
    _decision(world, max_concurrency=8)
    fake_decisions.answer_with(_answer).delay(0.05)
    values = [r["text"] for r in _tickets(300)]

    def short(llm):
        llm.run_deadline = time.monotonic() + 1.5
        llm.can_background = True  # skip the up-front estimate: the deadline cuts it

    with pytest.raises(Exception) as ei:
        ask(world, "decide", values, {"questions": QUESTIONS}, setup=short)
    msg = str(ei.value)
    assert "ran out of time after" in msg and "of 300 new values" in msg and "saved" in msg
    got = fake_decisions.status_counts.get(200, 0)
    res, _, _ = ask(world, "decide", values, {"questions": QUESTIONS}, clear_lru=True)
    assert res["cached"] == got and res["sent"] == 300 - got


def test_failures_are_not_cached_but_refusals_are(world, fake_decisions):
    _decision(world)
    values = ["one", "two", "three"]
    fake_decisions.fail(400)  # not transient: no retries
    with pytest.raises(Exception) as ei:
        ask(world, "decide", values, {"questions": {"r": QUESTIONS["refund"]}})
    assert "every request" in str(ei.value)
    fake_decisions._status = None
    fake_decisions.refuse()
    n = fake_decisions.calls
    res, _, _ = ask(world, "decide", values, {"questions": {"r": QUESTIONS["refund"]}})
    assert fake_decisions.calls - n == 3  # nothing was cached from the failures
    # A question the model leaves out of a 200 answer is its refusal: cached.
    assert res["declined"] == 3 and [a["r"]["a"] for a in res["answers"]] == [None] * 3
    n = fake_decisions.calls
    ask(world, "decide", values, {"questions": {"r": QUESTIONS["refund"]}}, clear_lru=True)
    assert fake_decisions.calls == n


def test_an_explicit_refusal_is_cached(world, fake_decisions):
    r = world.client.post("/api/llm/providers", json={
        "name": f"oa-{world.sfx}", "provider_type": "custom",
        "credentials": {"base_url": "https://decisions.example.com/v1", "api_key": "dummy-key"},
        "models": [{"model_id": "dec-1", "name": f"OA {world.sfx}", "is_custom": True,
                    "model_kind": "decision", "config": {"decision_format": "openai"}}],
    }, headers=_h(world.t, world.org))
    assert r.status_code == 200, r.json()
    fake_decisions.refuse()
    res, _, _ = ask(world, "decide", ["a", "b"], {"questions": {"r": QUESTIONS["refund"]}})
    assert res["declined"] == 2 and [a["r"]["a"] for a in res["answers"]] == [None, None]
    n = fake_decisions.calls
    res, _, _ = ask(world, "decide", ["a", "b"], {"questions": {"r": QUESTIONS["refund"]}}, clear_lru=True)
    assert fake_decisions.calls == n and res["cached"] == 2


def test_a_changed_model_endpoint_does_not_reuse_answers(world, fake_decisions):
    dm = _decision(world)
    fake_decisions.answer_with(_answer)
    ask(world, "decide", ["x", "y"], {"questions": {"r": QUESTIONS["refund"]}})
    n = fake_decisions.calls
    r = world.client.put(f"/api/llm/models/{dm['id']}/decision", json={"api_model_id": "jev-2.0.0"},
                         headers=_h(world.t, world.org))
    assert r.status_code == 200, r.json()
    ask(world, "decide", ["x", "y"], {"questions": {"r": QUESTIONS["refund"]}})
    assert fake_decisions.calls - n == 2
    assert fake_decisions.requests[-1]["json"]["model"] == "jev-2.0.0"


# ── rate limits, retries, the budget ─────────────────────────────────────────

def test_429s_and_intermittent_errors_are_absorbed_without_failing_values(world, fake_decisions):
    _decision(world, max_concurrency=64)
    # Retry-After matches the server's one-second window: a shorter one would be
    # refused again and again within it, and use up a value's attempts.
    fake_decisions.answer_with(_answer).limit_rps(150, retry_after=1.0).fail_every(9, 503)
    values = [r["text"] for r in _tickets(600)]
    res, helpers, _ = ask(world, "decide", values, {"questions": QUESTIONS})
    s = helpers.llm.summary()
    assert res["failed"] == 0 and all(a is not None for a in res["answers"])
    assert fake_decisions.status_counts.get(429, 0) > 0 and fake_decisions.status_counts.get(503, 0) > 0
    assert s["rate_limited"] > 0 and s["retries"] >= fake_decisions.status_counts[503]
    assert fake_decisions.status_counts[200] == 600
    assert fake_decisions.max_in_flight <= 64


def test_concurrent_calls_on_one_model_share_one_limit(world, fake_decisions):
    _decision(world, max_concurrency=6)
    fake_decisions.answer_with(_answer).delay(0.02)

    async def _go():
        _, h1 = await _build(world.org, _user_id(world.admin))
        _, h2 = await _build(world.org, _user_id(world.admin))
        vals = [r["text"] for r in _tickets(120)]
        await asyncio.gather(
            h1.llm.acall("decide", {"values": vals[:60], "spec": {"questions": QUESTIONS}}),
            h2.llm.acall("decide", {"values": vals[60:], "spec": {"questions": QUESTIONS}}),
        )
        await h1.llm.drain()
        await h2.llm.drain()

    asyncio.run(_go())
    assert fake_decisions.calls == 120
    assert fake_decisions.max_in_flight <= 6


def test_a_call_that_cannot_fit_the_time_left_is_refused_before_any_request(world, fake_decisions):
    _decision(world, max_concurrency=8)
    fake_decisions.answer_with(_answer)
    values = [r["text"] for r in _tickets(2000)]  # ~2000 / (8 / 0.25s) = 62s estimated

    def tight(llm):
        llm.run_deadline = time.monotonic() + 20

    with pytest.raises(Exception) as ei:
        ask(world, "decide", values, {"questions": QUESTIONS}, setup=tight)
    msg = str(ei.value)
    assert "2,000 new values" in msg and "left" in msg and "sample" in msg
    assert fake_decisions.calls == 0

    def background(llm):
        llm.run_deadline = time.monotonic() + 20
        llm.can_background = True

    res, _, _ = ask(world, "decide", values, {"questions": QUESTIONS}, setup=background)
    assert res["sent"] == 2000 and res["failed"] == 0


def test_the_values_cap_refuses_before_any_request(world, fake_decisions):
    _decision(world)
    _set(world.client, world.t, world.org, sandbox_llm_max_values=50)
    with pytest.raises(Exception) as ei:
        ask(world, "decide", [f"v{i}" for i in range(51)], {"questions": QUESTIONS})
    assert "51 new distinct values" in str(ei.value) and "limit of 50" in str(ei.value)
    assert fake_decisions.calls == 0


def test_progress_is_monotonic_and_at_most_once_a_second(world, fake_decisions):
    _decision(world, max_concurrency=16)
    fake_decisions.answer_with(_answer).delay(0.03)
    values = [r["text"] for r in _tickets(1500)]
    ask(world, "decide", values[:300], {"questions": QUESTIONS})
    res, _, events = ask(world, "decide", values, {"questions": QUESTIONS})
    # done counts cached values too: the bar starts where the cache left off.
    assert events[0]["stage"] == "llm" and events[0]["done"] == 300 and events[0]["cached"] == 300
    assert events[-1]["done"] == 1500 and events[-1]["total"] == 1500 and events[-1]["requests"] == 1200
    dones = [e["done"] for e in events]
    assert dones == sorted(dones)
    middle = events[1:-1]
    gaps = [b["_t"] - a["_t"] for a, b in zip(middle, middle[1:])]
    assert len(middle) >= 2 and all(g >= 0.9 for g in gaps)
    assert {e["model"] for e in events} == {f"Decider {world.sfx}"}


# ── models ───────────────────────────────────────────────────────────────────

def test_the_default_decision_model_is_validated_and_used(world, fake_chat, fake_decisions):
    a = _decision(world)
    b = _decision(world, max_questions=7)
    dms = _models(world.client, world.t, world.org, kind="decision")
    assert len(dms) == 2
    other = next(m for m in dms if m["id"] != dms[0]["id"])

    def put(v):
        return world.client.put("/api/organization/settings",
                                json={"config": {"default_decision_model_id": {"value": v}}},
                                headers=_h(world.t, world.org))

    def served():
        r = world.client.get("/api/organization/settings", headers=_h(world.t, world.org))
        assert r.status_code == 200
        return r.json()["config"]["default_decision_model_id"]["value"]

    assert served() == ""  # a default is optional, and none is not "on"
    assert put("no-such-model").status_code == 400
    assert put(world.small["id"]).status_code == 400  # a chat model
    assert put(other["id"]).status_code == 200
    assert served() == other["id"]
    fake_decisions.answer_with(_answer)
    res, _, _ = ask(world, "decide", ["refund now"], {"questions": QUESTIONS})
    assert res["model"]["record_id"] == other["id"]
    # A viewer cannot change it.
    r = world.client.put("/api/organization/settings",
                         json={"config": {"default_decision_model_id": {"value": None}}},
                         headers=_h(world.mark["token"], world.org))
    assert r.status_code == 403
    for nothing in (None, ""):
        assert put(other["id"]).status_code == 200
        assert put(nothing).status_code == 200
        assert served() == ""


def test_a_default_decision_model_stored_as_a_switch_reads_as_none(world):
    """Older builds stored "no default" as None, which became True. The API can
    no longer write that, so it is put in the database directly."""
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.organization_settings import OrganizationSettings

    def served():
        r = world.client.get("/api/organization/settings", headers=_h(world.t, world.org))
        return r.json()["config"]["default_decision_model_id"]["value"]

    async def store(value):
        async with async_session_maker() as db:
            row = (await db.execute(select(OrganizationSettings).where(
                OrganizationSettings.organization_id == str(world.org)))).scalar_one()
            stored = row.config["default_decision_model_id"]
            row.config = {**row.config, "default_decision_model_id": {**stored, "value": value}}
            await db.commit()

    served()  # the settings row exists after the first read
    asyncio.run(store(True))
    assert served() == ""


def test_decide_on_a_chat_model_answers_every_question_in_one_prompt(world, fake_chat):
    def answer(value, prompt):
        assert '"q0"' in prompt and '"q2"' in prompt
        return {"q0": "refund" in value, "q1": "billing" if "billing" in value else "product", "q2": 3}

    fake_chat.answer = answer
    code = f'''
def generate_df(ds_clients, excel_files, llm):
    df = pd.DataFrame({{"text": ["refund about billing", "product broke", "refund about billing"]}})
    return df.join(llm.decide(df["text"], {QUESTIONS!r}, with_proba=True))
'''
    df, _, _ = run_code(world.org, _user_id(world.admin), code)
    assert len(fake_chat.requests) == 1 and len(fake_chat.items_sent()) == 2
    assert list(df["refund"]) == [True, False, True]
    assert list(df["topic"]) == ["billing", "product", "billing"]
    assert list(df["urgency"]) == [3.0, 3.0, 3.0]
    assert df["refund_p"].isna().all()  # chat models give no probability


def test_question_specs_are_validated_with_actionable_messages(world, fake_decisions):
    _decision(world)
    bad = [
        ({"1x": QUESTIONS["refund"]}, "identifier"),
        ({"a": {"type": "maybe", "q": "?"}}, "use one of"),
        ({"a": {"type": "choice", "q": "?", "choices": []}}, "label"),
        ({"a": {"type": "predicate", "q": "?", "threshold": 2}}, "between 0 and 1"),
        ({"a": QUESTIONS["refund"], "a_p": QUESTIONS["refund"]}, "collide"),
        ({f"q{i}": QUESTIONS["refund"] for i in range(65)}, "at most 64"),
    ]
    for qs, needle in bad:
        with pytest.raises(Exception) as ei:
            ask(world, "decide", ["x"], {"questions": qs})
        assert needle in str(ei.value), (qs, str(ei.value))
    assert fake_decisions.calls == 0


def test_a_decision_model_that_cannot_answer_a_question_type_falls_back_to_chat(world, fake_chat, fake_decisions):
    _decision(world, question_types=["predicate", "choice"])
    fake_chat.answer = lambda v, p: {"q0": True, "q1": "billing", "q2": 2}
    res, _, _ = ask(world, "decide", ["refund billing"], {"questions": QUESTIONS})
    assert res["model"]["kind"] == "chat" and fake_decisions.calls == 0
    # Naming it explicitly is an error that says why.
    dm = _models(world.client, world.t, world.org, kind="decision")[0]
    with pytest.raises(Exception) as ei:
        ask(world, "decide", ["refund billing"], {"questions": QUESTIONS}, model=dm["id"])
    assert "does not answer score" in str(ei.value)


# ── retention ────────────────────────────────────────────────────────────────

def test_the_nightly_purge_drops_answers_past_the_org_window_and_of_deleted_models(world, fake_decisions):
    from datetime import datetime, timedelta

    from sqlalchemy import func, select, update

    from app.ai.code_execution.answer_store import purge_expired
    from app.dependencies import async_session_maker
    from app.models.llm_answer_cache import LLMAnswerCache as T

    dm = _decision(world)
    fake_decisions.answer_with(_answer)
    ask(world, "decide", [f"v{i}" for i in range(10)], {"questions": {"r": QUESTIONS["refund"]}})
    _set(world.client, world.t, world.org, sandbox_llm_cache_days=30)

    async def count():
        async with async_session_maker() as db:
            return (await db.execute(select(func.count()).select_from(T)
                                     .where(T.organization_id == str(world.org)))).scalar_one()

    async def age(n, days):
        async with async_session_maker() as db:
            ids = (await db.execute(select(T.id).where(T.organization_id == str(world.org)).limit(n))).scalars().all()
            await db.execute(update(T).where(T.id.in_(ids)).values(created_at=datetime.utcnow() - timedelta(days=days)))
            await db.commit()

    assert asyncio.run(count()) == 10
    asyncio.run(age(4, 31))
    asyncio.run(purge_expired())
    assert asyncio.run(count()) == 6
    # The aged answers are asked again; the rest still come from the table.
    n = fake_decisions.calls
    res, _, _ = ask(world, "decide", [f"v{i}" for i in range(10)], {"questions": {"r": QUESTIONS["refund"]}},
                    clear_lru=True)
    assert fake_decisions.calls - n == 4 and res["cached"] == 6
    # Deleting the model drops its answers.
    assert world.client.delete(f"/api/llm/models/{dm['id']}", headers=_h(world.t, world.org)).status_code in (200, 204)
    asyncio.run(purge_expired())
    assert asyncio.run(count()) == 0


def test_cache_days_zero_keeps_no_answers(world, fake_decisions):
    _decision(world)
    _set(world.client, world.t, world.org, sandbox_llm_cache_days=0)
    fake_decisions.answer_with(_answer)
    ask(world, "decide", ["a", "b"], {"questions": {"r": QUESTIONS["refund"]}})
    ask(world, "decide", ["a", "b"], {"questions": {"r": QUESTIONS["refund"]}}, clear_lru=True)
    assert fake_decisions.calls == 4
