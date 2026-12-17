#!/usr/bin/env python3
"""Deterministic OpenAI-compatible stub LLM that drives the AppDynamics
connector through the real agent runtime when no funded LLM key is available.

One scripted turn about a Browser (EUM) app that `/rest/applications` does not
list (the mock controller's app 301): planner → `create_data` on the AppD
agent's `metric_data` table → codegen returns a `generate_df` that calls the
client's `execute_query` with the app's NUMERIC ID → final answer quoting the
observed rows. The agent id is read from the planner prompt (never guessed).

`GET /stats` reports whether the codegen prompt carried the connector's
Browser/Mobile guidance (so the prompt change is observed reaching the model).

Run:  cd backend && uv run python ../tools/agent/stub_llm_appdynamics_eum.py   (STUB_PORT, default 9099)
Register:  uv run python ../tools/agent/setup_stub_llm.py --stub-url http://127.0.0.1:9099/v1
Env: STUB_APP_ID (default 301), STUB_METRIC_PATH, STUB_DUMP=/dir (prompt dumps).
"""
import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
_seq = {"n": 0}
STATS = {"planner": 0, "codegen": 0, "codegen_saw_numeric_id_guidance": None}
APP_ID = int(os.environ.get("STUB_APP_ID", "301"))
METRIC_PATH = os.environ.get("STUB_METRIC_PATH", "End User Experience|App|End User Response Time (ms)")

CODE = '''def generate_df(ds_clients, excel_files):
    import json
    client = ds_clients[{name!r}]
    df = client.execute_query(json.dumps({{
        "table": "metric_data",
        "application": {app_id},
        "metric_path": {path!r},
        "duration_in_mins": 60,
        "rollup": True,
    }}))
    print("rows:", len(df))
    return df[["application_id", "metricName", "value", "min", "max", "sum", "count"]]
'''


def _text(body):
    parts = []
    for m in body.get("messages", []):
        c = m.get("content")
        parts.append(c if isinstance(c, str) else "\n".join(
            i.get("text", "") for i in (c or []) if isinstance(i, dict) and i.get("type") == "text"))
    return "\n".join(parts)


def _dump(kind, text):
    d = os.environ.get("STUB_DUMP")
    if d:
        os.makedirs(d, exist_ok=True)
        _seq["n"] += 1
        with open(os.path.join(d, f"{_seq['n']:02d}-{kind}.txt"), "w") as fh:
            fh.write(text)


def _appd_source(text):
    """(data_source_id, client name) of the AppDynamics agent, from the prompt."""
    for m in re.finditer(r"<data_source\b[^>]*>", text):
        tag = m.group(0)
        if 'type="appdynamics"' in tag or "appdynamics" in tag.lower():
            sid = re.search(r'\bid="([^"]+)"', tag)
            name = re.search(r'\bname="([^"]+)"', tag)
            if sid:
                return sid.group(1), (name.group(1) if name else None)
    return None, None


def _plan(text):
    tail = text[text.rfind("<user_prompt>"):] if "<user_prompt>" in text else text
    sid, _ = _appd_source(text)
    if not sid:
        return None, "I could not find the AppDynamics agent in this report's scope."
    failed = re.search(r'\{"summary": "Create data failed".*', tail)
    if failed:
        err = re.search(r'"db_message": "((?:[^"\\]|\\.)*)"', failed.group(0))
        return None, f"The query failed: {err.group(1) if err else 'see the tool error above'}"
    m = re.search(r'\{"summary": "Created data.*', tail)
    if not m:
        return [{"name": "create_data", "arguments": {
            "title": f"App {APP_ID}: {METRIC_PATH.split('|')[-1]} (last hour)",
            "user_prompt": f"Average {METRIC_PATH.split('|')[-1]} of app {APP_ID} over the last hour",
            "interpreted_prompt": (f"metric_data for application ID {APP_ID} (a Browser or Mobile app), "
                                   f"metric_path {METRIC_PATH}, last 60 minutes, rolled up."),
            "tables_by_source": [{"data_source_id": sid, "tables": ["metric_data"]}],
        }}], f"Querying metric_data for app {APP_ID} by its numeric ID."
    try:
        obs = json.loads(m.group(0).splitlines()[0])
        rows = obs["data_preview"]["rows"]
        r = rows[0]
        return None, (f"App {APP_ID}: average {r['metricName']} over the last hour "
                      f"was {r['value']} (min {r['min']}, max {r['max']}).")
    except (ValueError, KeyError, TypeError, IndexError):
        return None, "The result is in the table above."


def _chunk(delta, finish=None):
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk", "created": int(time.time()),
            "model": "stub", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _sse(p):
    return f"data: {json.dumps(p)}\n\n"


def _stream(content, tool_calls):
    def gen():
        yield _sse(_chunk({"role": "assistant"}))
        if content:
            for i in range(0, len(content), 60):
                yield _sse(_chunk({"content": content[i:i + 60]}))
        for idx, tc in enumerate(tool_calls or []):
            yield _sse(_chunk({"tool_calls": [{"index": idx, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                                               "function": {"name": tc["name"], "arguments": ""}}]}))
            args = json.dumps(tc["arguments"])
            for i in range(0, len(args), 80):
                yield _sse(_chunk({"tool_calls": [{"index": idx, "function": {"arguments": args[i:i + 80]}}]}))
        final = _chunk({}, finish="tool_calls" if tool_calls else "stop")
        final["usage"] = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        yield _sse(final)
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


def _json(content, tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = [{"id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                              "function": {"name": t["name"], "arguments": json.dumps(t["arguments"])}} for t in tool_calls]
    return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion", "created": int(time.time()),
                         "model": "stub", "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}})


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    text = _text(body)
    stream = bool(body.get("stream"))
    if body.get("tools"):
        STATS["planner"] += 1
        _dump("planner", text)
        tool_calls, content = _plan(text)
        return _stream(content, tool_calls) if stream else _json(content, tool_calls)
    if "generate_df" in text:
        STATS["codegen"] += 1
        STATS["codegen_saw_numeric_id_guidance"] = "NUMERIC application ID" in text
        _dump("codegen", text)
        names = re.findall(r"ds_clients\[['\"]([^'\"]+)['\"]\]", text)
        _, name = _appd_source(text)
        code = CODE.format(name=name or (names[0] if names else "AppDynamics (mock)"),
                           app_id=APP_ID, path=METRIC_PATH)
        return _stream(code, None) if stream else _json(code)
    _dump("other", text)
    generic = "AppDynamics app metric" if re.search(r"title", text, re.I) else "OK."
    return _stream(generic, None) if stream else _json(generic)


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


@app.get("/stats")
async def stats():
    return STATS


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
