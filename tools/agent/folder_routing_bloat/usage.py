import sqlite3, json, sys
rid = json.load(open(sys.argv[1]))["report_id"]; db = sqlite3.connect("db/agent.db")
G = 0
for ae, ti, tc in db.execute("select id,turn_index,tool_count from agent_executions where report_id=? order by created_at", (rid,)).fetchall():
    rows = db.execute("select prompt_tokens, cache_read_tokens, cache_creation_tokens from llm_usage_records where agent_execution_id=? and scope='planner' order by created_at", (ae,)).fetchall()
    tot = [sum(r) for r in rows]; G += sum(tot)
    allin = db.execute("select sum(prompt_tokens+cache_read_tokens+cache_creation_tokens) from llm_usage_records where agent_execution_id=?", (ae,)).fetchone()[0]
    print(f"turn {ti}: tools={tc} planner_steps={len(rows)} planner_in={sum(tot)} all_llm_in={allin} cache_write={sum(r[2] for r in rows)}")
    print("   per-step input:", tot)
    for tn, args, rs in db.execute("select tool_name, arguments_json, length(result_summary) from tool_executions where agent_execution_id=? order by started_at", (ae,)):
        if tn in ("search_agents","describe_tables","set_report_agents"): print(f"     {tn} summary_chars={rs} {(args or '')[:110]}")
print("planner input total", G)
