#!/usr/bin/env python3
"""Scripted OpenAI-compatible stub LLM for the BI-file (QVF/Tableau) e2e loop.

Run:  cd backend && STUB_PORT=9099 uv run python ../tools/agent/bi_files/stub_llm_bi.py
Register:  uv run python ../tools/agent/setup_stub_llm.py  (OpenAI-compatible, base_url http://127.0.0.1:9099/v1)

Planner turns (request carries `tools`), keyed on the current <user_prompt>:
  - "uploaded": round 0 read_file every uploaded BI file (connection_id empty,
    ids taken from the prompt's <files> block), round 1 grep_files over the
    uploads for GREP_PATTERN, then a final answer quoting the observations.
  - "connection": round 0 list_files on the first <connection> in scope,
    round 1 read_file on every BI file the listing returned, round 2
    grep_files over the connection, then the final answer.
The stub never invents ids: everything is parsed from the prompt.
STUB_DUMP=<dir> writes each planner prompt for inspection.
"""
import json
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
BI = r"\.(?:qvf|twbx|twb|tdsx|tds)"
GREP_PATTERN = os.environ.get("STUB_GREP", r"Sales \$|GDP per capita")
_n = [0]


def _text(body):
    parts, tools = [], []
    for m in body.get("messages", []):
        c = m.get("content")
        t = c if isinstance(c, str) else "\n".join(i.get("text", "") for i in (c or []) if isinstance(i, dict) and i.get("type") == "text")
        parts.append(t)
        if m.get("role") == "tool":
            tools.append(t)
    return "\n".join(parts), tools


def _turn(text):
    start = text.rfind("<user_prompt>")
    end = text.find("</user_prompt>", start)
    if start < 0 or end < 0:
        return "", text
    return text[start + len("<user_prompt>"):end].strip(), text[end:]


def _observations(tail, tools):
    if tools:
        return tools
    return [m.group(0) for m in re.finditer(r'\{"summary":.*?\}(?=\s*(?:\n|$|<))', tail, re.S)]


def _session_bi_ids(text):
    out = {}
    for line in text.splitlines():
        if re.search(BI + r"\b", line, re.I):
            idm = re.search(r'\bid="?([0-9a-f-]{36})', line)
            nm = re.search(r"([\w .()\-]+" + BI + r")\b", line, re.I)
            if idm and nm:
                out.setdefault(nm.group(1).strip(), idm.group(1))
    return out


def _connection(text):
    m = re.search(r"<connection\b[^>]*\bid=\"([^\"]+)\"", text)
    return m.group(1) if m else None


def _listed_bi(obs_text):
    ids = []
    for m in re.finditer(r'"id":\s*"([^"]+' + BI + r')"', obs_text, re.I):
        ids.append(m.group(1))
    for m in re.finditer(r"\[id=([^\]]+" + BI + r")\]", obs_text, re.I):
        ids.append(m.group(1))
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def _answer(obs):
    heads, defs, hits = [], [], []
    for o in obs:
        try:
            d = json.loads(o)
        except ValueError:
            d = {"details": o}
        det = str(d.get("details") or "")
        for line in det.splitlines():
            if line.startswith("# ") and line not in heads:
                heads.append(line[2:])
            elif re.match(r'(measure|field) "(Sales \$|GDP per capita[^"]*)"', line) and line not in defs:
                defs.append(line)
            elif re.match(r"[^:\n]+" + BI + r":\d+: ", line, re.I) and len(hits) < 6:
                hits.append(line)
    out = ["Read with read_file: " + "; ".join(heads) + ".", "", "Definitions found in the outlines:"]
    out += ["- `" + x[:220] + "`" for x in defs]
    out += ["", "grep_files hits (file:line):"] + ["- `" + x[:220] + "`" for x in hits]
    return "\n".join(out)


def _plan(body):
    text, tools = _text(body)
    user, tail = _turn(text)
    obs = _observations(tail, tools)
    if os.environ.get("STUB_DUMP"):
        _n[0] += 1
        os.makedirs(os.environ["STUB_DUMP"], exist_ok=True)
        with open(os.path.join(os.environ["STUB_DUMP"], f"prompt_{_n[0]:02d}.txt"), "w") as fh:
            fh.write(json.dumps(body.get("messages"), indent=1)[:2_000_000])
    if re.search(r"upload", user, re.I):
        files = _session_bi_ids(text)
        if not files:
            return None, "No uploaded BI file is visible in this conversation."
        if len(obs) == 0:
            return [{"name": "read_file", "arguments": {"connection_id": "", "file_id": fid, "max_chars": 20000}} for fid in files.values()], "Reading the uploaded BI files."
        if len(obs) == len(files):
            return [{"name": "grep_files", "arguments": {"connection_id": "", "pattern": GREP_PATTERN, "file_ids": list(files.values())}}], "Searching the uploads."
        return None, _answer(obs)
    conn = _connection(text)
    if not conn:
        return None, "No connection in scope."
    if len(obs) == 0:
        return [{"name": "list_files", "arguments": {"connection_id": conn, "recursive": True}}], "Listing the BI files."
    bi = _listed_bi(obs[0])
    if len(obs) == 1:
        if not bi:
            return None, "The listing returned no BI files:\n" + obs[0][:1500]
        return [{"name": "read_file", "arguments": {"connection_id": conn, "file_id": f, "max_chars": 20000}} for f in bi], "Reading the BI files."
    if len(obs) == 1 + len(bi):
        return [{"name": "grep_files", "arguments": {"connection_id": conn, "pattern": GREP_PATTERN}}], "Grepping the BI files."
    return None, _answer(obs)


def _chunk(delta, finish=None):
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk", "created": int(time.time()), "model": "stub",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _sse(p):
    return f"data: {json.dumps(p)}\n\n"


def _stream(content, tool_calls):
    def gen():
        yield _sse(_chunk({"role": "assistant"}))
        if content:
            for i in range(0, len(content), 60):
                yield _sse(_chunk({"content": content[i:i + 60]}))
        for idx, tc in enumerate(tool_calls or []):
            yield _sse(_chunk({"tool_calls": [{"index": idx, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function", "function": {"name": tc["name"], "arguments": ""}}]}))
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
        msg["tool_calls"] = [{"id": f"call_{uuid.uuid4().hex[:8]}", "type": "function", "function": {"name": t["name"], "arguments": json.dumps(t["arguments"])}} for t in tool_calls]
    return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion", "created": int(time.time()), "model": "stub",
                         "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}})


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    if body.get("tools"):
        tool_calls, content = _plan(body)
        return _stream(content, tool_calls) if stream else _json(content, tool_calls)
    return _stream("BI files", None) if stream else _json("BI files")


@app.get("/v1/models")
async def models():
    return JSONResponse({"object": "list", "data": [{"id": "stub", "object": "model"}]})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9099")), log_level="warning")
