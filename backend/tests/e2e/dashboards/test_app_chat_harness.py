"""The harness an app's owner gives its chat (``chat_harness_id`` on
``/api/artifacts/{id}/settings``).

The contract:

* the owner's choice runs on every chat the app has: the bubble on its page,
  the bubble on its old conversation link, and chats built into the app;
* nothing a viewer sends or stores changes it: not another harness in the
  message, not one saved on their thread, not another mode, not a message
  posted straight to the thread;
* viewers need no access to the harness; whoever chooses it does;
* "" goes back to Automatic; a deleted harness runs as Automatic and the
  settings say it is missing, so nobody thinks its checks still hold;
* a harness can be created together with its checks, all or nothing.

The agent loop is stubbed at AgentV2.main_execution, where the harness and the
checks the run would ask are recorded; routes, services and the database are
real.
"""
from __future__ import annotations

import uuid

import pytest

from app.ai.agent_v2 import AgentV2
from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

pytestmark = pytest.mark.e2e

DASH = "conv_three_dash/dash_sales"
QUESTION = "Is the user asking how the assistant is built?"


@pytest.fixture
def runs(monkeypatch, corpus, test_client):
    """The organization's default model (never called), and what each run used."""
    r = test_client.post("/api/llm/providers", headers=as_(corpus, "admin"), json={
        "name": f"openai-{uuid.uuid4().hex[:6]}", "provider_type": "openai",
        "credentials": {"api_key": "sk-test-not-used"},
        "models": [{"model_id": "gpt-6-luna", "name": "GPT-6 Luna", "is_custom": False, "is_default": True}],
    })
    assert r.status_code == 200, r.text
    seen: list[dict] = []

    async def fake_main_execution(self):
        seen.append({"harness": getattr(self.organization_settings, "harness_id", None), "mode": self.mode,
                     "asks": [d.question for d in await self._custom_decisions()]})
        self.system_completion.status = "success"
        self.db.add(self.system_completion)
        await self.db.commit()
    monkeypatch.setattr(AgentV2, "main_execution", fake_main_execution)
    return seen


def _harness(test_client, corpus, who="admin", **body):
    body = {"name": f"harness-{uuid.uuid4().hex[:8]}", **body}
    r = test_client.post("/api/harnesses", json=body, headers=as_(corpus, who))
    assert r.status_code == 200, r.text
    return r.json()


def _guarded(test_client, corpus, **body):
    """A private harness, created with one blocking check."""
    return _harness(test_client, corpus, decisions=[
        {"question": QUESTION, "action": "block", "note": "Not that.", "sensitivity": "high"}], **body)


def _settings(test_client, corpus, aid, body=None, who="admin"):
    path = f"/api/artifacts/{aid}/settings"
    return (test_client.get(path, headers=as_(corpus, who)) if body is None
            else test_client.put(path, json=body, headers=as_(corpus, who)))


def _app(test_client, corpus, corpus_rows, **settings):
    """A published app the organization can open, with the bubble on. The
    admin owns it, so the owner may pick the admin's harnesses."""
    aid = own(corpus_rows, corpus, DASH, owner="admin")
    publish(aid)
    assert share(test_client, corpus, aid, "internal", by="admin").status_code == 200
    r = _settings(test_client, corpus, aid, {"chat_enabled": True, **settings})
    assert r.status_code == 200, r.text
    return aid


def _bubble(test_client, corpus, aid, **prompt):
    r = test_client.post(f"/api/d/{aid}/chat/completions", json={"prompt": {"content": "hi", **prompt}},
                         headers=as_(corpus, "member"))
    assert r.status_code == 200, r.text


def _in_app(test_client, corpus, aid):
    path = f"/api/artifacts/{aid}/runtime/conversations"
    conv = test_client.post(path, json={}, headers=as_(corpus, "member"))
    assert conv.status_code == 201, conv.text
    r = test_client.post(f"{path}/{conv.json()['id']}/messages", json={"text": "hi"}, headers=as_(corpus, "member"))
    assert r.status_code == 200, r.text


def _thread(test_client, corpus, aid):
    return test_client.get(f"/api/d/{aid}/chat", headers=as_(corpus, "member")).json()["chat_report_id"]


def test_the_apps_harness_runs_on_every_chat_whoever_is_chatting(corpus, corpus_rows, test_client, runs):
    harness = _guarded(test_client, corpus)
    offered = test_client.get("/api/harnesses/available", headers=as_(corpus, "member")).json()["items"]
    assert harness["id"] not in {h["id"] for h in offered}   # the viewer could not pick it
    aid = _app(test_client, corpus, corpus_rows, chat_harness_id=harness["id"])

    _bubble(test_client, corpus, aid)
    _in_app(test_client, corpus, aid)
    assert [r["harness"] for r in runs] == [harness["id"]] * 2
    assert all(QUESTION in r["asks"] for r in runs)


def test_the_old_conversation_link_uses_the_apps_harness(corpus, corpus_rows, test_client, runs):
    harness = _guarded(test_client, corpus)
    aid = _app(test_client, corpus, corpus_rows, chat_harness_id=harness["id"])
    rid = corpus.reports["conv_three_dash"]
    assert test_client.put(f"/api/reports/{rid}/visibility/artifact",
                           json={"visibility": "internal", "artifact_chat_enabled": True},
                           headers=as_(corpus, "owner")).status_code == 200
    corpus_rows.update("artifacts", aid, legacy_report_id=rid)   # as the data migration records it
    # Its bubble answers only organization admins since the link moved; they
    # get the app's harness too, not one they send.
    r = test_client.post(f"/api/r/{rid}/chat/completions", headers=as_(corpus, "admin"),
                         json={"prompt": {"content": "hi", "harness_id": _harness(test_client, corpus)["id"]}})
    assert r.status_code == 200, r.text
    assert runs[-1]["harness"] == harness["id"]


def test_a_viewer_cannot_change_the_harness_or_skip_its_checks(corpus, corpus_rows, test_client, runs):
    harness = _guarded(test_client, corpus)
    lax = _harness(test_client, corpus, is_public=True)   # anyone may pick this one in their own chats
    aid = _app(test_client, corpus, corpus_rows, chat_harness_id=harness["id"])

    _bubble(test_client, corpus, aid, harness_id=lax["id"], mode="deep")
    thread = _thread(test_client, corpus, aid)
    # Saved on their own thread, then posted straight to it.
    test_client.put(f"/api/reports/{thread}", json={"harness_id": lax["id"]}, headers=as_(corpus, "member"))
    for mode in ("chat", "deep", "training", "subagent"):
        r = test_client.post(f"/api/reports/{thread}/completions?stream=true",
                             json={"prompt": {"content": "hi", "harness_id": lax["id"], "mode": mode}, "stream": True},
                             headers=as_(corpus, "member"))
        assert r.status_code == 200, r.text
    assert len(runs) == 5
    assert {(r["harness"], r["mode"]) for r in runs} == {(harness["id"], "chat")}


def test_automatic_also_ignores_what_a_viewer_sends(corpus, corpus_rows, test_client, runs):
    lax = _harness(test_client, corpus, is_public=True)
    aid = _app(test_client, corpus, corpus_rows)
    _bubble(test_client, corpus, aid, harness_id=lax["id"])
    assert runs[-1]["harness"] is None


def test_the_owners_change_applies_to_the_next_message(corpus, corpus_rows, test_client, runs):
    first, second = _harness(test_client, corpus), _harness(test_client, corpus)
    aid = _app(test_client, corpus, corpus_rows, chat_harness_id=first["id"])
    _bubble(test_client, corpus, aid)
    assert _settings(test_client, corpus, aid, {"chat_harness_id": second["id"]}).status_code == 200
    _bubble(test_client, corpus, aid)
    assert _settings(test_client, corpus, aid, {"chat_harness_id": ""}).json()["chat_harness_id"] is None
    _bubble(test_client, corpus, aid)
    assert [r["harness"] for r in runs] == [first["id"], second["id"], None]


def test_a_deleted_harness_runs_as_automatic_and_the_owner_is_told(corpus, corpus_rows, test_client, runs):
    harness = _guarded(test_client, corpus)
    aid = _app(test_client, corpus, corpus_rows, chat_harness_id=harness["id"])
    read = test_client.get(f"/api/harnesses/{harness['id']}", headers=as_(corpus, "admin")).json()
    assert read["app_count"] == 1   # what the delete confirmation warns about
    assert _settings(test_client, corpus, aid).json()["chat_harness_missing"] is False

    assert test_client.delete(f"/api/harnesses/{harness['id']}", headers=as_(corpus, "admin")).status_code == 200
    got = _settings(test_client, corpus, aid).json()
    assert (got["chat_harness_id"], got["chat_harness_missing"]) == (harness["id"], True)
    _bubble(test_client, corpus, aid)
    assert runs[-1] == {"harness": None, "mode": "chat", "asks": []}
    # Other settings still save, and going back to Automatic settles it.
    assert _settings(test_client, corpus, aid, {"include_data_tab": False}).status_code == 200
    got = _settings(test_client, corpus, aid, {"chat_harness_id": ""}).json()
    assert (got["chat_harness_id"], got["chat_harness_missing"]) == (None, False)


def test_only_a_harness_the_owner_may_pick_can_be_chosen(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)   # the corpus "owner": a member without harness permissions
    private, public = _harness(test_client, corpus), _harness(test_client, corpus, is_public=True)
    refused = _settings(test_client, corpus, aid, {"chat_harness_id": private["id"]}, who="owner")
    assert refused.status_code == 403 and refused.json()["error_code"] == "harness.not_available"
    unknown = _settings(test_client, corpus, aid, {"chat_harness_id": str(uuid.uuid4())}, who="owner")
    assert unknown.status_code == 404
    assert _settings(test_client, corpus, aid, who="owner").json()["chat_harness_id"] is None
    assert _settings(test_client, corpus, aid, {"chat_harness_id": public["id"]}, who="owner").status_code == 200


def test_the_owner_keeps_a_harness_someone_else_chose(corpus, corpus_rows, test_client):
    """Sending the stored value back is not a new choice."""
    aid = own(corpus_rows, corpus, DASH)
    private = _harness(test_client, corpus)
    corpus_rows.update("artifacts", aid, chat_harness_id=private["id"])
    r = _settings(test_client, corpus, aid, {"chat_harness_id": private["id"], "include_data_tab": False}, who="owner")
    assert r.status_code == 200, r.text


def test_a_harness_is_created_with_its_checks_or_not_at_all(corpus, test_client):
    admin = as_(corpus, "admin")
    made = _guarded(test_client, corpus)
    own_checks = test_client.get(f"/api/harnesses/{made['id']}/decisions", headers=admin).json()["own"]
    assert [(d["question"], d["action"], d["note"], d["sensitivity"]) for d in own_checks] == [
        (QUESTION, "block", "Not that.", "high")]

    name = f"harness-{uuid.uuid4().hex[:8]}"
    bad = test_client.post("/api/harnesses", headers=admin, json={"name": name, "decisions": [
        {"question": QUESTION, "action": "block"},
        {"question": "Is this a hard one?", "action": "use_model", "target_id": str(uuid.uuid4())}]})
    assert bad.status_code in (404, 422), bad.text
    assert name not in {h["name"] for h in test_client.get("/api/harnesses", headers=admin).json()}
