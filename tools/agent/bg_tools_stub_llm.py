#!/usr/bin/env python3
"""Deterministic OpenAI-compatible LLM for the background-tools loop (A.2).

docs/feedback-loops/2026-12-14-background-tools.md. The scripted planner:

1. user turn "run the probe" → calls ``debug_slow_probe`` with
   ``{steps: 12, step_s: 1, wait_s: 3}`` (the probe outlives its wait and
   moves to the background);
2. the tool result reads ``running_in_background`` → answers and ends the turn;
3. the wake turn (prompt starts "[Background tool finished]") → answers
   "Probe finished …";
5. user turn "run the long probe" → 120 × 1 s with wait_s=280: stays inline
   past the 60 s "Run in background" mark (the UI loop, C);
4. user turn "how long did the probe take?" → answers; the request is kept so
   the driver can assert the context says how long the probe took.

Every planner request is kept at GET /requests (newest last) for assertions.

Run from backend/: ``uv run python ../tools/agent/bg_tools_stub_llm.py``
(STUB_PORT, default 9099).
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
_requests: list[dict] = []


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_text(v) for v in value)
    if isinstance(value, dict):
        return "\n".join(_text(v) for v in value.values())
    return ""


def _chunk(delta: dict, finish: str | None = None) -> dict:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk",
        "created": int(time.time()), "model": "bg-tools-stub",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _stream(content: str | None, tool_call: dict | None):
    def gen():
        yield _sse(_chunk({"role": "assistant"}))
        if content:
            for i in range(0, len(content), 60):
                yield _sse(_chunk({"content": content[i:i + 60]}))
        if tool_call:
            yield _sse(_chunk({"tool_calls": [{
                "index": 0, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                "function": {"name": tool_call["name"], "arguments": ""},
            }]}))
            args = json.dumps(tool_call["arguments"])
            yield _sse(_chunk({"tool_calls": [{"index": 0, "function": {"arguments": args}}]}))
        final = _chunk({}, finish="tool_calls" if tool_call else "stop")
        final["usage"] = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        yield _sse(final)
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


def _json(content: str) -> JSONResponse:
    return JSONResponse({
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
        "created": int(time.time()), "model": "bg-tools-stub",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    })


def _decide(body: dict) -> tuple[str | None, dict | None]:
    """The planner sends the history as messages and appends a context user
    message after every tool result, so "this turn" is everything after the
    last message carrying a <user_prompt>."""
    messages = body.get("messages") or []
    tool_names = {(t.get("function") or {}).get("name") for t in body.get("tools") or []}
    turn_start = max(
        (i for i, m in enumerate(messages) if "<user_prompt>" in _text(m.get("content"))),
        default=-1,
    )
    if turn_start < 0:
        return "Nothing to do.", None
    # Only this turn's prompt: the same message also carries the conversation
    # recap, which quotes earlier turns.
    m = re.findall(r"<user_prompt>(.*?)</user_prompt>", _text(messages[turn_start].get("content")), re.S)
    user_text = m[-1] if m else ""
    tool_results = [_text(m.get("content")) for m in messages[turn_start + 1:] if m.get("role") == "tool"]
    # A Hebrew prompt gets Hebrew answers, so the UI loop can check the RTL thread.
    # (any user message: a wake's prompt is generated, the conversation is not)
    hebrew = any(re.search(r"[\u0590-\u05FF]", _text(m.get("content")))
                 for m in messages if m.get("role") == "user")
    if tool_results:
        if any("running_in_background" in t for t in tool_results):
            if hebrew:
                return "הבדיקה עדיין רצה; היא ממשיכה ברקע ואחזור אליה כשתסתיים.", None
            return "The probe is still running; it continues in the background and I will pick it up when it finishes.", None
        return "Probe result received.", None
    if "[Background tool finished]" in user_text:
        # Answer from the wake's own status line ("ended with status <s> after <t>").
        m = re.search(r"ended with status (\w+) after ([^.\s]+)", user_text)
        status, took = (m.group(1), m.group(2)) if m else ("success", "")
        if hebrew:
            return {"success": f"הבדיקה הסתיימה ברקע ({took}).",
                    "stopped": f"הבדיקה נעצרה לפי בקשתך אחרי {took}; לא אריץ אותה שוב בלי שתבקש."}.get(
                status, f"הבדיקה הסתיימה במצב {status} ({took})."), None
        return {"success": f"Probe finished in the background ({took}).",
                "stopped": f"The probe was stopped at your request after {took}; I won't re-run it unless you ask."}.get(
                    status, f"The probe ended with status {status} ({took})."), None
    if "how long" in user_text.lower():
        return "The probe took about 12 seconds.", None
    if ("long probe" in user_text.lower() or "הבדיקה הארוכה" in user_text) and "debug_slow_probe" in tool_names:
        # UI loop (C): stays inline past the 60 s "Run in background" mark.
        return "Starting the long probe.", {
            "name": "debug_slow_probe",
            "arguments": {"steps": 120, "step_s": 1, "wait_s": 280, "title": "בדיקה ארוכה" if hebrew else "Long probe"},
        }
    if "run the probe" in user_text.lower() and "debug_slow_probe" in tool_names:
        return "Starting the probe.", {
            "name": "debug_slow_probe",
            "arguments": {"steps": 12, "step_s": 1, "wait_s": 3, "title": "Slow probe"},
        }
    return "Nothing to do.", None


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    if body.get("tools"):
        content, tool_call = _decide(body)
        _requests.append({"at": time.time(), "body": body, "reply": content, "tool_call": tool_call})
        return _stream(content, tool_call) if stream else _json(content or "")
    generic = "Background tools stub auxiliary response."
    return _stream(generic, None) if stream else _json(generic)


@app.get("/requests")
async def requests_():
    return [
        {"at": r["at"], "reply": r["reply"], "tool_call": r["tool_call"],
         "text": _text(r["body"].get("messages"))}
        for r in _requests
    ]


@app.post("/reset")
async def reset():
    _requests.clear()
    return {"ok": True}


@app.get("/v1/models")
async def models():
    return {"object": "list", "data": [{"id": "stub", "object": "model"}]}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
