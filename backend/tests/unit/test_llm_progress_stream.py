"""While generated code runs, each new `llm` progress value is streamed as a
progress event (stage "llm", done/total), and once a call reports done ==
total the stream returns to the executing stage."""
from __future__ import annotations

import asyncio

from app.ai.code_execution.code_execution import _await_with_progress_heartbeat


def test_llm_progress_is_streamed_then_the_stage_returns():
    holder = {"p": None}

    async def work():
        for done in (0, 50, 100):
            holder["p"] = {"stage": "llm", "op": "decide", "done": done, "total": 100}
            await asyncio.sleep(0.7)
        return "ok"

    async def go():
        events = []
        async for ev in _await_with_progress_heartbeat(work(), stage="executing_code", attempt=1,
                                                       progress_probe=lambda: holder["p"]):
            events.append(ev)
        return events

    events = [e["payload"] for e in asyncio.run(go()) if e.get("type") == "progress"]
    llm = [e for e in events if e["stage"] == "llm"]
    assert [e["done"] for e in llm] == [0, 50, 100]
    assert all(e["attempt"] == 1 for e in llm)
    after = events[events.index(llm[-1]) + 1]
    assert after["stage"] == "executing_code"
