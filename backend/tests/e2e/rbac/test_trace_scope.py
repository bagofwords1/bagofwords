"""The trace says which agents a run was on, and which it worked with.

  * Focus is kept per run: what it started on and what it ended on, by name.
    The report holds only the latest focus, so the next question overwrote it.
  * A saved query counts as using its agents, however it was read: the
    describe_entity tool, or load_entity in create_data's code.
  * The context snapshot lists the agents the model could choose from.

Real: routes, the agent loop, the tools, the runner, DB. Scripted: the LLM.
"""
import uuid
from types import SimpleNamespace

import pytest

from tests.e2e.test_forced_build_turn import _Provider
from tests.fixtures.http import auth_headers

pytestmark = pytest.mark.e2e

CODE = "def generate_df(ds_clients, excel_files):\n    import pandas as pd\n    return pd.DataFrame({'fuel': [120, 340]})"
REUSE = ("def generate_df(ds_clients, excel_files, load_entity):\n"
         "    return load_entity('%s')")


@pytest.fixture
def chat(test_client, bootstrap_admin, invite_user_to_org, grant_resource, sqlite_data_source, bulk_update_tables,
         create_llm_provider_and_models, monkeypatch):
    """Folder Ops holds Ferries and Cargo; Depot stands outside. Ferries and
    Depot each have a saved query. Auto search finds all three."""
    from app.ai.llm.llm import LLM

    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    provider, coder = _Provider(), {"code": CODE}

    async def _stream(self, prompt, **kwargs):
        yield "ok"

    planner = provider.stream()

    async def _stream_v2(self, *, messages, tools=None, **kwargs):
        from app.ai.llm.types import MessageStopEvent, TextDeltaEvent
        if not tools and "generate_df" in str(messages) + str(kwargs.get("system")):  # create_data's coder
            yield TextDeltaEvent(text=f"```python\n{coder['code']}\n```")
            yield MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")
            return
        async for event in planner(self, messages=messages, tools=tools, **kwargs):
            yield event

    monkeypatch.setattr(LLM, "inference_stream_v2", _stream_v2)
    monkeypatch.setattr(LLM, "inference_stream", _stream)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "[]")

    admin = bootstrap_admin("trace")
    token, org_id = admin["token"], admin["org_id"]
    create_llm_provider_and_models(user_token=token, org_id=org_id)

    def api(method, path, body=None, actor=admin, status=200, **kw):
        r = test_client.request(method, "/api/" + path, json=body, headers=auth_headers(actor["token"], org_id), **kw)
        assert r.status_code == status, (path, r.status_code, r.text)
        return r.json()

    tag = uuid.uuid4().hex[:5]
    folder = api("POST", "folders", {"name": f"Ops{tag}"})["id"]
    agents, names = {}, {}
    for key in ("Ferries", "Cargo", "Depot"):
        names[key] = f"{key}{tag}"
        ds = sqlite_data_source(name=names[key], user_token=token, org_id=org_id)
        api("GET", f"data_sources/{ds['id']}/refresh_schema")  # PostgreSQL indexes a new agent in the background
        bulk_update_tables(data_source_id=ds["id"], action="activate", user_token=token, org_id=org_id)
        agents[key] = ds["id"]
        if key != "Depot":
            api("PUT", f"folders/items/agent/{ds['id']}/placement", {"parent_id": folder})
    entities = {key: api("POST", "entities/global", {
        "type": "model", "title": f"{key} spend {tag}", "slug": f"{key.lower()}-spend-{tag}", "code": CODE, "data": {},
        "status": "published", "data_source_ids": [agents[key]]}) for key in ("Ferries", "Depot")}
    for entity in entities.values():
        api("POST", f"entities/{entity['id']}/run", {})

    def report(**scope):
        return api("POST", "reports", {"title": "Chat", **scope})["id"]

    def runs():
        window = {"start": "2000-01-01T00:00:00Z", "end": "2100-01-01T00:00:00Z", "limit": 100}
        return {i["id"] for i in api("GET", "console/diagnosis/runs", params=window)["items"]}

    def ask(report_id, *steps):
        """One question whose model takes ``steps``; its trace as the admin reads it."""
        provider.script = [None] * len(provider.offered) + [("tool", n, a) for n, a in steps] + [("text", "Done.")]
        before = runs()
        api("POST", f"reports/{report_id}/completions", {"prompt": {"content": "Details please"}},
            params={"background": False})
        (run_id,) = runs() - before
        return api("GET", f"console/agent_executions/{run_id}")

    def label(listed):
        back = {v: k for k, v in names.items()}
        return None if listed is None else sorted(back.get(n, n) for n in listed)

    return SimpleNamespace(api=api, report=report, ask=ask, agents=agents, names=names, folder=folder, label=label,
                           entities=entities, coder=coder, admin=admin, org_id=org_id, tag=tag,
                           invite=lambda: invite_user_to_org(org_id=org_id, admin_token=token),
                           grant=lambda actor, key, perm: grant_resource(
                               resource_type="data_source", resource_id=agents[key], principal_type="user",
                               principal_id=actor["user_id"], permissions=[perm], user_token=token, org_id=org_id))


def _focus(chat, *keys, mode="replace"):
    return ("set_report_agents", {"agent_ids": [chat.agents[k] for k in keys], "mode": mode})


@pytest.mark.parametrize("scope", ["folder", "auto", "manual"])
def test_each_run_keeps_the_focus_it_started_and_ended_on(chat, scope):
    rid = chat.report(**{"folder": {"agent_folder_id": chat.folder}, "auto": {},
                         "manual": {"data_sources": [chat.agents["Ferries"], chat.agents["Cargo"]]}}[scope])
    first = chat.ask(rid, _focus(chat, "Ferries"))
    second = chat.ask(rid, _focus(chat, "Cargo"))
    third = chat.ask(rid)
    seen = [(chat.label(t["focus_start"]), chat.label(t["focus_end"])) for t in (first, second, third)]
    assert seen == [([], ["Ferries"]), (["Ferries"], ["Cargo"]), (["Cargo"], ["Cargo"])]
    assert bool(second["folder_names"]) == (scope == "folder")
    # Being focused is not being used: no run read any data.
    assert [t["used_agents"] for t in (first, second, third)] == [[], [], []]
    # The step that switched names what it dropped.
    (switch,) = [b["tool_execution"] for b in second["completion_blocks"] if b.get("tool_execution")]
    assert f"Dropped {chat.names['Ferries']} from the focus" in switch["result_json"]["message"]


def test_the_context_lists_the_agents_the_model_could_choose_from(chat):
    trace = chat.ask(chat.report(agent_folder_id=chat.folder), _focus(chat, "Cargo"))
    listed = trace["head_context_snapshot"]["context_view_json"]["agents_available"]
    assert listed["total"] == 2
    assert {chat.label([a["name"]])[0]: a["loaded"] for a in listed["agents"]} in (
        {"Cargo": False, "Ferries": False}, {"Cargo": True, "Ferries": False})


@pytest.mark.parametrize("read", ["describe_entity", "load_entity"])
@pytest.mark.parametrize("scope", ["folder", "auto"])
def test_a_saved_query_credits_its_agent(chat, scope, read):
    rid = chat.report(**({"agent_folder_id": chat.folder} if scope == "folder" else {}))
    if read == "describe_entity":
        step = ("describe_entity", {"name_or_id": chat.entities["Ferries"]["id"]})
    else:
        chat.coder["code"] = REUSE % chat.entities["Ferries"]["id"]
        step = ("create_data", {"title": "Fuel", "user_prompt": "fuel", "interpreted_prompt": "fuel",
                                "visualization_type": "table",
                                "tables_by_source": [{"data_source_id": chat.agents["Cargo"], "tables": ["Album"]}]})
    trace = chat.ask(rid, step)
    (call,) = [b["tool_execution"] for b in trace["completion_blocks"] if b.get("tool_execution")]
    assert call["result_json"]["success"] is True, str(call["result_json"])[:900]
    # create_data has to name a table: Cargo's. Only the saved query is Ferries'.
    used = ["Ferries"] if read == "describe_entity" else ["Cargo", "Ferries"]
    assert chat.label(trace["used_agents"]) == used
    assert chat.label(a["name"] for a in trace["agents"]) == used


def test_a_failed_read_credits_no_agent(chat):
    chat.api("PUT", f"entities/{chat.entities['Ferries']['id']}", {
        "code": "def generate_df(ds_clients, excel_files):\n    raise ValueError('no such table')"})
    trace = chat.ask(chat.report(agent_folder_id=chat.folder),
                     ("describe_entity", {"name_or_id": chat.entities["Ferries"]["id"], "should_rerun": True}))
    assert trace["used_agents"] == []


def test_a_saved_query_of_an_agent_outside_the_run_is_credited_and_guarded(chat):
    """Its rows are in the run, so the run is shown only to someone who may
    see that agent's runs as well."""
    chat_manager = chat.invite()
    for key in ("Ferries", "Cargo"):
        chat.grant(chat_manager, key, "manage")
    chat.api("PUT", f"folders/{chat.folder}/share",
             {"principal_type": "user", "principal_id": chat_manager["user_id"], "role": "Viewer"})
    inside = chat.ask(chat.report(data_sources=[chat.agents["Ferries"], chat.agents["Cargo"]]),
                      ("describe_entity", {"name_or_id": chat.entities["Ferries"]["id"]}))
    outside = chat.ask(chat.report(data_sources=[chat.agents["Ferries"], chat.agents["Cargo"]]),
                       ("describe_entity", {"name_or_id": chat.entities["Depot"]["id"]}))
    assert chat.label(inside["used_agents"]) == ["Ferries"]
    assert chat.label(outside["used_agents"]) == ["Depot"]
    chat.api("GET", f"console/agent_executions/{inside['agent_execution']['id']}", actor=chat_manager)
    chat.api("GET", f"console/agent_executions/{outside['agent_execution']['id']}", actor=chat_manager, status=403)


def test_a_run_from_before_focus_was_kept_says_so(chat, seed_agent_executions):
    from datetime import datetime

    rid = chat.report(agent_folder_id=chat.folder)
    (run_id,) = seed_agent_executions(chat.org_id, rid, [{
        "user_id": chat.admin["user_id"], "prompt": "old", "created_at": datetime.utcnow(), "decisions": []}])[:1]
    trace = chat.api("GET", f"console/agent_executions/{run_id if isinstance(run_id, str) else run_id['id']}")
    assert trace["focus_start"] is None and trace["focus_end"] is None
