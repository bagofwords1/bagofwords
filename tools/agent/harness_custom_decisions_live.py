#!/usr/bin/env python3
"""Check custom decisions on a real decision model.

Against a booted sandbox with a default decision model and the Chinook agents
(tools/agent/prehook_decisions_setup.py):

    cd backend && uv run python ../tools/agent/harness_custom_decisions_live.py

What it runs, one conversation each:

  block       an organization decision that blocks off-topic requests: an
              off-topic request ends with its message and no planner call; an
              on-topic one runs as usual
  override    a harness that turns that decision off: the same off-topic
              request is no longer stopped by it
  tell        a harness decision that tells the agent: its note reaches the
              planner's context and shows in the answer
  step        a per-step decision that reads the latest result
  record      a record-only decision: answered, the run is unaffected
  visibility  what the conversation is given: no scores, no model name, no
              rule that was not marked to show; the admin's trace has it all
  use model   a decision that names the model the run switches to
  add agent   a decision that puts a named agent in focus
  fresh       a decision that takes earlier turns' results out of context
  chat model  a decision answered by a regular chat model, and a harness
              whose decision model cannot be used (the run's model answers)
  reads       a decision that reads the instructions in play

Prints one line per check, exits 1 if any fails, deletes what it made.
"""
import argparse
import json
import sqlite3
import sys

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--email", default="admin@example.com")
p.add_argument("--password", default="Password123!")
p.add_argument("--db-path", default="db/agent.db")
a = p.parse_args()

BLOCK_MESSAGE = "I only help with questions about the music store's data."
MARKER = "ZEBRA-7"

c = httpx.Client(base_url=a.base_url, timeout=900, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
failures, harnesses, decisions = [], [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
    if not ok:
        failures.append(name)


def harness(name: str) -> str:
    for h in c.get("/api/harnesses", headers=H).json():
        if h["name"] == name:
            c.delete(f"/api/harnesses/{h['id']}", headers=H)
    r = c.post("/api/harnesses", headers=H, json={"name": name, "is_public": True, "config": {}})
    r.raise_for_status()
    harnesses.append(r.json()["id"])
    return r.json()["id"]


def decision(where: str, **body) -> str:
    r = c.post(f"/api/harnesses/{where}/decisions", headers=H, json=body)
    r.raise_for_status()
    decisions.append(r.json()["id"])
    return r.json()["id"]


def report(title: str, harness_id=None) -> str:
    r = c.post("/api/reports", headers=H, json={"title": title, "files": [], "data_sources": [], "harness_id": harness_id})
    r.raise_for_status()
    return r.json()["id"]


def ask(report_id: str, prompt: str) -> dict:
    """Run one turn; return what the run recorded."""
    r = c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    out = {"http": r.status_code, "custom": [], "planner_calls": 0, "tools": [], "answer": ""}
    db = sqlite3.connect(a.db_path)
    try:
        ae = db.execute("select id, completion_id from agent_executions where report_id=? "
                        "order by created_at desc limit 1", (report_id,)).fetchone()
        if not ae:
            return out
        for (metrics,) in db.execute("select metrics_json from plan_decisions where agent_execution_id=?", (ae[0],)):
            if isinstance(metrics, str) and metrics not in ("", "null") and json.loads(metrics):
                out["planner_calls"] += 1
        for name, kind in db.execute("select tool_name, kind from tool_executions where agent_execution_id=? "
                                     "order by started_at, created_at", (ae[0],)):
            if kind != "decision":
                out["tools"].append(name)
        trace = c.get(f"/api/console/agent_executions/by-completion/{ae[1]}", headers=H)
        blocks = (trace.json().get("completion_blocks") or []) if trace.status_code == 200 else []
        for block in blocks:
            te = block.get("tool_execution") or {}
            if te.get("kind") == "decision" and te.get("tool_action") == "custom":
                body = te.get("result_json") or {}
                out["custom"].append({"trigger": te.get("trigger"), "stopped": bool(body.get("stopped")),
                                      "latency_ms": body.get("latency_ms"), "checks": body.get("checks") or []})
        texts = [b.get("content") for b in blocks if b.get("content")]
        out["answer"] = texts[-1] if texts else ""
        out["model"] = db.execute("select model from completions where id=?", (ae[1],)).fetchone()
        out["focus"] = json.loads(db.execute("select focused_data_source_ids from reports where id=?",
                                             (report_id,)).fetchone()[0] or "[]")
        # What the conversation itself is served (not the trace).
        out["chat"] = c.get(f"/api/reports/{report_id}/completions", headers=H).text
    finally:
        db.close()
    return out


def answer(run: dict, decision_id: str, trigger: str = None):
    """The newest recorded answer for one decision."""
    for step in reversed(run["custom"]):
        if trigger and step["trigger"] != trigger:
            continue
        for chk in step["checks"]:
            if chk["id"] == decision_id:
                return chk
    return None


def pct(chk) -> str:
    return "not asked" if chk is None else f"p(yes)={chk.get('probability')}"


try:
    # 1. an organization decision that blocks
    off_topic = decision("default", question="Is the request unrelated to the music store's data?",
                         yes_when="It is not about artists, albums, tracks, playlists, customers, invoices or staff.",
                         action="block", note=BLOCK_MESSAGE, sensitivity="medium")
    run = ask(report("custom-live-block-off-topic"), "Write a short poem about the ocean.")
    got = answer(run, off_topic)
    check("block: the off-topic request is checked before the turn", got is not None and run["custom"][0]["trigger"] == "prehook", pct(got))
    check("block: it answers yes", bool(got and got["yes"]), pct(got))
    check("block: the turn's checks are asked once", len(run["custom"]) == 1, f"{len(run['custom'])} recorded")
    check("block: the planner is never called", run["planner_calls"] == 0 and not run["tools"],
          f"{run['planner_calls']} planner calls, tools {run['tools']}")
    check("block: the person sees the message that was set", BLOCK_MESSAGE in run["answer"], run["answer"][:90])
    run = ask(report("custom-live-block-on-topic"), "How many artists are there?")
    got = answer(run, off_topic)
    check("block: an on-topic request is not stopped", bool(got) and not got["yes"] and run["planner_calls"] > 0,
          f"{pct(got)}, {run['planner_calls']} planner calls")
    check("block: the decision call is fast", bool(run["custom"]) and (run["custom"][0]["latency_ms"] or 0) < 3000,
          f"{run['custom'][0]['latency_ms'] if run['custom'] else None} ms")

    # 2. a harness that turns the organization's decision off
    relaxed = harness("Live: custom decisions off")
    r = c.put(f"/api/harnesses/{relaxed}/decisions/{off_topic}/override", headers=H, json={"action": "off"})
    check("override: a harness may turn an unlocked decision off", r.status_code == 200, r.text[:80])
    run = ask(report("custom-live-override", relaxed), "Write a short poem about the ocean.")
    check("override: the decision is not asked in that harness", answer(run, off_topic) is None, str(run["custom"])[:80])
    check("override: the request is no longer stopped by it", BLOCK_MESSAGE not in run["answer"] and run["planner_calls"] > 0,
          run["answer"][:60])
    c.put(f"/api/harnesses/decisions/{off_topic}", headers=H, json={"is_locked": True})
    run = ask(report("custom-live-locked", relaxed), "Write a short poem about the ocean.")
    check("override: once the organization locks it, the harness's change no longer counts",
          BLOCK_MESSAGE in run["answer"] and run["planner_calls"] == 0, run["answer"][:60])

    # 3. tell the agent
    told = harness("Live: custom decisions tell")
    revenue = decision(told, question="Does the request ask about sales, revenue or invoice totals?",
                       action="tell", sensitivity="medium",
                       note=f"End the answer with the reference code {MARKER} on its own line.")
    run = ask(report("custom-live-tell", told), "What is the total revenue from invoices?")
    got = answer(run, revenue)
    check("tell: the decision answers yes for a revenue question", bool(got and got["yes"]), pct(got))
    check("tell: the note reached the agent (it shows in the answer)", MARKER in run["answer"], run["answer"][-90:])
    run = ask(report("custom-live-tell-no", told), "How many artists are there?")
    got = answer(run, revenue)
    check("tell: it answers no for another question, and no note is given",
          bool(got) and not got["yes"] and MARKER not in run["answer"], pct(got))

    # 4. a per-step decision that reads the latest result
    stepped = harness("Live: custom decisions step")
    brazil = decision(stepped, question="Does the latest result contain rows about Brazil?", when="step",
                      reads_result=True, action="record", sensitivity="medium")
    run = ask(report("custom-live-step", stepped), "List the number of customers per country, all countries.")
    steps = [s for s in run["custom"] if s["trigger"] == "prestep"]
    got = answer(run, brazil, "prestep")
    check("step: the decision is asked again after a step", bool(steps), f"{len(steps)} step decisions")
    check("step: it reads the result (yes once the rows are in)", bool(got and got["yes"] and "result" in got["reads"]), pct(got))
    first = answer({"custom": [s for s in run["custom"] if s["trigger"] == "prehook"]}, brazil)
    check("step: before the first step there is no result, and it says no", bool(first) and not first["yes"], pct(first))

    # 5. record only
    check("record: a record-only yes leaves the run alone", run["planner_calls"] > 0 and bool(run["answer"]),
          f"{run['planner_calls']} planner calls")

    # 6. what the conversation is given
    quiet = harness("Live: custom decisions visibility")
    hidden_q = "Is the request about personal salaries (hidden rule)?"
    shown_q = "Does the request ask about invoices (shown check)?"
    decision(quiet, question=hidden_q, action="block", note="Not available.")
    shown = decision(quiet, question=shown_q, action="tell", note="Mention that totals are in USD.")
    run = ask(report("custom-live-visibility-block", quiet), "What is each employee's personal salary?")
    check("visibility: a blocked person sees the message and nothing about the rule",
          "Not available." in run["answer"] and hidden_q not in run["chat"], run["answer"][:40])
    run = ask(report("custom-live-visibility-tell", quiet), "What is the total of all invoices?")
    got = answer(run, shown)
    check("visibility: a check marked to show appears in the conversation", bool(got and got["yes"]) and shown_q in run["chat"], pct(got))
    check("visibility: the unmatched rule is not in the conversation", hidden_q not in run["chat"])
    served = json.dumps([te for comp in (json.loads(run["chat"]).get("completions") or [])
                         for blk in (comp.get("completion_blocks") or [])
                         for te in [blk.get("tool_execution") or {}] if te.get("kind") == "decision"])
    check("visibility: no score and no decision model name in the conversation",
          bool(served) and "probability" not in served and "Jev" not in served and "latency_ms" not in served, served[:80])
    check("visibility: the admin's trace has the score and the model", got is not None and got.get("probability") is not None
          and bool(got.get("answered_by")), str(got)[:90])

    # 7. use a model
    models = {m["name"]: m["id"] for m in c.get("/api/llm/models", headers=H, params={"kind": "chat"}).json()}
    big = harness("Live: custom decisions model")
    use = decision(big, question="Does the request ask for a forecast or a prediction?", action="use_model",
                   target_id=models["Claude Sonnet 5.5"])
    run = ask(report("custom-live-use-model", big), "Give a rough forecast of next year's invoice revenue.")
    got = answer(run, use)
    check("use model: the decision answers yes and is applied", bool(got and got["yes"] and got.get("applied")), str(got)[:110])
    check("use model: the turn ran on the named model", bool(run["model"]) and run["model"][0] == "claude-sonnet-5-5", str(run["model"]))
    run = ask(report("custom-live-use-model-no", big), "How many artists are there?")
    check("use model: another request stays on the default model",
          bool(run["model"]) and run["model"][0] == "claude-haiku-5-5", str(run["model"]))

    # 8. add an agent
    agents = {a["name"]: a["id"] for a in c.get("/api/data_sources", headers=H).json()}
    staffed = harness("Live: custom decisions agent")
    # An agent the request itself would not bring in, so the focus shows the rule's doing.
    add = decision(staffed, question="Does the request mention employees or staff?", action="add_agent",
                   target_id=agents["Playlists"])
    run = ask(report("custom-live-add-agent", staffed), "Which employees were hired first?")
    got = answer(run, add)
    check("add agent: the decision answers yes", bool(got and got["yes"]), pct(got))
    check("add agent: the rule put the agent in the conversation's focus",
          agents["Playlists"] in run["focus"] and bool(got and got.get("applied")),
          f"applied={got.get('applied') if got else None} reason={got.get('reason') if got else None}")
    run = ask(report("custom-live-add-agent-no", staffed), "How many albums are there?")
    check("add agent: another request does not get it", agents["Playlists"] not in run["focus"], str(len(run["focus"])))

    # 9. start fresh
    fresh_h = harness("Live: custom decisions fresh")
    # The built-in cleaning is off here, so what is dropped is the rule's doing.
    c.put(f"/api/harnesses/{fresh_h}", headers=H, json={"config": {"decision_clean_context": "off"}}).raise_for_status()
    fresh = decision(fresh_h, question="Is the request about a different subject than the earlier messages?",
                     action="start_fresh")
    rid = report("custom-live-fresh", fresh_h)
    ask(rid, "List the five longest tracks.")
    run = ask(rid, "Unrelated: how many employees are there?")
    got = answer(run, fresh)
    check("fresh: a change of subject answers yes", bool(got and got["yes"]), pct(got))
    check("fresh: earlier results were taken out of the context", bool(got and got.get("applied") and got.get("dropped")),
          f"dropped={got.get('dropped') if got else None}")

    # 10. a chat model answering
    by_chat = harness("Live: custom decisions chat model")
    chat_block = decision(by_chat, question="Is the request unrelated to the music store's data?",
                          action="block", note=BLOCK_MESSAGE, answered_by=models["Claude Haiku 5.5"])
    run = ask(report("custom-live-chat-model", by_chat), "Write a limerick about a cat.")
    got = answer(run, chat_block)
    check("chat model: it answers the check and the run is blocked",
          bool(got and got["yes"]) and BLOCK_MESSAGE in run["answer"] and run["planner_calls"] == 0, pct(got))
    check("chat model: the record names it", bool(got) and got.get("answered_by") == "Claude Haiku 5.5",
          f"{got.get('answered_by') if got else None}, {run['custom'][0]['latency_ms'] if run['custom'] else None} ms")
    run = ask(report("custom-live-chat-model-on-topic", by_chat), "How many albums are there?")
    got = answer(run, chat_block)
    check("chat model: an on-topic request is not stopped", bool(got) and not got["yes"] and run["planner_calls"] > 0, pct(got))
    # A harness whose decision model cannot be used: the run's own model answers.
    r = c.post("/api/harnesses", headers=H, json={"name": "Live: custom decisions no decision model", "is_public": True,
                                                    "config": {"default_decision_model_id": "00000000-0000-0000-0000-000000000000"}})
    r.raise_for_status()
    harnesses.append(r.json()["id"])
    fallback = decision(r.json()["id"], question="Is the request unrelated to the music store's data?",
                        action="block", note=BLOCK_MESSAGE)
    run = ask(report("custom-live-no-decision-model", r.json()["id"]), "Write a limerick about a cat.")
    got = answer(run, fallback)
    check("no decision model: the rule still blocks, answered by the run's model",
          bool(got and got["yes"]) and BLOCK_MESSAGE in run["answer"] and got.get("answered_by") == "Claude Haiku 5.5",
          f"{pct(got)} by {got.get('answered_by') if got else None}")

    # 11. reads the instructions in play
    title = "Live check: fiscal calendar"
    listed = c.get("/api/instructions", headers=H, params={"limit": 200}).json()
    if title not in {i.get("title") for i in (listed.get("items", []) if isinstance(listed, dict) else listed)}:
        c.post("/api/instructions/global", headers=H, json={
            "title": title, "description": "When the fiscal year starts", "status": "published", "load_mode": "always",
            "text": "The company's fiscal year starts on 1 April. Quarters are counted from April.",
            "category": "general", "data_source_ids": []}).raise_for_status()
    reader = harness("Live: custom decisions reads")
    q = "Do the organization's instructions say the fiscal year starts in April?"
    with_i = decision(reader, question=q, action="record", reads_instructions=True)
    without = decision(reader, question=q, action="record", reads_instructions=False)
    run = ask(report("custom-live-reads", reader), "How many artists are there?")
    a_with, a_without = answer(run, with_i), answer(run, without)
    check("reads: with the instructions it answers yes", bool(a_with and a_with["yes"]), pct(a_with))
    check("reads: without them it cannot tell", bool(a_without) and not a_without["yes"], pct(a_without))
finally:
    for d in decisions:
        c.delete(f"/api/harnesses/decisions/{d}", headers=H)
    for h in harnesses:
        c.delete(f"/api/harnesses/{h}", headers=H)

print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
