"""Drive a real training-mode chat that moves evals between suites, then check
the result through the HTTP API (not the chat's own claim).

    cd backend && uv run python ../docs/feedback-loops/eval-suite-moves-chat/chat_loop.py <label>

Needs: stack up, admin@example.com, the Music Store demo agent, a suite
"Music Store checks" holding "Sample question #1..#24" + "How many artists...".
Writes <label>.json next to this file.
"""
import json, os, sys, time, pathlib
import httpx

LABEL = sys.argv[1] if len(sys.argv) > 1 else "after"
OUT = pathlib.Path(__file__).with_name(f"{LABEL}.json")
c = httpx.Client(base_url="http://localhost:8000", timeout=1200, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": "admin@example.com", "password": "Password123!"}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

ds = next(d for d in c.get("/api/data_sources", headers=H).json() if d["name"] == "Music Store")
suites = c.get("/api/tests/suites?limit=100&scope=global", headers=H).json()
source = next(s for s in suites if s["name"] == "Music Store checks")
# A fresh, EMPTY destination each run: the case nothing could name before.
dest_name = f"Genre questions {LABEL}"
dest = c.post("/api/tests/suites", headers=H, json={"name": dest_name}).json()
new_name = f"Artist checks {LABEL}"

def cases_by_name():
    return {x["name"]: x for x in c.get(f"/api/tests/cases?limit=500", headers=H).json()}

# Reset: everything back in the source suite.
for case in cases_by_name().values():
    if case["suite_id"] != source["id"] and (case["name"].startswith("Sample question") or case["name"].startswith("How many artists")):
        c.patch(f"/api/tests/cases/{case['id']}", headers=H, json={"suite_id": source["id"]})

report = c.post("/api/reports", headers=H, json={"title": f"suite moves {LABEL}", "files": [], "data_sources": [ds["id"]], "mode": "training"}).json()

def ask(prompt):
    t0 = time.monotonic()
    r = c.post(f"/api/reports/{report['id']}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "mode": "training", "widget_id": None, "step_id": None, "mentions": [{}]}})
    return r.status_code, round(time.monotonic() - t0, 1)

prompts = [
    f"Move the evals 'Sample question #1' through 'Sample question #5' into the '{dest_name}' suite.",
    f"Now create a new suite called '{new_name}' and move the eval that asks how many artists are in the store into it.",
]
turns = [ask(p) for p in prompts]

listing = c.get(f"/api/reports/{report['id']}/completions", headers=H).json()
items = listing if isinstance(listing, list) else listing.get("completions") or []
tools, answers = [], []
for comp in items:
    for b in comp.get("completion_blocks") or []:
        te = b.get("tool_execution")
        if te:
            tools.append({"tool": te.get("tool_name"), "status": te.get("status"),
                          "args": te.get("arguments_json"), "result": (te.get("result_json") or {})})
        if comp.get("role") != "user" and b.get("content"):
            answers.append(b["content"][:400])

now = cases_by_name()
all_suites = {s["id"]: s["name"] for s in c.get("/api/tests/suites?limit=100&scope=global", headers=H).json()}
all_suites.update({s["id"]: s["name"] for s in c.get(f"/api/tests/suites?limit=100&data_source_id={ds['id']}", headers=H).json()})
want_moved = [f"Sample question #{i}:" for i in range(1, 6)]
state = {n: all_suites.get(x["suite_id"], x["suite_id"]) for n, x in now.items()
         if n.startswith("Sample question #") or n.startswith("How many artists")}
moved_ok = sorted(n for n, s in state.items() if s == dest_name)
artist_suite = next((s for n, s in state.items() if n.startswith("How many artists")), None)
summary = {
    "label": LABEL, "report_id": report["id"], "turns": turns,
    "tool_calls": [(t["tool"], t["status"]) for t in tools],
    "cases_in_dest": moved_ok,
    "expected_in_dest": [n for n in state if any(n.startswith(w) for w in want_moved)],
    "artist_case_suite": artist_suite, "expected_artist_suite": new_name,
    "answers": answers[-4:],
}
OUT.write_text(json.dumps({"summary": summary, "tools": tools}, indent=2, default=str))
print(json.dumps(summary, indent=2, default=str))
