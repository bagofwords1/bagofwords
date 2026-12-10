#!/usr/bin/env python3
"""Deterministic OpenAI-compatible stub LLM for the QVD row-cap loop: drives a
QVD connection whose large file is capped (`max_rows`) through the real agent
runtime (planner -> create_data -> codegen -> sandbox -> QVDClient) when no
funded LLM key is available.

Planner turns are keyword-routed on the current <user_prompt>:
  round 1: one `create_data` call on the QVD agent's tables
  final:   an answer quoting the rows the tool returned and, for a sampled
           table, the sample size the schema context gave (kept/total rows)

Each planner prompt is checked for the `<qvd_sample>` entry and the sample
presentation note; each codegen prompt for the "Sampled tables" line of the
QVD client description. When one is missing the stub says so in its answer
(planner) or answers with code that raises (codegen), so broken wiring fails
visibly instead of producing a plausible answer.

Run:  cd backend && uv run python ../tools/agent/qvd_row_cap/stub_llm_qvd_sample.py   (STUB_PORT, default 9099)
Register: uv run python ../tools/agent/setup_stub_llm.py --stub-url http://127.0.0.1:9099/v1
Env:  STUB_DUMP=/dir  write every prompt it receives (planner/codegen) there.
"""
import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
SAMPLE_RE = re.compile(r'<qvd_sample\b[^>]*kept_rows="(\d+)"[^>]*total_rows="(\d+)"')
NOTE_MARKER = "hold only the first kept_rows rows"
CODEGEN_MARKER = "Sampled tables:"

# (trigger, title, tables, interpreted prompt, visualization, code body)
SCENARIOS = [
    (r"how many orders", "Order count", ["sales_orders"],
     "Count the orders in sales_orders and their date range.", "table",
     """    return client.execute_query(
        "SELECT COUNT(*) AS orders, MIN(order_date) AS first_order_date, "
        "MAX(order_date) AS last_order_date FROM sales_orders")
"""),
    (r"by region", "Orders by region", ["sales_orders", "regions"],
     "Order count and amount per region name.", "table",
     """    return client.execute_query(
        "SELECT r.region_name, COUNT(*) AS orders, ROUND(SUM(o.amount), 2) AS amount "
        "FROM sales_orders o JOIN regions r USING (region_id) GROUP BY 1 ORDER BY 1")
"""),
]


def _messages_text(body):
    parts, last_user = [], ""
    for m in body.get("messages", []):
        c = m.get("content")
        text = c if isinstance(c, str) else "\n".join(
            i.get("text", "") for i in (c or []) if isinstance(i, dict) and i.get("type") == "text")
        parts.append(text)
        if m.get("role") == "user":
            last_user = text
    return "\n".join(parts), last_user


def _dump(kind, text):
    d = os.environ.get("STUB_DUMP")
    if d:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{kind}-{int(time.time() * 1000)}.txt"), "w") as fh:
            fh.write(text)


def _current_turn(text, user):
    matches = list(re.finditer(r"<user_prompt>([^<]*)</user_prompt>", text))
    m = matches[-1] if matches else None
    if m:
        return m.group(1).strip(), text[m.end():]
    return user, text


def _qvd_source_id(text):
    for m in re.finditer(r'<data_source\b[^>]*>', text):
        window = text[m.start(): m.start() + 6000].split("</data_source>")[0]
        if 'type="qvd"' in window:
            idm = re.search(r'\bid="([0-9a-f-]{36})"', m.group(0))
            if idm:
                return idm.group(1)
    return None


def _scenario(user):
    return next((s for s in SCENARIOS if re.search(s[0], user, re.I)), None)


def _plan(body):
    text, user = _messages_text(body)
    _dump("planner", text)
    user, tail = _current_turn(text, user)
    scenario = _scenario(user)
    if scenario is None:
        return None, "I can answer: how many orders, orders by region."
    sample = SAMPLE_RE.search(text)
    if not sample:
        return None, "STUB: no <qvd_sample> entry in the planner schema context."
    if NOTE_MARKER not in text:
        return None, "STUB: the sample presentation note is missing from the planner prompt."
    observations = [(st or "success", blob) for st, blob in
                    re.findall(r'^(?:\[([a-z_]+)\]\s*)?(\{"summary".*)$', tail, re.M)]
    if not observations:
        ds = _qvd_source_id(text)
        if not ds:
            return None, "STUB: no QVD agent in this report's scope."
        _, title, tables, interpreted, viz, _code = scenario
        args = {"title": title, "interpreted_prompt": interpreted,
                "tables_by_source": [{"data_source_id": ds, "tables": tables}],
                "visualization_type": viz}
        return [{"name": "create_data", "arguments": args}], f"Querying the Qlik data: {title.lower()}."
    status, blob = observations[-1]
    try:
        obs = json.loads(blob)
    except ValueError:
        obs = {"summary": blob[:300]}
    if status != "success":
        return None, f"QVD_RESULT failed ({status}): {obs.get('summary', '')}"
    kept, total = int(sample.group(1)), int(sample.group(2))
    return None, (f"QVD_RESULT {scenario[1]}:\n\n{_preview_table(obs)}\n\n"
                  f"Note: sales_orders is a sample, the first {kept:,} of {total:,} rows of its QVD "
                  f"file, so these figures cover the sample only, not the whole file.")


def _preview_table(obs):
    prev = obs.get("data_preview") or {}
    cols = [c.get("field") for c in prev.get("columns") or [] if c.get("field")]
    rows = prev.get("rows") or []
    if not cols or not rows:
        return obs.get("summary", "")
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows[:12]:
        lines.append("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    return "\n".join(lines)


def _raise(msg):
    return f"def generate_df(ds_clients, excel_files):\n    raise RuntimeError({msg!r})\n"


def _codegen(text):
    _dump("codegen", text)
    if CODEGEN_MARKER not in text:
        return _raise("STUB: the 'Sampled tables' line is missing from the QVD client description")
    m = re.search(r"client_key:[ \t]*([^\n]+?)[ \t]*\ndescription:[ \t]*QVD files", text)
    if not m:
        return _raise("STUB: no QVD client_key in <connection_clients>")
    key = m.group(1)
    scenario = next((sc for sc in SCENARIOS if sc[3] in text), None)
    if scenario is None:
        return _raise("STUB: no known scenario in the codegen prompt")
    return ("def generate_df(ds_clients, excel_files):\n"
            f"    client = ds_clients[{key!r}]\n" + scenario[5])


def _chunk(delta, finish=None):
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk", "created": int(time.time()),
            "model": "stub", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _sse(payload):
    return f"data: {json.dumps(payload)}\n\n"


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
                         "model": "stub", "choices": [{"index": 0, "message": msg,
                                                       "finish_reason": "tool_calls" if tool_calls else "stop"}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}})


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    if body.get("tools"):
        tool_calls, content = _plan(body)
        return _stream(content, tool_calls) if stream else _json(content, tool_calls)
    text, _ = _messages_text(body)
    if "generate_df" in text:
        code = _codegen(text)
        return _stream(code, None) if stream else _json(code)
    _dump("other", text)
    generic = "Qlik orders" if re.search(r"title", text, re.I) else "OK."
    return _stream(generic, None) if stream else _json(generic)


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
