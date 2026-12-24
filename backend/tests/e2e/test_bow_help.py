"""Help about BOW itself: the ``bow_help`` tool and the prompt text with it.

Contract:
  * offered by default to a person in the BOW web app, in chat and training,
    and there only: not on another platform, in an embedded or dashboard chat,
    to an API key, or in a scheduled run;
  * the org setting ``enable_bow_help`` turns it off;
  * where it is off, it is neither in the tool list nor in the system prompt,
    and a call to it anyway does not run;
  * it answers from the shipped docs with a link, and tells the model, from the
    asker's real permissions, whether they are allowed to do what they ask
    about.

The LLM boundary is stubbed and every planner request recorded; routes,
services, the agent loop and persistence run real. The docs are a small fixture
(the real copy is downloaded by the image build).
"""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.e2e

FIXTURE = Path(__file__).parents[1] / "fixtures" / "bow_docs" / "docs.jsonl"
QUESTION = "How do I add a Snowflake connection?"


def _names(tools):
    return {getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else None) for t in tools or []}


def _results(messages):
    """Tool results the model was shown, as text."""
    out = []
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else getattr(m, "content", None)
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                out.append(json.dumps(block.get("content"), ensure_ascii=False))
    return "\n".join(out)


@pytest.fixture
def docs(monkeypatch):
    from app.ai import bow_docs
    monkeypatch.setattr(bow_docs, "SNAPSHOT", FIXTURE)
    bow_docs.load_index.cache_clear()
    yield
    bow_docs.load_index.cache_clear()


class Planner:
    def __init__(self):
        self.calls: list = []
        self.call: dict | None = None  # bow_help arguments for the first step

    @property
    def offered(self):
        assert self.calls, "the agent ran"
        in_tools = "bow_help" in self.calls[0]["tools"]
        assert in_tools is ("bow_help" in self.calls[0]["system"]), "the prompt and the tool list agree"
        return in_tools


@pytest.fixture
def llm(monkeypatch, docs):
    from app.ai.llm.llm import LLM
    from app.ai.llm.types import (
        MessageStopEvent, TextDeltaEvent, ToolUseCompleteEvent, ToolUseStartEvent, UsageEvent,
    )
    planner = Planner()

    async def stream(self, *, messages, system=None, tools=None, **kwargs):
        planner.calls.append({"tools": _names(tools), "system": system or "", "results": _results(messages)})
        reason = "end_turn"
        if planner.call is not None:
            args, planner.call = planner.call, None
            tool_id, reason = f"tu_{uuid.uuid4().hex[:8]}", "tool_use"
            yield ToolUseStartEvent(id=tool_id, name="bow_help")
            yield ToolUseCompleteEvent(id=tool_id, name="bow_help", input=args)
        else:
            yield TextDeltaEvent(text="Here is how it works.")
        yield MessageStopEvent(stop_reason=reason, raw_stop_reason=reason)
        yield UsageEvent(input_tokens=10, output_tokens=5)

    async def one_shot(self, prompt, **kwargs):
        yield "ok"

    monkeypatch.setattr(LLM, "inference_stream_v2", stream)
    monkeypatch.setattr(LLM, "inference_stream", one_shot)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "ok")
    return planner


@pytest.fixture
def org(test_client, create_user, login_user, whoami, create_llm_provider_and_models, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    create_llm_provider_and_models(user_token=token, org_id=org_id)
    return {"token": token, "id": org_id, "headers": _headers(token, org_id)}


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _report(client, headers):
    r = client.post("/api/reports", headers=headers, json={"title": "Help", "files": [], "data_sources": []})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _ask(client, headers, report_id=None, **prompt):
    report_id = report_id or _report(client, headers)
    r = client.post(
        f"/api/reports/{report_id}/completions", headers=headers, params={"background": False},
        json={"prompt": {"content": QUESTION, "mentions": [{}], **prompt}})
    assert r.status_code == 200, r.text
    return r.json()["completions"]


def _help_runs(completions):
    return [b["tool_execution"] for c in completions for b in (c.get("completion_blocks") or [])
            if (b.get("tool_execution") or {}).get("tool_name") == "bow_help"]


# ── where it is offered ─────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["chat", "training"])
def test_offered_in_the_web_app_by_default(test_client, org, llm, mode):
    _ask(test_client, org["headers"], mode=mode)
    assert llm.offered


@pytest.mark.parametrize("platform", ["slack", "teams", "whatsapp", "google_chat", "email", "excel", "a-new-channel"])
def test_not_offered_on_any_other_platform(test_client, org, llm, platform):
    _ask(test_client, org["headers"], platform=platform)
    assert not llm.offered


def test_not_offered_in_an_embedded_or_dashboard_chat(test_client, org, llm):
    from sqlalchemy import update
    from app.dependencies import async_session_maker
    from app.models.report import Report
    report_id = _report(test_client, org["headers"])

    # Only the app and dashboard chat services create this kind of report.
    async def mark():
        async with async_session_maker() as db:
            await db.execute(update(Report).where(Report.id == report_id).values(report_type="artifact_chat"))
            await db.commit()
    asyncio.run(mark())
    _ask(test_client, org["headers"], report_id)
    assert not llm.offered


def test_not_offered_to_an_api_key(test_client, org, llm, create_api_key):
    key = create_api_key(org["token"], org["id"])["key"]
    _ask(test_client, {"X-API-Key": key, "X-Organization-Id": str(org["id"])})
    assert not llm.offered


def test_not_offered_in_a_scheduled_run(test_client, org, llm):
    from app.services.scheduled_prompt_service import scheduled_prompt_service
    report_id = _report(test_client, org["headers"])
    r = test_client.post(f"/api/reports/{report_id}/scheduled-prompts", headers=org["headers"],
                         json={"prompt": {"content": QUESTION}, "cron_schedule": "30 16 14 * *"})
    assert r.status_code == 200, r.text
    with patch("app.services.scheduled_prompt_service.claim_scheduled_run", return_value=True):
        asyncio.run(scheduled_prompt_service.scheduled_run_prompt(r.json()["id"], force=True))
    assert not llm.offered


def test_the_org_setting_turns_it_off(test_client, org, llm, update_organization_settings):
    update_organization_settings({"enable_bow_help": {"value": False}}, user_token=org["token"], org_id=org["id"])
    llm.call = {"query": "snowflake connection"}
    completions = _ask(test_client, org["headers"])
    assert not llm.offered
    assert not [t for t in _help_runs(completions) if t["status"] == "success"], "a call anyway does not run"
    assert "docs.bow.ai" not in "".join(c["results"] for c in llm.calls)


def test_not_offered_without_the_docs(test_client, org, llm, monkeypatch, tmp_path):
    from app.ai import bow_docs
    monkeypatch.setattr(bow_docs, "SNAPSHOT", tmp_path / "missing.jsonl")
    _ask(test_client, org["headers"])
    assert not llm.offered


# ── what it returns ─────────────────────────────────────────────────────────

def test_answers_from_the_docs_with_a_link(test_client, org, llm):
    llm.call = {"query": "add snowflake connection"}
    run = _help_runs(_ask(test_client, org["headers"]))[0]
    top = run["result_json"]["items"][0]
    assert run["status"] == "success" and top["id"] == "data-sources/snowflake#add-the-connection"
    assert top["url"] in llm.calls[-1]["results"] and "choose Snowflake" in llm.calls[-1]["results"]


def test_nothing_found_lists_the_pages_instead(test_client, org, llm):
    llm.call = {"query": "teleporter"}
    run = _help_runs(_ask(test_client, org["headers"]))[0]
    assert run["result_json"]["items"] == []
    assert "guides/scheduled-tasks" in llm.calls[-1]["results"]


def test_reads_a_page_by_id_and_names_what_is_missing(test_client, org, llm):
    llm.call = {"read": ["data-sources/snowflake", "no/such-page"]}
    run = _help_runs(_ask(test_client, org["headers"]))[0]
    assert "Paste the private key" in run["result_json"]["items"][0]["text"]
    assert run["result_json"]["not_found"] == ["no/such-page"]


# ── what the asker is allowed to do ─────────────────────────────────────────

@pytest.fixture
def member(test_client, create_user, login_user, whoami, org):
    email = f"member_{uuid.uuid4().hex[:6]}@test.com"
    r = test_client.post(f"/api/organizations/{org['id']}/members", headers=org["headers"],
                         json={"organization_id": org["id"], "email": email, "role": "member"})
    assert r.status_code == 200, r.text
    create_user(email=email, password="test123")
    token = login_user(email=email, password="test123")
    return {"headers": _headers(token, org["id"]), "id": whoami(token)["id"]}


@pytest.mark.parametrize("action, member_may", [
    ("add_connections", False), ("manage_members", False), ("change_settings", False), ("everyday_work", True),
])
def test_says_whether_the_asker_is_allowed(test_client, org, member, llm, action, member_may):
    for headers, allowed in ((org["headers"], True), (member["headers"], member_may)):
        llm.call = {"query": "snowflake", "wants_to": action}
        _ask(test_client, headers)
        assert ("NOT ALLOWED" in llm.calls[-1]["results"]) is (not allowed)


def test_an_unknown_action_still_answers(test_client, org, llm):
    llm.call = {"query": "snowflake", "wants_to": "fly"}
    assert _help_runs(_ask(test_client, org["headers"]))[0]["status"] == "success"
