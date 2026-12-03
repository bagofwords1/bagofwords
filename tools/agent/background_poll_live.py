#!/usr/bin/env python3
"""Live check: start a long completion with ?background=true, then poll
GET /api/reports/{report_id}/completions/{completion_id} until it finishes.

Prints one line per observed change (completion status, block count, block and
tool statuses) and, at the end, checks the invariants a polling client relies on:

  1. the POST returns at once (well before the run ends);
  2. the poll shows the run in_progress first, then a final status;
  3. the run took >= MIN_STEPS tool steps (a genuinely long run);
  4. once the status is final, the next polls change nothing (blocks are all
     saved and terminal by the time the status is final);
  5. the final single read equals that completion's entry in GET /completions.

Needs a running backend with an org, the demo data source and an LLM (see
docs/feedback-loops/single-completion-get.md). Env: BOW_BASE_URL, BOW_EMAIL /
BOW_PASSWORD (or BOW_ADMIN_*), MIN_STEPS (default 5), PROMPT (optional).

    cd backend && uv run python ../tools/agent/background_poll_live.py
"""
import json
import os
import sys
import time

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_EMAIL") or os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_PASSWORD") or os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
MIN_STEPS = int(os.environ.get("MIN_STEPS", "5"))
POLL_S = float(os.environ.get("POLL_S", "1.0"))
TIMEOUT_S = float(os.environ.get("TIMEOUT_S", "900"))
SETTLE_POLLS = int(os.environ.get("SETTLE_POLLS", "5"))
# Stop the run (POST /api/completions/{id}/sigkill) once this many tool steps
# are done; then the run must end in a final status other than success.
STOP_AFTER_TOOLS = int(os.environ.get("STOP_AFTER_TOOLS", "0"))
FINAL = {"success", "error", "stopped", "cancelled"}
TERMINAL_BLOCK = {"completed", "success", "error", "stopped", "cancelled"}

PROMPT = os.environ.get("PROMPT") or (
    "Work through this step by step, running a separate SQL query for each step "
    "(do not combine them): "
    "1) list the tables you can use; "
    "2) count the rows of the main sales/orders table; "
    "3) total revenue by year; "
    "4) the top 5 customers by revenue; "
    "5) the top 5 products by units sold; "
    "6) revenue by country; "
    "7) monthly revenue trend for the most recent year. "
    "Then summarize the findings in a few bullets."
)


def snapshot(c):
    blocks = c.get("completion_blocks") or []
    return {
        "status": c["status"],
        "blocks": [(b.get("title"), b["status"],
                    (b.get("tool_execution") or {}).get("tool_name"),
                    (b.get("tool_execution") or {}).get("status")) for b in blocks],
    }


def tool_steps(c):
    return [b for b in (c.get("completion_blocks") or []) if b.get("tool_execution")]


def main():
    cl = httpx.Client(base_url=BASE, timeout=120)
    tok = cl.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
    H = {"Authorization": f"Bearer {tok}"}
    org = cl.get("/api/organizations", headers=H).json()[0]["id"]
    H["X-Organization-Id"] = org

    ds = [d["id"] for d in cl.get("/api/data_sources", headers=H).json()]
    if not ds:
        sys.exit("no data source in the org; seed the demo data source first")
    rep = cl.post("/api/reports", json={"title": "background poll live", "data_sources": ds[:1]}, headers=H)
    rep.raise_for_status()
    report_id = rep.json()["id"]

    t0 = time.monotonic()
    r = cl.post(f"/api/reports/{report_id}/completions", params={"background": "true"},
                json={"prompt": {"content": PROMPT, "mode": "chat"}}, headers=H)
    post_s = time.monotonic() - t0
    r.raise_for_status()
    placeholders = r.json()["completions"]
    system = next(c for c in placeholders if c["role"] == "system")
    cid = system["id"]
    print(f"report={report_id} system_completion={cid} POST returned in {post_s:.2f}s "
          f"(status={system['status']})", flush=True)

    url = f"/api/reports/{report_id}/completions/{cid}"
    statuses, last, final_at, polls = [], None, None, 0
    settle_changes = 0
    stopped_sent = False
    while True:
        g = cl.get(url, headers=H)
        polls += 1
        if g.status_code != 200:
            sys.exit(f"poll {polls}: {g.status_code} {g.text[:300]}")
        c = g.json()
        snap = snapshot(c)
        el = time.monotonic() - t0
        if not statuses or statuses[-1] != c["status"]:
            statuses.append(c["status"])
        if snap != last:
            if final_at is not None:
                settle_changes += 1
            n_done = sum(1 for b in snap["blocks"] if b[1] in TERMINAL_BLOCK)
            cur = snap["blocks"][-1] if snap["blocks"] else None
            print(f"[{el:6.1f}s] status={c['status']:<11} blocks={len(snap['blocks'])} "
                  f"terminal={n_done} tools={len(tool_steps(c))} last={cur}", flush=True)
            last = snap
        if STOP_AFTER_TOOLS and not stopped_sent and len(tool_steps(c)) >= STOP_AFTER_TOOLS:
            k = cl.post(f"/api/completions/{cid}/sigkill", headers=H)
            stopped_sent = True
            print(f"[{el:6.1f}s] sigkill -> {k.status_code} {k.text[:120]}", flush=True)
        if c["status"] in FINAL and final_at is None:
            final_at = polls
            run_s = el
        if final_at is not None and polls - final_at >= SETTLE_POLLS:
            break
        if el > TIMEOUT_S:
            sys.exit(f"timed out after {el:.0f}s, status={c['status']}")
        time.sleep(POLL_S)

    final = cl.get(url, headers=H).json()
    listed = cl.get(f"/api/reports/{report_id}/completions", params={"limit": 50, "until": cid}, headers=H).json()
    entry = next(x for x in listed["completions"] if x["id"] == cid)
    steps = tool_steps(final)
    answer = next((b.get("content") for b in reversed(final["completion_blocks"]) if b.get("content")), "")

    checks = {
        "POST returned before the run ended": post_s < run_s / 2,
        "observed in_progress before a final status": statuses[0] == "in_progress" and statuses[-1] in FINAL,
        f">= {STOP_AFTER_TOOLS or MIN_STEPS} tool steps": len(steps) >= (STOP_AFTER_TOOLS or MIN_STEPS),
        ("run was stopped (final status is not success)" if STOP_AFTER_TOOLS
         else "final status reached success"):
            (final["status"] in FINAL - {"success"}) if STOP_AFTER_TOOLS else final["status"] == "success",
        "all blocks terminal once status is final": all(b["status"] in TERMINAL_BLOCK for b in final["completion_blocks"]),
        f"no change in {SETTLE_POLLS} polls after the final status": settle_changes == 0,
        "single GET == its GET /completions entry": final == entry,
    }
    print(json.dumps({
        "post_seconds": round(post_s, 2), "run_seconds": round(run_s, 1), "polls": polls,
        "status_sequence": statuses, "blocks": len(final["completion_blocks"]),
        "tool_steps": [(b["tool_execution"]["tool_name"], b["tool_execution"]["status"]) for b in steps],
        "answer_preview": (answer or "")[:300],
    }, indent=2))
    for name, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + name)
    sys.exit(0 if all(checks.values()) else 1)


if __name__ == "__main__":
    main()
