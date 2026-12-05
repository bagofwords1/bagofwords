#!/usr/bin/env python3
"""Deterministic OpenAI-compatible stub LLM for concurrency verification.

Serves POST /v1/chat/completions (stream + non-stream). Behavior:

- Planner calls (request has `tools`): scripted rounds driven by how many
  tool observations already appear in the prompt —
    round 1: N parallel `inspect_data` tool_calls (one per seeded source)
    round 2: N parallel `create_data` tool_calls (when STUB_PHASES has
             "create"; skipped otherwise)
    final:   plain-text answer, finish_reason=stop
  The stub deliberately IGNORES parallel_tool_calls=False — it plays the
  role of a provider that emits parallel tool_use blocks, which is exactly
  the input the concurrent dispatch path must handle.

- Codegen calls (prompt mentions generate_df): returns a plain Python
  function querying the source referenced in the prompt (orders_<i>).

- Anything else (titles, follow-ups, judges): short generic text.

Config env vars:
  STUB_SOURCES_FILE  JSON file: [{"id": "...", "name": "sqlite_source_1",
                     "table": "orders_1"}, ...]  (required)
  STUB_PHASES        comma list of "inspect","create" (default "inspect,create")
  STUB_PORT          default 9099
  STUB_VIZ_TYPE      optional create_data visualization_type (e.g. bar_chart)
  STUB_CODEGEN       "summary" (default: orders by region) or "rows" (one
                     row per order — 50 rows, past the 20-row UI preview cap)

Run:  uv run python ../tools/agent/stub_llm.py   (from backend/, for deps)
"""
import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()

SOURCES = json.loads(open(os.environ["STUB_SOURCES_FILE"]).read()) if os.environ.get("STUB_SOURCES_FILE") else []
PHASES = [p.strip() for p in os.environ.get("STUB_PHASES", "inspect,create").split(",") if p.strip()]
VIZ_TYPE = os.environ.get("STUB_VIZ_TYPE", "").strip()
CODEGEN = os.environ.get("STUB_CODEGEN", "summary").strip()


def _all_text(body: dict) -> str:
    parts = []
    for m in body.get("messages", []):
        c = m.get("content")
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, list):
            for item in c:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(item.get("text", ""))
    return "\n".join(parts)


def _observation_count(text: str, body: dict | None = None) -> int:
    # Tool results arrive as role="tool" messages; older prompts also echoed
    # an "execution_number" per observation. Count whichever is larger.
    tool_msgs = sum(1 for m in (body or {}).get("messages", []) if m.get("role") == "tool")
    return max(text.count('"execution_number"'), tool_msgs)


LOG = open(os.environ.get("STUB_LOG", "/tmp/stub.log"), "a")
SRC_ID = os.environ["STUB_SOURCE_ID"]
VARIANTS = {
    "region": "SELECT region, COUNT(*) AS orders_count, SUM(amount) AS total_amount FROM orders_1 GROUP BY region ORDER BY region",
    "customer": "SELECT customer, SUM(amount) AS total_amount FROM orders_1 GROUP BY customer ORDER BY total_amount DESC LIMIT 10",
    "regionavg": "SELECT region, AVG(amount) AS avg_amount FROM orders_1 GROUP BY region ORDER BY region",
}


def _last_user(body):
    for m in reversed(body.get("messages", [])):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(i.get("text", "") for i in c if isinstance(i, dict))
            return c or ""
    return ""


def _planner_tool_calls(text, body=None):
    msgs = (body or {}).get("messages", [])
    LOG.write(json.dumps({"kind": "planner", "roles": [m.get("role") for m in msgs], "last": str(msgs[-1].get("content"))[:1500] if msgs else None}) + "\n"); LOG.flush()
    def _txt(m):
        c = m.get("content")
        return c if isinstance(c, str) else " ".join(i.get("text", "") for i in (c or []) if isinstance(i, dict))
    asked = max((i for i, m in enumerate(msgs) if m.get("role") == "user" and "<user_prompt>" in _txt(m)), default=-1)
    if any(m.get("role") == "tool" for m in msgs[asked + 1:]):
        return None, "Done. The result is in the table above."
    own = "\n".join(
        (m.get("content") if isinstance(m.get("content"), str) else " ".join(
            i.get("text", "") for i in (m.get("content") or []) if isinstance(i, dict)))
        for m in msgs if m.get("role") == "user")
    prompts = re.findall(r"<user_prompt>(.*?)</user_prompt>", own, flags=re.S)
    last = prompts[-1] if prompts else _last_user(body or {})
    low = last.lower()
    variant = "customer" if "customer" in low else ("regionavg" if "average" in low else "region")
    m = re.search(r"[Tt]itle it '([^']+)'", last)
    title = m.group(1) if m else f"Orders by {variant}"
    return [{
        "name": "create_data",
        "arguments": {
            "title": title,
            "user_prompt": last[:200],
            "interpreted_prompt": f"Aggregate orders_1 [[VARIANT:{variant}]]",
            "tables_by_source": [{"data_source_id": SRC_ID, "tables": ["orders_1"]}],
        },
    }], "Creating the data."


def _codegen_response(text):
    found = re.findall(r"\[\[VARIANT:(\w+)\]\]", text)
    variant = found[-1] if found else "region"
    LOG.write(json.dumps({"kind": "codegen", "variants": found}) + "\n"); LOG.flush()
    return (
        "def generate_df(ds_clients, excel_files):\n"
        f"    df = ds_clients['sqlite_source_1'].execute_query('{VARIANTS[variant]}')\n"
        "    return df\n"
    )


def _chunk(delta: dict, finish=None):
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": "stub",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def _sse(payload) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _stream_response(content: str | None, tool_calls: list | None):
    def gen():
        yield _sse(_chunk({"role": "assistant"}))
        if content:
            for i in range(0, len(content), 40):
                yield _sse(_chunk({"content": content[i:i + 40]}))
        if tool_calls:
            for idx, tc in enumerate(tool_calls):
                yield _sse(_chunk({"tool_calls": [{
                    "index": idx,
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": ""},
                }]}))
                args = json.dumps(tc["arguments"])
                for i in range(0, len(args), 80):
                    yield _sse(_chunk({"tool_calls": [{
                        "index": idx,
                        "function": {"arguments": args[i:i + 80]},
                    }]}))
        finish = "tool_calls" if tool_calls else "stop"
        final = _chunk({}, finish=finish)
        final["usage"] = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        yield _sse(final)
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


def _json_response(content: str):
    return JSONResponse({
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "stub",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": content},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    })


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    text = _all_text(body)
    stream = bool(body.get("stream"))

    if body.get("tools"):
        tool_calls, content = _planner_tool_calls(text, body)
        if stream:
            return _stream_response(content, tool_calls)
        return _json_response(content)

    if "generate_df" in text:
        code = _codegen_response(text)
        return _stream_response(code, None) if stream else _json_response(code)

    generic = "Multi-source concurrency probe."
    return _stream_response(generic, None) if stream else _json_response(generic)


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
