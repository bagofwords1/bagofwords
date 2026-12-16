#!/usr/bin/env python3
"""Live loop B for `llm.decide` on DataFrames
(docs/feedback-loops/2026-12-14-sandbox-llm-decisions-v2.md).

Against a running stack (tools/agent/boot_stack.sh + seed_org.py) and the real
TypeSafe Jev API, through the same route the code editor's Run uses
(POST /api/queries/{id}/run): real backend, real sandbox child, real network.

    cd backend && TYPESAFE_API_KEY=... uv run --no-sync python \
        ../tools/agent/sandbox_llm_decisions_live.py --rows 30000 --out ../docs/feedback-loops/assets/...json

Phases (each prints one JSON line; --phases picks a subset):
  setup     enable llm in code, add TypeSafe (key from TYPESAFE_API_KEY, never
            printed), make Jev the org's default decision model, raise caps
  big       llm.decide with 3 questions over N distinct rows (P1/P4/P8 at scale)
  again     the same code again: 0 requests (cache)
  plus1     a 4th question over the same rows: N requests carrying 1 question
  many      20 questions over 1,000 rows: 1,000 requests (all in one request each)
  stop      a 5th question, Stop after --stop-after s, then re-run: the re-run
            sends only what the stopped run did not get (P1)
  restart   (run after restarting the backend) the 'again' code: 0 requests (P2)
  security  a member cannot run code; the key is in no log line or response
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import threading
import time
import uuid

import httpx

ap = argparse.ArgumentParser()
ap.add_argument("--base-url", default=os.environ.get("BOW_BASE_URL", "http://localhost:8000"))
ap.add_argument("--email", default=os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com"))
ap.add_argument("--password", default=os.environ.get("BOW_ADMIN_PASSWORD", "Password123!"))
ap.add_argument("--member-email", default="member@example.com")
ap.add_argument("--member-password", default="Password123!")
ap.add_argument("--db-path", default="db/agent.db")
ap.add_argument("--log-path", default="/tmp/bow-agent/backend.log")
ap.add_argument("--rows", type=int, default=30000)
ap.add_argument("--stop-after", type=float, default=20.0)
ap.add_argument("--phases", default="setup,big,again,plus1,many,stop,security")
ap.add_argument("--state", default="/tmp/bow-agent/decisions_live_state.json")
ap.add_argument("--out", default=None, help="append each phase's JSON result to this file")
a = ap.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=1800)


def ok(r, what):
    if r.status_code >= 400:
        sys.exit(f"{what} failed: {r.status_code} {redact(r.text[:400])}")
    return r.json()


def redact(s: str) -> str:
    return re.sub(r"apikey_[A-Za-z0-9_]+", "apikey_[REDACTED]", s)


def login(email, password):
    tok = ok(c.post("/api/auth/jwt/login", data={"username": email, "password": password}), "login")["access_token"]
    org = ok(c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}), "orgs")[0]["id"]
    return {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}, org


H, ORG = login(a.email, a.password)
state = json.load(open(a.state)) if os.path.exists(a.state) else {}


def save_state():
    os.makedirs(os.path.dirname(a.state), exist_ok=True)
    json.dump(state, open(a.state, "w"))


def emit(phase, **kw):
    line = json.dumps({"phase": phase, **kw})
    print(line, flush=True)
    if a.out:
        with open(a.out, "a") as f:
            f.write(line + "\n")


def db_counts():
    con = sqlite3.connect(a.db_path)
    try:
        cache = con.execute("SELECT count(*) FROM llm_answer_cache WHERE organization_id = ?", (ORG,)).fetchone()[0]
        usage = con.execute(
            "SELECT count(*), coalesce(sum(prompt_tokens), 0), coalesce(sum(total_cost_usd), 0) FROM llm_usage_records "
            "WHERE organization_id = ? AND scope = 'sandbox_llm'", (ORG,)).fetchone()
    finally:
        con.close()
    return {"cache_rows": cache, "usage_rows": usage[0], "prompt_tokens": usage[1], "cost_usd": round(usage[2], 4)}


# ── the code under test ──────────────────────────────────────────────────────

DATA = '''
    import numpy as np
    rng = np.random.default_rng(7)
    n = {rows}
    issues = ["was charged twice for my order", "package never arrived", "the app crashes when I log in",
              "want to cancel my subscription", "item arrived broken", "cannot reset my password",
              "delivery is two weeks late", "invoice shows the wrong amount", "love the new update",
              "need a refund for the damaged item", "tracking number does not work", "price went up without notice"]
    moods = ["", " This is unacceptable!", " Please help asap!!", " Thanks.", " I am very upset.", " No rush."]
    plans = ["free", "pro", "business", "enterprise"]
    idx = np.arange(n)
    df = pd.DataFrame({{
        "ticket_id": idx,
        "plan": [plans[i] for i in rng.integers(0, 4, n)],
        "amount": np.round(rng.gamma(2.0, 40.0, n), 2),
        "text": [f"Order #{{100000 + i}}: " + issues[rng.integers(0, len(issues))] + moods[rng.integers(0, len(moods))]
                 for i in idx],
    }})
'''

Q3 = {
    "refund": {"type": "predicate", "q": "Does the customer ask for money back (a refund, a reversed charge)?"},
    "topic": {"type": "choice", "q": "What is the ticket mainly about?",
              "choices": {"billing": "charges, invoices, prices", "shipping": "delivery, tracking, lost parcels",
                          "product": "bugs, broken items, features", "account": "login, password, cancellation"}},
    "urgency": {"type": "score", "q": "How urgent is this ticket?", "low": 1, "high": 5},
}
Q4 = {**Q3, "angry": {"type": "predicate", "q": "Is the customer angry or upset?"}}
Q5 = {**Q4, "churn": {"type": "predicate", "q": "Is the customer likely to leave the service?"}}
QMANY = {f"q{k:02d}": {"type": "predicate", "q": t} for k, t in enumerate([
    "Mentions money?", "Mentions a delivery?", "Mentions the app?", "Mentions a subscription?",
    "Mentions damage?", "Mentions a password?", "Mentions lateness?", "Mentions an invoice?",
    "Is positive?", "Asks for a refund?", "Mentions tracking?", "Mentions a price change?",
    "Uses an exclamation mark?", "Is polite?", "Is upset?", "Says no rush?", "Is about billing?",
    "Is about shipping?", "Is about the product?", "Is about the account?"])}


def code_for(questions, rows, cols=("plan", "amount", "text")):
    return (
        "def generate_df(ds_clients, excel_files, llm):\n"
        + DATA.format(rows=rows)
        + "    import io, contextlib\n"
        + "    buf = io.StringIO()\n"
        + "    with contextlib.redirect_stdout(buf):\n"
        + f"        out = llm.decide(df[{list(cols)!r}], {questions!r}, with_proba=True)\n"
        + "    df = df.join(out)\n"
        + "    names = " + repr(list(questions)) + "\n"
        + "    summary = pd.DataFrame([{'question': q, 'answered': int(df[q].notna().sum()),\n"
        + "        'top': str(df[q].value_counts().index[0]) if df[q].notna().any() else None,\n"
        + "        'share_top': round(float(df[q].value_counts(normalize=True).iloc[0]), 3) if df[q].notna().any() else None}\n"
        + "        for q in names])\n"
        + "    summary['rows'] = len(df)\n"
        + "    summary['llm'] = buf.getvalue().strip()\n"
        + "    return summary\n"
    )


def new_query(title):
    rep = ok(c.post("/api/reports", headers=H, json={"title": title, "files": [], "data_sources": []}), "report")
    q = ok(c.post("/api/queries", headers=H, json={"title": title, "report_id": rep["id"]}), "query")
    return rep["id"], q["id"]


LLM_LINE = re.compile(r"llm\.decide: (\d+) rows, (\d+) distinct, (\d+) from cache, (\d+) sent in (\d+) requests")


def run(query_id, code, run_id=None, headers=None):
    hdr = dict(headers or H)
    if run_id:
        hdr["X-Query-Run-Id"] = run_id
    t0 = time.monotonic()
    r = c.post(f"/api/queries/{query_id}/run", headers=hdr, json={"code": code, "title": "decide"})
    elapsed = time.monotonic() - t0
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"text": r.text}
    text = redact(json.dumps(body))
    rows_out = step_rows(body) or step_rows({"step": (body.get("query") or {}).get("default_step")})
    m = LLM_LINE.search(json.dumps(rows_out)) or LLM_LINE.search(text)
    stats = None
    if m:
        rows, distinct, cached, sent, reqs = map(int, m.groups())
        stats = {"rows": rows, "distinct": distinct, "cached": cached, "sent": sent, "requests": reqs}
    return r.status_code, body, elapsed, stats, text


def step_rows(body):
    body = body or {}
    step = body.get("step") or (body.get("query") or {}).get("default_step") or {}
    data = step.get("data") or {}
    return data.get("rows") or []


def phase_setup():
    ok(c.put("/api/organization/settings", headers=H, json={"config": {
        "enable_sandbox_llm": {"value": True},
        "sandbox_llm_max_values": {"value": 50000},
    }}), "settings")
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        sys.exit("TYPESAFE_API_KEY is not set")
    provs = ok(c.get("/api/llm/providers", headers=H), "providers")
    if not any(p["provider_type"] == "typesafe" for p in provs):
        ok(c.post("/api/llm/providers", headers=H, json={
            "name": f"TypeSafe {uuid.uuid4().hex[:4]}", "provider_type": "typesafe", "credentials": {"api_key": key}, "models": []}),
           "typesafe provider")
    jev = next(m for m in ok(c.get("/api/llm/models", headers=H, params={"kind": "decision"}), "models")
               if m["model_id"].startswith("jev-"))
    ok(c.put("/api/organization/settings", headers=H,
             json={"config": {"default_decision_model_id": {"value": jev["id"]}}}), "default decision model")
    rep, q = new_query("Ticket triage (llm.decide, live)")
    state.update({"query": q, "report": rep, "jev": jev["id"]})
    save_state()
    emit("setup", jev=jev["model_id"], jev_id=jev["id"], query=q, **db_counts())


def timed(phase, questions, rows, expect_requests=None):
    before = db_counts()
    status, body, elapsed, stats, text = run(state["query"], code_for(questions, rows))
    after = db_counts()
    if status >= 400 or stats is None:
        emit(phase, status=status, error=text[:800])
        return None
    result = [{k: v for k, v in r.items() if k != "llm"} for r in step_rows(body)]
    rps = round(stats["requests"] / elapsed, 1) if stats["requests"] else None
    emit(phase, status=status, seconds=round(elapsed, 1), **stats, requests_per_s=rps,
         new_cache_rows=after["cache_rows"] - before["cache_rows"],
         new_usage_rows=after["usage_rows"] - before["usage_rows"],
         cost_usd=round(after["cost_usd"] - before["cost_usd"], 4),
         summary=result, expect_requests=expect_requests)
    return stats


def phase_stop():
    rid = str(uuid.uuid4())
    out: dict = {}

    def go():
        out["res"] = run(state["query"], code_for(Q5, a.rows), run_id=rid)

    before = db_counts()
    t = threading.Thread(target=go)
    t.start()
    time.sleep(a.stop_after)
    sr = c.post(f"/api/query-runs/{rid}/stop", headers=H)
    t.join()
    time.sleep(2)  # the cache flush of the stopped call
    mid = db_counts()
    saved = mid["cache_rows"] - before["cache_rows"]
    status = out["res"][0]
    emit("stop", stop_status=sr.status_code, run_status=status, answers_saved_before_stop=saved)
    st = timed("stop_rerun", Q5, a.rows)
    if st:
        emit("stop_check", rerun_sent=st["sent"], saved=saved, sum=st["sent"] + saved, rows=a.rows,
             ok=(st["sent"] + saved == a.rows))


def phase_security():
    # 1. A member (no run-custom-code) cannot run code at all.
    try:
        MH, _ = login(a.member_email, a.member_password)
        status, body, *_ = run(state["query"], code_for(Q3, 10), headers=MH)
        member = status
    except SystemExit as e:
        member = f"login failed: {e}"
    # 2. The key never appears in a log line, an API response, or the database in clear.
    key = os.environ.get("TYPESAFE_API_KEY", "")
    in_log = 0
    if key and os.path.exists(a.log_path):
        with open(a.log_path, errors="ignore") as f:
            in_log = sum(1 for line in f if key in line)
    provs = c.get("/api/llm/providers", headers=H).text
    con = sqlite3.connect(a.db_path)
    try:
        dump = "\n".join(str(r) for r in con.execute("SELECT api_key, api_secret, additional_config, extra_secrets FROM llm_providers"))
        cache_dump = "\n".join(str(r) for r in con.execute(
            "SELECT spec_hash, value_hash, answer FROM llm_answer_cache LIMIT 2000"))
    finally:
        con.close()
    emit("security", member_run_status=member, key_in_backend_log=in_log,
         key_in_providers_api=(key in provs) if key else None, key_in_db_clear=(key in dump) if key else None,
         ticket_text_in_cache_table=("Order #" in cache_dump))


PHASES = {
    "setup": phase_setup,
    "big": lambda: timed("big", Q3, a.rows, expect_requests=a.rows),
    "again": lambda: timed("again", Q3, a.rows, expect_requests=0),
    "plus1": lambda: timed("plus1", Q4, a.rows, expect_requests=a.rows),
    "many": lambda: timed("many", QMANY, 1000, expect_requests=1000),
    "stop": phase_stop,
    "restart": lambda: timed("restart", Q4, a.rows, expect_requests=0),
    "security": phase_security,
}

for p in a.phases.split(","):
    # Tokens are short-lived and a 30k-row phase takes minutes: log in per phase.
    H, ORG = login(a.email, a.password)
    PHASES[p.strip()]()
