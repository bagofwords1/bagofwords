#!/usr/bin/env python3
"""DB-level check for the sub-agent scope loop (docs/feedback-loops/sub-agent-scope.md).

For every sub-agent run on the given reports:
  * its recorded scope (agent_ids_json / folder_ids_json),
  * the agents its execution was exposed to (execution_exposed_agents),
  * the agent ids any of its tool calls named,
and PASS when exposure and tool calls stay inside the recorded scope.

    cd backend && uv run python ../tools/agent/check_sub_agent_scope.py --db db/agent.db <report_id> [...]
"""
import argparse
import json
import re
import sqlite3
import sys

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="db/agent.db")
    ap.add_argument("reports", nargs="+")
    a = ap.parse_args()
    con = sqlite3.connect(a.db)
    names = dict(con.execute("select id, name from data_sources"))
    ok = True
    for rid in a.reports:
        runs = con.execute(
            "select title, status, agent_ids_json, folder_ids_json, child_execution_id from sub_agent_runs where report_id=?",
            (rid,)).fetchall()
        print(f"report {rid}: {len(runs)} sub-agent(s)")
        for title, status, aj, fj, exe in runs:
            scope = set((json.loads(aj) if aj else None) or [])
            exposed = {r[0] for r in con.execute(
                "select agent_id from execution_exposed_agents where execution_id=?", (exe,))}
            touched = set()
            for (args,) in con.execute("select arguments_json from tool_executions where agent_execution_id=?", (exe,)):
                touched |= {u for u in UUID.findall(args or "") if u in names}
            agents_only = lambda ids: {i for i in ids if i in names}  # noqa: E731
            bad_exposed = agents_only(exposed) - scope if scope else set()
            bad_touched = touched - scope if scope else set()
            verdict = "PASS" if not (bad_exposed or bad_touched) else "FAIL"
            ok &= verdict == "PASS"
            fmt = lambda ids: sorted(names.get(i, i) for i in ids)  # noqa: E731
            print(f"  [{verdict}] {title} ({status})\n"
                  f"      scope:   {fmt(scope) or 'parent scope (not narrowed)'}  folders={(json.loads(fj) if fj else None) or []}\n"
                  f"      exposed: {fmt(agents_only(exposed))}\n"
                  f"      touched: {fmt(touched)}")
            if bad_exposed or bad_touched:
                print(f"      OUTSIDE SCOPE: exposed={fmt(bad_exposed)} touched={fmt(bad_touched)}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
