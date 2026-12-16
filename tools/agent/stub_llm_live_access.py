#!/usr/bin/env python3
"""Deterministic OpenAI-compatible stub LLM for the live access rules loop
(docs/feedback-loops/duckdb-qvd-live-access-rules.md).

The chat message carries the query to run, so the stub plays a model that
writes exactly that SQL and nothing else:

    Totals by company [[client=Retail:Retail DuckDB|sql=SELECT company, SUM(amount) AS total FROM sales GROUP BY company]]

- Planner calls (request has `tools`): with no tool result after the latest
  user message, one `create_data` call against STUB_DATA_SOURCE_ID, carrying
  the message as its prompt; afterwards a short final answer.
- Codegen calls (prompt mentions generate_df): a generate_df that sends the
  marker's SQL to the marker's client key, unchanged.
- Anything else (titles, follow-ups, judges): short generic text.

Every read is still compiled and filtered by the real policy compiler and
executed on the real DuckDB / QVD session: only the model is scripted.

Run:  STUB_DATA_SOURCE_ID=<agent id> [STUB_TABLES=orders,customers] uv run python ../tools/agent/stub_llm_live_access.py
"""
import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()

DATA_SOURCE_ID = os.environ.get("STUB_DATA_SOURCE_ID", "")
# Tables the scripted create_data call names (comma-separated).
TABLES = [t.strip() for t in os.environ.get("STUB_TABLES", "sales").split(",") if t.strip()]
_MARKER = re.compile(r"\[\[client=(?P<client>[^|\]]+)\|sql=(?P<sql>[^\]]+)\]\]")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(i.get("text", "") for i in content if isinstance(i, dict) and i.get("type") == "text")
    return ""


def _all_text(body: dict) -> str:
    return "\n".join(_text(m.get("content")) for m in body.get("messages", []))


# When each marker last ran its query. Tool results do not always arrive as
# role="tool" messages (the planner may fold them into its prompt), and a
# post-run pass calls the planner again, so the stub runs a marker's query
# once per chat: again only after a quiet window (the next member's chat).
_LAST_RUN: dict = {}
_WINDOW_S = 20


def _planner(body: dict):
    found = _MARKER.findall(_all_text(body))
    key = found[-1] if found else None
    if key and time.time() - _LAST_RUN.get(key, 0) > _WINDOW_S:
        _LAST_RUN[key] = time.time()
        marker = key
        prompt = f"[[client={marker[0]}|sql={marker[1]}]]"
        return [{"name": "create_data", "arguments": {
            "title": "Live access check",
            "user_prompt": prompt,
            "interpreted_prompt": prompt,
            "tables_by_source": [{"data_source_id": DATA_SOURCE_ID, "tables": TABLES}],
        }}], "Running the query."
    return None, "Done. The table above shows the rows your access rules allow."


def _codegen(text: str) -> str:
    found = _MARKER.findall(text)
    client, sql = found[-1] if found else ("missing", "SELECT 1")
    return ("def generate_df(ds_clients, excel_files):\n"
            f"    return ds_clients[{client.strip()!r}].execute_query({sql.strip()!r})\n")


def _chunk(delta: dict, finish=None):
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": "stub",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _sse(payload) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _stream(content, tool_calls):
    def gen():
        yield _sse(_chunk({"role": "assistant"}))
        if content:
            yield _sse(_chunk({"content": content}))
        for idx, tc in enumerate(tool_calls or []):
            yield _sse(_chunk({"tool_calls": [{"index": idx, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                                               "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])}}]}))
        final = _chunk({}, finish="tool_calls" if tool_calls else "stop")
        final["usage"] = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        yield _sse(final)
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


def _json(content: str):
    return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                         "created": int(time.time()), "model": "stub",
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}})


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    if body.get("tools"):
        tool_calls, content = _planner(body)
        return _stream(content, tool_calls) if stream else _json(content)
    text = _all_text(body)
    if "generate_df" in text:
        code = _codegen(text)
        return _stream(code, None) if stream else _json(code)
    return _stream("Live access check", None) if stream else _json("Live access check")


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
