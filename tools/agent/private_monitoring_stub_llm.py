#!/usr/bin/env python3
"""Scripted OpenAI-compatible model for the private-monitoring loop.

The chat message carries what to do, so only the model is scripted; every tool
runs for real:

    Which unread mail do I have? [[tool=list_emails|args={"connection_id": "<id>", "unread_only": true}]]
    My orders [[data=<agent id>|tables=orders|code=ds_clients['Orders:Orders warehouse'].execute_query('SELECT * FROM orders')]]

The client key is "<agent name>:<connection name>"; name it, because a person's
own connectors join every run and change the order of ds_clients.

Planner calls: the marker's tool call once per chat, then an answer that quotes
the tool result. Codegen calls: a generate_df returning the marker's expression.

Run (from backend/, for its dependencies), then register it as the default
model with tools/agent/setup_stub_llm.py:

    uv run python ../tools/agent/private_monitoring_stub_llm.py     # :9099
"""
import html, json, os, re, time, uuid
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
_TOOL = re.compile(r"\[\[tool=(?P<name>[a-z_]+)\|args=(?P<args>\{.*?\})\]\]", re.S)
_DATA = re.compile(r"\[\[data=(?P<agent>[^|\]]+)\|tables=(?P<tables>[^|\]]*)\|code=(?P<code>.+?)\]\]", re.S)
_LAST_RUN: dict = {}
_WINDOW_S = 25


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(i.get("text", "") for i in content if isinstance(i, dict) and i.get("type") == "text")
    return ""


def _all_text(body):
    return html.unescape("\n".join(_text(m.get("content")) for m in body.get("messages", [])))


def _last(pattern, text):
    found = list(pattern.finditer(text))
    return found[-1] if found else None


def _planner(body):
    text = _all_text(body)
    tool, data = _last(_TOOL, text), _last(_DATA, text)
    marker = max([m for m in (tool, data) if m], key=lambda m: m.start(), default=None)
    if marker is not None and time.time() - _LAST_RUN.get(marker.group(0), 0) > _WINDOW_S:
        if marker is tool:
            arguments = json.loads(tool.group("args"))
            _LAST_RUN[marker.group(0)] = time.time()
            return [{"name": tool.group("name"), "arguments": arguments}], "Looking that up."
        _LAST_RUN[marker.group(0)] = time.time()
        prompt = marker.group(0)
        return [{"name": "create_data", "arguments": {
            "title": "Query result", "user_prompt": prompt, "interpreted_prompt": prompt,
            "tables_by_source": [{"data_source_id": data.group("agent").strip(),
                                  "tables": [t.strip() for t in data.group("tables").split(",") if t.strip()]}],
        }}], "Running the query."
    results = [_text(m.get("content")) for m in body.get("messages", []) if m.get("role") == "tool"]
    quoted = (results[-1] if results else text[-1500:])[:900]
    return None, "Here is what I found:\n\n" + quoted


def _codegen(text):
    data = _last(_DATA, text)
    code = data.group("code").strip() if data else "__import__('pandas').DataFrame({'x': [1]})"
    return f"def generate_df(ds_clients, excel_files):\n    return {code}\n"


def _chunk(delta, finish=None):
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk", "created": int(time.time()),
            "model": "stub", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _stream(content, tool_calls):
    def gen():
        yield f"data: {json.dumps(_chunk({'role': 'assistant'}))}\n\n"
        if content:
            yield f"data: {json.dumps(_chunk({'content': content}))}\n\n"
        for idx, tc in enumerate(tool_calls or []):
            yield "data: " + json.dumps(_chunk({"tool_calls": [{"index": idx, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])}}]})) + "\n\n"
        final = _chunk({}, finish="tool_calls" if tool_calls else "stop")
        final["usage"] = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        yield f"data: {json.dumps(final)}\n\n"
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream")


def _json(content):
    return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion", "created": int(time.time()),
                         "model": "stub", "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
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
    return _stream("Conversation", None) if stream else _json("Conversation")


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
