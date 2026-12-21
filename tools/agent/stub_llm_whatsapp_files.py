#!/usr/bin/env python3
"""Scripted OpenAI-compatible LLM: make a file in the sandbox, attach it, answer.

The tool calls a real model makes for "make me an Excel file" on WhatsApp.
Which file is written depends on the request: "csv", "word" or (default)
an Excel workbook.

    cd backend && STUB_PORT=9321 uv run --no-sync python ../tools/agent/stub_llm_whatsapp_files.py

Register it with setup_stub_llm.py --stub-url http://127.0.0.1:9321/v1.
"""
from __future__ import annotations

import json
import os
import re

from fastapi import FastAPI, Request

from stub_llm_sandbox import _reply, _text

OUT = "outputs/"  # runs start in /workspace; the fake compute has no absolute one
CODE = {
    "xlsx": "from openpyxl import Workbook\nwb = Workbook()\nws = wb.active\nws.append(['Shop', 'Revenue'])\n"
            f"ws.append(['Demo A', 120])\nws.append(['Demo B', 90])\nwb.save('{OUT}top_shops.xlsx')\n",
    # python-docx is not a backend dependency; a .docx is a zip of XML parts.
    "docx": f"import zipfile\nz = zipfile.ZipFile('{OUT}summary.docx', 'w')\nz.writestr('word/document.xml', '<w/>')\nz.close()\n",
    "csv": f"open('{OUT}top_shops.csv', 'w').write('shop,revenue\\nDemo A,120\\n')\n",
}
app = FastAPI()


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    stream = bool(body.get("stream"))
    if not body.get("tools"):
        return _reply("ok", None, stream)
    messages = body.get("messages", [])
    # Calls made since the person last wrote. The planner adds its own user
    # notes, so go by the assistant's tool calls after the last plain answer.
    calls, last = [], ""
    for m in messages:
        if m.get("role") == "assistant":
            if m.get("tool_calls"):
                calls += [c["function"]["name"] for c in m["tool_calls"]]
            else:
                calls = []
        elif m.get("role") == "tool":
            last = m["content"] if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
    if calls and calls[-1] == "attach_file":
        return _reply("I attached the file with the top shops by revenue.", None, stream)
    if calls and calls[-1] == "run_in_sandbox":
        found = re.search(r"file_id=([0-9a-f-]{36})", last)
        if not found:
            return _reply(f"STUB: no file from the sandbox: {last[:300]}", None, stream)
        return _reply(None, {"name": "attach_file", "arguments": {"file_ids": [found.group(1)]}}, stream)
    users = [_text({"messages": [m]}) for m in messages if m.get("role") == "user"]
    asked = re.findall(r"make me an? (excel|word|csv) file", "\n".join(users), re.I)
    kind = {"word": "docx", "csv": "csv"}.get((asked[-1] if asked else "excel").lower(), "xlsx")
    return _reply(None, {"name": "run_in_sandbox", "arguments": {"language": "python", "code": CODE[kind]}}, stream)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("STUB_PORT", "9321")), log_level="warning")
