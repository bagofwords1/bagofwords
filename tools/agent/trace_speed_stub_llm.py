#!/usr/bin/env python3
"""Paced OpenAI-compatible stub LLM for the trace modal's output speed.

Every planner step waits a known time before its first token, then streams for
a known time and reports a known completion_tokens, so the tokens per second
the trace must show is known in advance (STEPS below):

  step 1  inspect_data   120 tokens over 2.0 s  -> 60 tok/s
  step 2  inspect_data    80 tokens in one burst -> no rate (nothing to time)
  step 3  create_data    450 tokens over 3.0 s  -> 150 tok/s
  step 4  final answer    24 tokens over 3.2 s  -> 7.5 tok/s
  (a 12-token call would show no rate either: too few tokens)

Codegen and every other call answer at once.

Env: STUB_PORT (default 9099), STUB_DS_ID / STUB_DS_NAME (the demo data source).
Run:  cd backend && STUB_DS_ID=... uv run python ../tools/agent/trace_speed_stub_llm.py
"""
import asyncio
import json
import os
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
DS_ID = os.environ.get("STUB_DS_ID", "")
DS_NAME = os.environ.get("STUB_DS_NAME", "Music Store")
TABLES = [{"data_source_id": DS_ID, "tables": ["Genre", "Track", "InvoiceLine"]}]

# (wait before the first token, streaming time, completion tokens, tool call or None)
STEPS = [
    (1.0, 2.0, 120, {"name": "inspect_data", "arguments": {
        "user_prompt": "Check how genres, tracks and invoice lines join", "tables_by_source": TABLES}}),
    (0.6, 0.0, 80, {"name": "inspect_data", "arguments": {
        "user_prompt": "Check the unit price and quantity columns", "tables_by_source": TABLES}}),
    (0.5, 3.0, 450, {"name": "create_data", "arguments": {
        "title": "Revenue by genre", "user_prompt": "Top 5 genres by revenue",
        "interpreted_prompt": "Sum UnitPrice * Quantity of invoice lines per genre; top 5.",
        "tables_by_source": TABLES, "visualization_type": "bar_chart"}}),
    (0.8, 3.2, 24, None),
]
ANSWER = "Rock brings in the most revenue, followed by Latin, Metal, Alternative & Punk and TV Shows."
CODE = (
    "def generate_df(ds_clients, excel_files):\n"
    f"    return ds_clients[{DS_NAME!r}].execute_query('SELECT g.Name AS genre, "
    "ROUND(SUM(il.UnitPrice * il.Quantity), 2) AS revenue FROM InvoiceLine il "
    "JOIN Track t ON t.TrackId = il.TrackId JOIN Genre g ON g.GenreId = t.GenreId "
    "GROUP BY g.Name ORDER BY revenue DESC LIMIT 5')\n"
)


def _chunk(delta, finish=None):
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": "stub",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _sse(payload):
    return f"data: {json.dumps(payload)}\n\n"


def _pieces(text, n):
    size = max(1, -(-len(text) // n))
    return [text[i:i + size] for i in range(0, len(text), size)]


def _planner(step):
    wait, streaming, tokens, tool = STEPS[min(step, len(STEPS) - 1)]

    async def gen():
        yield _sse(_chunk({"role": "assistant"}))
        await asyncio.sleep(wait)
        parts = _pieces(json.dumps(tool["arguments"]) if tool else ANSWER, 20 if streaming else 1)
        if tool:
            yield _sse(_chunk({"tool_calls": [{"index": 0, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                                               "function": {"name": tool["name"], "arguments": ""}}]}))
        for i, part in enumerate(parts):
            if i:
                await asyncio.sleep(streaming / (len(parts) - 1))
            yield _sse(_chunk({"tool_calls": [{"index": 0, "function": {"arguments": part}}]} if tool
                              else {"content": part}))
        final = _chunk({}, finish="tool_calls" if tool else "stop")
        final["usage"] = {"prompt_tokens": 4000 + 900 * step, "completion_tokens": tokens,
                          "total_tokens": 4000 + 900 * step + tokens}
        yield _sse(final)
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


def _fast(content, stream):
    usage = {"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130}
    if not stream:
        return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                             "created": int(time.time()), "model": "stub", "usage": usage,
                             "choices": [{"index": 0, "finish_reason": "stop",
                                          "message": {"role": "assistant", "content": content}}]})

    def gen():
        yield _sse(_chunk({"role": "assistant"}))
        yield _sse(_chunk({"content": content}))
        final = _chunk({}, finish="stop")
        final["usage"] = usage
        yield _sse(final)
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    if body.get("tools") and stream:
        return _planner(sum(1 for m in body.get("messages", []) if m.get("role") == "tool"))
    text = json.dumps(body.get("messages", []))
    return _fast(CODE if "generate_df" in text else "Revenue by genre", stream)


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
