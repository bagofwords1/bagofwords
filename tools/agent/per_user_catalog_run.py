#!/usr/bin/env python3
"""Run the per-user sign-in loop end to end: members and an admin, through the UI.

    cd backend && uv run python ../tools/agent/per_user_catalog_run.py <outDir> [--only NAME ...]

Needs the stack, Haiku (or any LLM), both mock servers and
per_user_catalog_setup.py's agents (ids read from --agents). Every scenario
drives per_user_catalog_ui.mjs as a real person, then snapshots the database
(per_user_catalog_monitor.py) and the backend log lines about indexing, so
each step's evidence sits next to its screenshots.

The mock identities are throwaway lab logins (see the mocks' USERS/TOKENS).
"""
import argparse
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/agent"))
from per_user_catalog_setup import _jira_token, _mock, _sharepoint_password  # noqa: E402

# The mocks' own lab identities, read from the mocks rather than copied here.
JIRA_ALICE_PAT = _jira_token("alice")
JIRA_BOB_PASSWORD = _mock("tools/jira/mock_jira_server.py", "mock_jira_server").USERS["bob"]["password"]


def scenarios(agents):
    jira = agents["jira"]["connection_id"]
    sp = agents["sharepoint"]["connection_id"]
    jira_q = "How many Jira issues are in each project I can see? Use the Jira agent."
    sp_q = ("Which SharePoint lists can I see on the SharePoint Lists agent? "
            "Just list their names from the catalog; do not query them.")
    return [
        {"name": "alice-signs-in-and-asks-jira", "email": "alice@example.com", "reset": True,
         "signin": [
             {"tag": "jira", "connectionId": jira, "authModeLabel": "token",
              "credentials": [["access token", JIRA_ALICE_PAT]]},
             {"tag": "sharepoint", "connectionId": sp,
              "credentials": [["user", "CORP\\dana"], ["password", _sharepoint_password("dana")]]},
         ],
         "question": jira_q, "expect": ["OPS", "HR", "SEC"], "forbid": []},
        {"name": "alice-asks-sharepoint", "email": "alice@example.com",
         "question": sp_q, "expect": ["Salaries", "Expenses"], "forbid": []},
        {"name": "bob-signs-in-and-asks-jira", "email": "bob@example.com", "reset": True,
         "signin": [
             {"tag": "jira", "connectionId": jira, "authModeLabel": "user ?name|password",
              "credentials": [["user", "bob"], ["password", JIRA_BOB_PASSWORD]]},
             {"tag": "sharepoint", "connectionId": sp,
              "credentials": [["user", "CORP\\noa"], ["password", _sharepoint_password("noa")]]},
         ],
         "question": jira_q, "expect": ["OPS", "HR"], "forbid": [r"\bSEC\b", "Security"]},
        {"name": "bob-asks-sharepoint", "email": "bob@example.com",
         "question": sp_q, "expect": ["Expenses"], "forbid": ["Salaries"]},
        {"name": "admin-asks-jira", "email": "admin@example.com",
         "question": jira_q, "expect": ["OPS", "HR"], "forbid": [r"\bSEC\b"]},
        {"name": "admin-asks-sharepoint", "email": "admin@example.com",
         "question": sp_q, "expect": ["Salaries"], "forbid": []},
        # Catch-up: bob keeps his sign-in but his catalog is gone (saved before
        # sign-in indexed, or the run failed). His question queues his catalog
        # run in the background (checked in the database: a sign_in run of his,
        # created after he asked) and is answered from his own data. The agent
        # is told the catalog is indexing; with a catalog this small the run
        # is done before its next step, so it usually just answers.
        {"name": "bob-catalog-missing-is-indexed-by-his-question", "email": "bob@example.com",
         "forget_catalog": True, "expect_new_runs_for": "bob@example.com",
         "question": jira_q, "expect": ["OPS", "HR"], "forbid": [r"\bSEC\b"]},
        {"name": "bob-asks-again-after-indexing", "email": "bob@example.com",
         "question": jira_q, "expect": ["OPS", "HR"], "forbid": [r"\bSEC\b"]},
    ]


def reset(db_path, email, keep_credentials=False):
    db = sqlite3.connect(db_path)
    uid = db.execute("select id from users where email=?", (email,)).fetchone()[0]
    if not keep_credentials:
        db.execute("delete from user_connection_credentials where user_id=?", (uid,))
        db.execute("delete from user_data_source_credentials where user_id=?", (uid,))
    db.execute("delete from user_data_source_columns where user_data_source_table_id in "
               "(select id from user_data_source_tables where user_id=?)", (uid,))
    db.execute("delete from user_data_source_tables where user_id=?", (uid,))
    db.execute("delete from connection_indexings where user_id=?", (uid,))
    db.commit()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--agents", default=os.environ.get("AGENTS_JSON", "agents.json"))
    p.add_argument("--db", default="db/agent.db")
    p.add_argument("--backend-log", default="/tmp/bow-agent/backend.log")
    p.add_argument("--only", nargs="*")
    args = p.parse_args()
    agents = json.load(open(args.agents))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for sc in scenarios(agents):
        if args.only and sc["name"] not in args.only:
            continue
        d = out / sc["name"]
        d.mkdir(exist_ok=True)
        if sc.get("reset"):
            reset(args.db, sc["email"])
        if sc.get("forget_catalog"):
            reset(args.db, sc["email"], keep_credentials=True)
        log_start = pathlib.Path(args.backend_log).stat().st_size
        t0 = time.time()
        proc = subprocess.run(["node", str(ROOT / "tools/agent/per_user_catalog_ui.mjs"), str(d)],
                              cwd=ROOT / "frontend", env={**os.environ, "SCENARIO": json.dumps(sc)},
                              capture_output=True, text=True, timeout=900)
        (d / "driver.txt").write_text(proc.stdout + proc.stderr)
        time.sleep(2)
        snap = subprocess.run([sys.executable, str(ROOT / "tools/agent/per_user_catalog_monitor.py"), "--db", args.db],
                              capture_output=True, text=True)
        (d / "db.json").write_text(snap.stdout)
        with open(args.backend_log, "rb") as f:
            f.seek(log_start)
            lines = f.read().decode("utf-8", "replace").splitlines()
        keep = [l for l in lines if any(k in l for k in (
            "indexing", "sign_in", "schema_context", "catalog sync", "my-credentials", "overlay", "ERROR", "Traceback"))]
        (d / "backend.txt").write_text("\n".join(keep) + "\n")
        ok = proc.returncode == 0
        if sc.get("expect_new_runs_for"):
            started = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t0))
            runs = [r for r in json.loads(snap.stdout)["runs"]
                    if r["scope"] == sc["expect_new_runs_for"] and r["trigger"] == "sign_in" and r["created"] >= started]
            print(f"   runs queued by the question: {len(runs)} "
                  + ", ".join(f'{r["connection"].split(" ")[0]}={r["status"]}/{r["items"]}' for r in runs))
            ok = ok and len(runs) >= 1 and all(r["status"] == "completed" for r in runs)
        results.append({"scenario": sc["name"], "pass": ok, "seconds": round(time.time() - t0)})
        print(("PASS " if ok else "FAIL ") + sc["name"], flush=True)
        print("   " + "\n   ".join(l for l in proc.stdout.splitlines() if "answer:" in l or "POST" in l or "FAIL" in l))
    (out / "results.json").write_text(json.dumps(results, indent=1))
    sys.exit(0 if all(r["pass"] for r in results) else 1)


if __name__ == "__main__":
    main()
