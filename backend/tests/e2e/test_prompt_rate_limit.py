"""Per-user prompt rate limits and per-organization webhook rate limits.

Contract (AI settings, community edition):
  * ``prompt_rate_limit_per_minute`` / ``_per_hour`` / ``_per_day``: how many
    prompts EACH user may send in a sliding window; 0 / empty = no limit
    (the default). Over a limit the request is refused with HTTP 429,
    ``error_code = "prompt.rate_limited"``, a ``Retry-After`` header and
    ``params`` {window, limit, retry_after}; nothing of the refused prompt is
    written, and a refused attempt does not consume budget.
  * Every way a person sends a prompt counts: the report chat (JSON, SSE,
    queued), MCP tools that run the agent, chat platforms (Slack/Teams/
    WhatsApp/email: refused with a reply in the thread). Runs that are not a
    person's prompt do not: scheduled prompts, machine turns (trigger_source),
    test/eval runs, an admin running a saved prompt for others.
  * ``webhook_rate_limit_per_min`` / ``webhook_rate_limit_per_hour``: inbound
    deliveries per organization, shared by every worker (DB-backed).

Stubbed: AgentV2.main_execution (the LLM boundary) and chat-platform adapters.
Real: routes, services, settings, the database.
"""
import asyncio
import json
import math
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select

from app.ai.agent_v2 import AgentV2
from app.dependencies import async_session_maker
from app.models.completion import Completion
from app.models.organization import Organization
from app.models.rate_limit_event import RateLimitEvent
from app.models.user import User
from app.services import rate_limit_service
from app.services.rate_limit_service import RateLimitExceeded, consume
from app.services.webhook_service import WebhookService
from app.settings.config import settings as bow_settings

LIMIT_KEYS = ("prompt_rate_limit_per_minute", "prompt_rate_limit_per_hour", "prompt_rate_limit_per_day")


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def agent_succeeds(monkeypatch):
    async def fake_main_execution(self):
        self.system_completion.status = "success"
        self.db.add(self.system_completion)
        await self.db.commit()
    monkeypatch.setattr(AgentV2, "main_execution", fake_main_execution)


@pytest.fixture
def org(monkeypatch, create_user, login_user, whoami, create_llm_provider_and_models):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "sk-test-dummy")
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    create_llm_provider_and_models(token, org_id)
    return SimpleNamespace(token=token, org_id=org_id, user_id=me["id"])


@pytest.fixture
def member(test_client, org, create_user, login_user, whoami):
    email = f"member_{uuid.uuid4().hex[:8]}@test.com"
    r = test_client.post(f"/api/organizations/{org.org_id}/members",
                         json={"organization_id": org.org_id, "email": email, "role": "member"},
                         headers=_h(org.token, org.org_id))
    assert r.status_code == 200, r.text
    create_user(email=email, password="test123")
    token = login_user(email=email, password="test123")
    return SimpleNamespace(token=token, org_id=org.org_id, user_id=whoami(token)["id"])


def _set_limits(test_client, org, **values):
    r = test_client.put("/api/organization/settings",
                        json={"config": {k: {"value": v} for k, v in values.items()}},
                        headers=_h(org.token, org.org_id))
    assert r.status_code == 200, r.text
    return r.json()["config"]


def _report(create_report, who):
    return create_report(title=f"rl-{uuid.uuid4().hex[:8]}", user_token=who.token,
                         org_id=who.org_id, data_sources=[])["id"]


def _send(test_client, who, report_id, *, mode="json", content=None):
    body = {"prompt": {"content": content or f"q {uuid.uuid4().hex[:6]}", "mentions": [{}]}}
    url = f"/api/reports/{report_id}/completions"
    if mode == "json":
        return test_client.post(f"{url}?background=true", json=body, headers=_h(who.token, who.org_id))
    if mode == "stream":
        body["stream"] = True
        return test_client.post(url, json=body, headers=_h(who.token, who.org_id))
    if mode == "queue":
        body["queue"] = True
        return test_client.post(url, json=body, headers=_h(who.token, who.org_id))
    raise AssertionError(mode)


def _user_prompts(report_id):
    async def go():
        async with async_session_maker() as db:
            return int((await db.execute(select(func.count()).select_from(Completion).where(
                Completion.report_id == report_id, Completion.role == "user"))).scalar_one())
    return _run(go())


def _events(org_id, subject_id, scope="prompt"):
    async def go():
        async with async_session_maker() as db:
            return int((await db.execute(select(func.count()).select_from(RateLimitEvent).where(
                RateLimitEvent.scope == scope, RateLimitEvent.organization_id == str(org_id),
                RateLimitEvent.subject_id == str(subject_id)))).scalar_one())
    return _run(go())


def _assert_refused(resp, *, window, limit):
    assert resp.status_code == 429, resp.text
    body = resp.json()
    assert body["error_code"] == "prompt.rate_limited"
    assert body["params"]["window"] == window
    assert body["params"]["limit"] == limit
    retry = int(resp.headers["Retry-After"])
    assert retry == body["params"]["retry_after"]
    assert 1 <= retry <= {"minute": 60, "hour": 3600, "day": 86400}[window]


# ── settings ────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_limits_default_to_off_and_off_records_nothing(test_client, org, create_report, agent_succeeds):
    config = test_client.get("/api/organization/settings", headers=_h(org.token, org.org_id)).json()["config"]
    for key in LIMIT_KEYS + ("webhook_rate_limit_per_hour",):
        assert config[key]["value"] == 0, key
    assert config["webhook_rate_limit_per_min"]["value"] == 60

    report_id = _report(create_report, org)
    for _ in range(6):
        assert _send(test_client, org, report_id).status_code == 200
    assert _user_prompts(report_id) == 6
    assert _events(org.org_id, org.user_id) == 0  # off costs no writes


@pytest.mark.e2e
@pytest.mark.parametrize("key", LIMIT_KEYS + ("webhook_rate_limit_per_min", "webhook_rate_limit_per_hour"))
def test_limit_settings_accept_whole_numbers_and_empty_and_refuse_the_rest(test_client, org, key):
    def put(value):
        return test_client.put("/api/organization/settings", json={"config": {key: {"value": value}}},
                               headers=_h(org.token, org.org_id))

    for value, stored in ((7, 7), ("12", 12), ("", 0), (None, 0), (0, 0), (5.0, 5)):
        r = put(value)
        assert r.status_code == 200, (value, r.text)
        assert r.json()["config"][key]["value"] == stored
    for bad in (-1, "abc", 2.5, True, 10_000_001):
        assert put(bad).status_code == 400, bad


@pytest.mark.e2e
def test_a_member_cannot_change_the_limits(test_client, org, member):
    r = test_client.put("/api/organization/settings",
                        json={"config": {"prompt_rate_limit_per_minute": {"value": 1000}}},
                        headers=_h(member.token, member.org_id))
    assert r.status_code == 403


# ── enforcement in the report chat ──────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("limit", [1, 3])
def test_each_user_has_their_own_budget_across_json_stream_and_queue(
    test_client, org, member, create_report, agent_succeeds, limit,
):
    _set_limits(test_client, org, prompt_rate_limit_per_minute=limit)
    report_id = _report(create_report, org)

    modes = ["json", "stream", "queue"]
    for i in range(limit):
        r = _send(test_client, org, report_id, mode=modes[i % 3])
        assert r.status_code == 200, r.text
    accepted = _user_prompts(report_id)
    assert accepted == limit

    # Over the limit on every path; nothing of the refused prompts is stored.
    for mode in modes:
        _assert_refused(_send(test_client, org, report_id, mode=mode), window="minute", limit=limit)
    assert _user_prompts(report_id) == accepted
    # Refused attempts consumed nothing.
    assert _events(org.org_id, org.user_id) == limit

    # Another user of the same organization is unaffected.
    member_report = _report(create_report, member)
    for _ in range(limit):
        assert _send(test_client, member, member_report).status_code == 200
    _assert_refused(_send(test_client, member, member_report), window="minute", limit=limit)


@pytest.mark.e2e
def test_the_tightest_exceeded_window_is_reported(test_client, org, create_report, agent_succeeds):
    _set_limits(test_client, org, prompt_rate_limit_per_minute=10, prompt_rate_limit_per_hour=5,
                prompt_rate_limit_per_day=2)
    report_id = _report(create_report, org)
    for _ in range(2):
        assert _send(test_client, org, report_id).status_code == 200
    _assert_refused(_send(test_client, org, report_id), window="day", limit=2)

    # Raising the limit takes effect on the next prompt.
    _set_limits(test_client, org, prompt_rate_limit_per_day=0)
    for _ in range(3):
        assert _send(test_client, org, report_id).status_code == 200
    _assert_refused(_send(test_client, org, report_id), window="hour", limit=5)


@pytest.mark.e2e
def test_a_steer_that_becomes_a_new_prompt_counts(test_client, org, create_report, agent_succeeds):
    """Steering a run that already finished starts a new turn: a prompt."""
    _set_limits(test_client, org, prompt_rate_limit_per_minute=1)
    report_id = _report(create_report, org)
    # Not in the background: the run has finished when this returns.
    first = test_client.post(f"/api/reports/{report_id}/completions",
                             json={"prompt": {"content": "first", "mentions": [{}]}},
                             headers=_h(org.token, org.org_id))
    assert first.status_code == 200, first.text
    system_id = next(c["id"] for c in first.json()["completions"] if c["role"] == "system")
    r = test_client.post(f"/api/completions/{system_id}/steer", json={"content": "one more thing"},
                         headers=_h(org.token, org.org_id))
    _assert_refused(r, window="minute", limit=1)


@pytest.mark.e2e
@pytest.mark.per_request_loop  # requests from several threads at once
def test_concurrent_prompts_never_exceed_the_limit(test_client, org, create_report, agent_succeeds):
    limit = 3
    _set_limits(test_client, org, prompt_rate_limit_per_minute=limit)
    reports = [_report(create_report, org) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda rid: _send(test_client, org, rid).status_code, reports))
    assert sorted(codes) == [200] * limit + [429] * (len(reports) - limit), codes
    assert sum(_user_prompts(r) for r in reports) == limit
    assert _events(org.org_id, org.user_id) == limit


# ── what does not count ─────────────────────────────────────────────────────

def _load(org, user_id):
    async def go(db):
        o = (await db.execute(select(Organization).where(Organization.id == org.org_id))).unique().scalar_one()
        u = await db.get(User, user_id)
        return o, u
    return go


@pytest.mark.e2e
@pytest.mark.parametrize("kind", ["scheduled", "trigger_source", "not_a_user_prompt"])
def test_runs_that_are_not_a_persons_prompt_are_never_limited(
    test_client, org, create_report, create_scheduled_prompt, agent_succeeds, kind,
):
    from app.schemas.completion_v2_schema import CompletionCreate, PromptSchema
    from app.services.completion_service import CompletionService
    from app.services.scheduled_prompt_service import ScheduledPromptService

    _set_limits(test_client, org, prompt_rate_limit_per_minute=1)
    report_id = _report(create_report, org)
    assert _send(test_client, org, report_id).status_code == 200
    _assert_refused(_send(test_client, org, report_id), window="minute", limit=1)
    before = _user_prompts(report_id)

    if kind == "scheduled":
        sp = create_scheduled_prompt(report_id, user_token=org.token, org_id=org.org_id)
        _run(ScheduledPromptService().scheduled_run_prompt(str(sp["id"]), force=True))
    else:
        async def go():
            async with async_session_maker() as db:
                o, u = await _load(org, org.user_id)(db)
                extra = ({"trigger_source": "checkin"} if kind == "trigger_source"
                         else {"count_as_user_prompt": False})
                await CompletionService().create_completion(
                    db, report_id, CompletionCreate(prompt=PromptSchema(content="machine turn")),
                    u, o, background=False, **extra)
        _run(go())

    assert _user_prompts(report_id) == before + 1
    assert _events(org.org_id, org.user_id) == 1  # still only the person's own prompt


@pytest.mark.e2e
def test_running_a_saved_prompt_counts_and_a_refusal_leaves_no_report(test_client, org, agent_succeeds):
    from app.models.report import Report

    def reports_of_user():
        async def go():
            async with async_session_maker() as db:
                return int((await db.execute(select(func.count()).select_from(Report).where(
                    Report.user_id == org.user_id))).scalar_one())
        return _run(go())

    r = test_client.post("/api/prompts", json={"text": "how many tracks?", "scope": "private"},
                         headers=_h(org.token, org.org_id))
    assert r.status_code == 200, r.text
    prompt_id = r.json()["id"]
    _set_limits(test_client, org, prompt_rate_limit_per_minute=1)

    assert test_client.post(f"/api/prompts/{prompt_id}/run", json={},
                            headers=_h(org.token, org.org_id)).status_code == 200
    before = reports_of_user()
    _assert_refused(test_client.post(f"/api/prompts/{prompt_id}/run", json={},
                                     headers=_h(org.token, org.org_id)), window="minute", limit=1)
    assert reports_of_user() == before
    assert _events(org.org_id, org.user_id) == 1


# ── MCP ─────────────────────────────────────────────────────────────────────

def _mcp(test_client, api_key, name, arguments):
    r = test_client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": name, "arguments": arguments}},
                         headers={"X-API-Key": api_key})
    assert r.status_code == 200, r.text
    return r.json()["result"]


@pytest.mark.e2e
def test_mcp_tools_that_run_the_agent_count_and_others_do_not(
    test_client, org, create_report, create_api_key, enable_mcp, agent_succeeds,
):
    enable_mcp(org.token, org.org_id)
    api_key = create_api_key(user_token=org.token, org_id=org.org_id)["key"]
    _set_limits(test_client, org, prompt_rate_limit_per_minute=1)
    report_id = _report(create_report, org)

    # Counted when the call is accepted, whatever the tool then does (this one
    # fails fast on an unknown report, without reaching an LLM).
    first = _mcp(test_client, api_key, "create_data", {"report_id": str(uuid.uuid4()), "prompt": "revenue"})
    assert "prompt.rate_limited" not in json.dumps(first)
    assert _events(org.org_id, org.user_id) == 1

    refused = _mcp(test_client, api_key, "create_data", {"report_id": report_id, "prompt": "again"})
    assert refused["isError"] is True
    assert refused["_meta"]["error_code"] == "prompt.rate_limited"
    assert refused["_meta"]["window"] == "minute" and refused["_meta"]["limit"] == 1
    for tool in ("inspect_data", "create_artifact", "edit_artifact"):
        r = _mcp(test_client, api_key, tool, {"report_id": report_id, "prompt": "x"})
        assert r.get("_meta", {}).get("error_code") == "prompt.rate_limited", tool

    # Reading context is not a prompt.
    ctx = _mcp(test_client, api_key, "get_context", {"report_id": report_id})
    assert ctx.get("_meta", {}).get("error_code") != "prompt.rate_limited"
    # The same budget as the chat.
    _assert_refused(_send(test_client, org, report_id), window="minute", limit=1)
    assert _events(org.org_id, org.user_id) == 1


# ── chat platforms (Slack / Teams / WhatsApp / email) ───────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("platform,channel_type,expect_channel", [
    ("slack", "im", None), ("slack", "channel", "C123"), ("teams", "personal", "C123"),
])
def test_a_chat_platform_message_over_the_limit_gets_a_reply_and_no_report(
    test_client, org, create_report, agent_succeeds, platform, channel_type, expect_channel,
):
    from app.services.external_platform_manager import ExternalPlatformManager

    _set_limits(test_client, org, prompt_rate_limit_per_hour=1)
    assert _send(test_client, org, _report(create_report, org)).status_code == 200

    adapter = SimpleNamespace(add_reaction=AsyncMock(), send_dm_in_thread=AsyncMock())

    async def go():
        async with async_session_maker() as db:
            o, u = await _load(org, org.user_id)(db)
            m = ExternalPlatformManager()
            m.mapping_service.get_user_by_id = AsyncMock(return_value=u)
            m.organization_service.get_organization = AsyncMock(return_value=o)
            m.completion_service.create_completion = AsyncMock()
            mapping = SimpleNamespace(app_user_id=u.id, organization_id=o.id, external_user_id="EXT1",
                                      platform_type=platform, platform_id=None)
            data = {"platform_type": platform, "message_text": "show me sales", "thread_ts": "t1",
                    "message_ts": "t1", "channel_id": "C123", "channel_type": channel_type,
                    "is_thread_reply": False}
            with patch.object(m, "_get_or_create_conversation_report", new=AsyncMock()) as make_report:
                res = await m._process_verified_message(db, adapter, data, mapping)
            return res, make_report, m.completion_service.create_completion
    res, make_report, create = _run(go())

    assert res["action"] == "rate_limited" and res["success"] is False
    assert res["retry_after"] >= 1
    make_report.assert_not_called()
    create.assert_not_called()
    adapter.send_dm_in_thread.assert_awaited_once()
    args, kwargs = adapter.send_dm_in_thread.call_args
    assert args[0] == "EXT1" and args[2] == "t1"
    assert kwargs["channel_id"] == expect_channel
    assert "1 prompt in the last hour" in args[1]


# ── webhooks ────────────────────────────────────────────────────────────────

@pytest.fixture
def hook(test_client, org, create_report, monkeypatch):
    async def _noop(self, *a, **k):
        return None
    monkeypatch.setattr(WebhookService, "process_delivery", _noop)
    report_id = _report(create_report, org)
    r = test_client.post(f"/api/reports/{report_id}/webhooks", json={"name": "rl", "auth_mode": "url_token"},
                         headers=_h(org.token, org.org_id))
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.mark.e2e
@pytest.mark.parametrize("per_min,per_hour,accepted,window", [
    (2, 0, 2, "minute"),     # the existing per-minute limit, now shared by every worker
    (0, 3, 3, "hour"),       # new: per hour, no per-minute limit
    (5, 2, 2, "hour"),       # both: the tighter one wins
])
def test_webhook_deliveries_are_limited_per_minute_and_per_hour(
    test_client, org, hook, per_min, per_hour, accepted, window,
):
    _set_limits(test_client, org, webhook_rate_limit_per_min=per_min, webhook_rate_limit_per_hour=per_hour)
    codes = [test_client.post(f"/webhooks/{hook}", json={"type": "x"}).status_code for _ in range(accepted + 2)]
    assert codes == [200] * accepted + [429, 429], codes
    r = test_client.post(f"/webhooks/{hook}", json={"type": "x"})
    assert r.status_code == 429
    assert r.json()["window"] == window and int(r.headers["Retry-After"]) >= 1
    assert _events(org.org_id, org.org_id, scope="webhook") == accepted


@pytest.mark.e2e
def test_webhook_limits_off_accept_everything(test_client, org, hook):
    _set_limits(test_client, org, webhook_rate_limit_per_min=0, webhook_rate_limit_per_hour=0)
    assert all(test_client.post(f"/webhooks/{hook}", json={"type": "x"}).status_code == 200 for _ in range(70))
    assert _events(org.org_id, org.org_id, scope="webhook") == 0


# ── the limiter itself: sliding windows, retry-after, pruning ───────────────

@pytest.mark.e2e
@pytest.mark.parametrize("window,seconds", [("minute", 60), ("hour", 3600), ("day", 86400)])
def test_windows_slide_and_retry_after_is_when_a_slot_opens(window, seconds):
    org_id, subject = str(uuid.uuid4()), str(uuid.uuid4())
    t0 = datetime(2026, 1, 1, 12, 0, 0)
    limits = {window: 3}

    async def at(offset):
        async with async_session_maker() as db:
            await consume(db, scope="prompt", organization_id=org_id, subject_id=subject,
                          limits=limits, now=t0 + timedelta(seconds=offset))
            await db.commit()

    async def scenario():
        step = seconds / 10
        for k in range(3):                      # three prompts at 0, step, 2*step
            await at(k * step)
        with pytest.raises(RateLimitExceeded) as e:
            await at(5 * step)
        # The oldest (at 0) leaves the window at `seconds`.
        assert e.value.window == window and e.value.limit == 3
        assert e.value.retry_after == int(seconds - 5 * step)
        with pytest.raises(RateLimitExceeded):
            await at(seconds - 0.5)             # still inside
        await at(seconds + 0.5)                 # the first one aged out
        with pytest.raises(RateLimitExceeded) as e:
            await at(seconds + 1)
        # In the window now: step, 2*step, seconds+0.5; the oldest (step)
        # leaves at step + seconds, i.e. step - 1 seconds from now.
        assert e.value.retry_after == math.ceil(step - 1)
    _run(scenario())


@pytest.mark.e2e
def test_pruning_deletes_only_events_older_than_every_window():
    org_id, subject = str(uuid.uuid4()), str(uuid.uuid4())
    now = datetime.utcnow()

    async def go():
        async with async_session_maker() as db:
            for age in (timedelta(days=3), timedelta(days=2, minutes=1), timedelta(hours=23), timedelta(0)):
                db.add(RateLimitEvent(scope="prompt", organization_id=org_id, subject_id=subject,
                                      occurred_at=now - age))
            await db.commit()
        deleted = await rate_limit_service.prune_rate_limit_events(now=now)
        async with async_session_maker() as db:
            left = (await db.execute(select(func.count()).select_from(RateLimitEvent).where(
                RateLimitEvent.subject_id == subject))).scalar_one()
        return deleted, left
    deleted, left = _run(go())
    assert deleted >= 2
    assert left == 2
