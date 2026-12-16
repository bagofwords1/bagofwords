"""Citations in the completions API.

Contract:
  * an assistant completion lists the sources its answer's markers name, in
    ``citations``: numbered by first mention, with the ids as written, so a
    caller can find each marker in the text; ``content`` keeps the markers as
    written (the web report renders them itself); a marker that names nothing
    in the report is never listed. The JSON response of POST /completions and
    GET /completions carry the same list;
  * a streaming caller gets the same list in a ``completion.citations`` event,
    before ``completion.finished``; an answer that cites nothing sends none;
  * ``prompt.citations = false`` turns markers off for that request: the
    planner is not told the marker grammar, the answer comes back without a
    marker even if the model wrote one, nothing is listed and no event is sent.

The LLM boundary is stubbed; routes, services and the agent loop run real.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid

import pytest

pytestmark = pytest.mark.e2e

MARKER_RE = re.compile(r"\{\{\s*(?:cite|show)\s*:")


@pytest.fixture
def llm(monkeypatch):
    """The planner's model: answers with ``state["answer"]`` (``{viz}`` is
    replaced with the seeded visualization's id) and records each system
    prompt it was given."""
    from app.ai.llm.llm import LLM
    from app.ai.llm.types import MessageStopEvent, TextDeltaEvent, UsageEvent

    state = {"answer": "No sources here.", "systems": [], "viz": ""}

    async def scripted(self, *, model_id=None, messages, system=None, tools=None, **kwargs):
        state["systems"].append(system if isinstance(system, str) else json.dumps(system, default=str))
        text = state["answer"].replace("{viz}", state["viz"])
        for e in (TextDeltaEvent(text=text), MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn"),
                  UsageEvent(input_tokens=10, output_tokens=5)):
            yield e

    async def _stream(self, prompt, **kwargs):
        yield "ok"

    monkeypatch.setattr(LLM, "inference_stream_v2", scripted)
    monkeypatch.setattr(LLM, "inference_stream", _stream)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "[]")
    return state


@pytest.fixture
def env(test_client, create_user, login_user, whoami, create_llm_provider_and_models, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    create_llm_provider_and_models(user_token=token, org_id=org_id)
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _report(client, h) -> str:
    r = client.post("/api/reports", headers=h, json={"title": "citations", "files": [], "data_sources": []})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _seed_visualization(client, h, report_id: str, title: str) -> str:
    """A result the answer can cite. Queries have an API; visualizations come
    from the agent's create_data in production and have no create API, so the
    visualization row is written directly."""
    r = client.post("/api/queries", headers=h, json={"title": title, "report_id": report_id})
    assert r.status_code == 200, r.text
    query_id = r.json()["id"]

    async def _write():
        from app.dependencies import async_session_maker
        from app.models.visualization import Visualization

        async with async_session_maker() as db:
            viz = Visualization(title=title, status="success", report_id=report_id,
                                query_id=query_id, view={"type": "bar_chart"})
            db.add(viz)
            await db.commit()
            return str(viz.id)

    return asyncio.run(_write())


def _ask(client, h, report_id: str, prompt: dict, *, stream: bool = False):
    r = client.post(f"/api/reports/{report_id}/completions", headers=h, json={"prompt": prompt, "stream": stream})
    assert r.status_code == 200, r.text
    return r


def _assistant(body: dict) -> dict:
    systems = [c for c in body["completions"] if c.get("role") == "system"]
    assert systems, body
    return systems[-1]


def _text(completion: dict) -> str:
    return "\n".join(str(b.get("content") or "") for b in completion.get("completion_blocks") or [])


def _listed(client, h, report_id: str, completion_id: str) -> dict:
    r = client.get(f"/api/reports/{report_id}/completions", headers=h)
    assert r.status_code == 200, r.text
    return next(c for c in r.json()["completions"] if c["id"] == completion_id)


def _events(body: str) -> list[dict]:
    """``[{"event": name, **payload}]`` in stream order."""
    out = []
    for chunk in body.split("\n\n"):
        name = data = None
        for line in chunk.splitlines():
            if line.startswith("event: "):
                name = line[len("event: "):].strip()
            elif line.startswith("data: ") and line.strip() != "data: [DONE]":
                data = json.loads(line[len("data: "):])
        if name:
            out.append({"event": name, **(data or {})})
    return out


def _was_told_to_cite(llm_state) -> bool:
    return any("{{cite:" in (s or "") for s in llm_state["systems"])


def test_an_answer_lists_the_sources_its_markers_name(test_client, env, llm):
    report_id = _report(test_client, env)
    title = f"Revenue by month {uuid.uuid4().hex[:6]}"
    viz_id = _seed_visualization(test_client, env, report_id, title)
    llm["viz"] = viz_id[:8]
    llm["answer"] = (
        "Revenue grew 12% in 2024. {{cite:{viz}}}\n\n"
        "Orders doubled. {{cite:deadbeef}}\n\n"
        "Revenue again. {{cite:{viz}}}"
    )

    body = _ask(test_client, env, report_id, {"content": "How did revenue do?"}).json()
    assistant = _assistant(body)

    assert _was_told_to_cite(llm), "the API is a citing surface by default"
    assert assistant["citations"] == [{
        "number": 1,
        "type": "visualization",
        "id": viz_id,
        "title": title,
        "marker_ids": [viz_id[:8]],
        "pages": [],
        "shown": False,
    }], "the made-up marker is not listed; the repeated one is one source"
    # The text is returned as written: every listed id is a marker in it.
    text = _text(assistant)
    assert f"{{{{cite:{viz_id[:8]}}}}}" in text
    # User rows carry no citations.
    assert all(c.get("citations") is None for c in body["completions"] if c["role"] != "system")

    # The conversation listing returns the same sources.
    assert _listed(test_client, env, report_id, assistant["id"])["citations"] == assistant["citations"]


def test_an_answer_that_cites_nothing_lists_nothing(test_client, env, llm):
    report_id = _report(test_client, env)
    _seed_visualization(test_client, env, report_id, "Orders")
    llm["answer"] = "There were 42 orders."

    assistant = _assistant(_ask(test_client, env, report_id, {"content": "How many orders?"}).json())
    assert assistant["citations"] == []


def test_the_stream_sends_the_citations_before_it_finishes(test_client, env, llm):
    report_id = _report(test_client, env)
    viz_id = _seed_visualization(test_client, env, report_id, "Revenue")
    llm["viz"] = viz_id[:8]
    llm["answer"] = "Revenue grew 12%. {{cite:{viz}}}"

    events = _events(_ask(test_client, env, report_id, {"content": "How did revenue do?"}, stream=True).text)
    names = [e["event"] for e in events]

    assert "completion.citations" in names, names
    cited = next(e for e in events if e["event"] == "completion.citations")
    finished = [i for i, e in enumerate(events) if e["event"] == "completion.finished"]
    assert finished and names.index("completion.citations") < finished[0], names
    assert [(c["number"], c["id"]) for c in cited["data"]["citations"]] == [(1, viz_id)]

    # The same list the JSON listing returns for that completion.
    listed = _listed(test_client, env, report_id, cited["completion_id"])
    assert listed["citations"] == cited["data"]["citations"]


def test_a_stream_whose_answer_cites_nothing_sends_no_citations_event(test_client, env, llm):
    report_id = _report(test_client, env)
    llm["answer"] = "Nothing to cite."

    events = _events(_ask(test_client, env, report_id, {"content": "Hello there, how are you?"}, stream=True).text)
    names = [e["event"] for e in events]
    assert "completion.finished" in names
    assert "completion.citations" not in names


@pytest.mark.parametrize("stream", [False, True])
def test_a_request_can_turn_citations_off(test_client, env, llm, stream):
    report_id = _report(test_client, env)
    viz_id = _seed_visualization(test_client, env, report_id, "Revenue")
    llm["viz"] = viz_id[:8]
    # The model writes a marker anyway (say, copying an earlier answer).
    llm["answer"] = "Revenue grew 12%. {{cite:{viz}}}\n\n{{show:{viz}}}"

    r = _ask(test_client, env, report_id, {"content": "How did revenue do?", "citations": False}, stream=stream)

    assert llm["systems"], "the planner ran"
    assert not _was_told_to_cite(llm), "the planner must not be told the marker grammar"
    assert not any("{{show:" in (s or "") for s in llm["systems"])
    if stream:
        events = _events(r.text)
        assert "completion.citations" not in [e["event"] for e in events]
        completion_id = next(e for e in events if e["event"] == "completion.finished")["completion_id"]
    else:
        assistant = _assistant(r.json())
        assert assistant["citations"] == []
        assert "Revenue grew 12%." in _text(assistant)
        assert not MARKER_RE.search(_text(assistant)), _text(assistant)
        completion_id = assistant["id"]

    listed = _listed(test_client, env, report_id, completion_id)
    assert listed["citations"] == []
    assert "Revenue grew 12%." in _text(listed)
    assert not MARKER_RE.search(_text(listed)), _text(listed)


def test_turning_citations_off_applies_to_that_request_only(test_client, env, llm):
    report_id = _report(test_client, env)
    viz_id = _seed_visualization(test_client, env, report_id, "Revenue")
    llm["viz"] = viz_id[:8]
    llm["answer"] = "Revenue grew 12%. {{cite:{viz}}}"

    off = _assistant(_ask(test_client, env, report_id, {"content": "How did revenue do?", "citations": False}).json())
    llm["systems"].clear()
    on = _assistant(_ask(test_client, env, report_id, {"content": "And again, please?"}).json())

    assert off["citations"] == []
    assert _was_told_to_cite(llm)
    assert [c["id"] for c in on["citations"]] == [viz_id]
    # The earlier turn stays as it was.
    assert _listed(test_client, env, report_id, off["id"])["citations"] == []


def test_reconnecting_to_a_finished_answer_replays_its_citations(test_client, env, llm):
    """A client whose stream dropped re-attaches with the watch stream; it gets
    the citations event too, before completion.finished."""
    report_id = _report(test_client, env)
    viz_id = _seed_visualization(test_client, env, report_id, "Revenue")
    llm["viz"] = viz_id[:8]
    llm["answer"] = "Revenue grew 12%. {{cite:{viz}}}"
    assistant = _assistant(_ask(test_client, env, report_id, {"content": "How did revenue do?"}).json())

    r = test_client.get(f"/api/reports/{report_id}/completions/{assistant['id']}/stream", headers=env)
    assert r.status_code == 200, r.text
    events = _events(r.text)
    names = [e["event"] for e in events]
    assert names.count("completion.citations") == 1, names
    assert names.index("completion.citations") < names.index("completion.finished"), names
    cited = next(e for e in events if e["event"] == "completion.citations")
    assert cited["data"]["citations"] == assistant["citations"]


def test_reconnecting_to_an_answer_without_citations_sends_none(test_client, env, llm):
    report_id = _report(test_client, env)
    viz_id = _seed_visualization(test_client, env, report_id, "Revenue")
    llm["viz"] = viz_id[:8]
    llm["answer"] = "Revenue grew 12%. {{cite:{viz}}}"
    assistant = _assistant(_ask(
        test_client, env, report_id, {"content": "How did revenue do?", "citations": False},
    ).json())

    r = test_client.get(f"/api/reports/{report_id}/completions/{assistant['id']}/stream", headers=env)
    assert r.status_code == 200, r.text
    assert "completion.citations" not in [e["event"] for e in _events(r.text)]
