import json, glob, sqlite3, sys, re
caps, runf = sys.argv[1], sys.argv[2]
rid = json.load(open(runf))["report_id"]; db = sqlite3.connect("db/agent.db")
real = [sum(r) for r in db.execute("select u.prompt_tokens,u.cache_read_tokens,u.cache_creation_tokens from llm_usage_records u join agent_executions a on a.id=u.agent_execution_id where a.report_id=? and u.scope='planner' order by u.created_at", (rid,))]
def txt(p):
    if p.get("type") == "text": return p["text"]
    if p.get("type") == "tool_result":
        c = p.get("content"); return c if isinstance(c, str) else "".join(x.get("text", "") for x in c)
    if p.get("type") == "tool_use": return json.dumps(p.get("input"))
    return ""
reqs = []
for f in sorted(glob.glob(caps + "/*.json")):
    b = json.load(open(f))
    if len(b.get("tools") or []) >= 10: reqs.append(b)
print(f"{'step':>4} {'real_in':>8} {'est_total':>9} {'fixed(sys+tools)':>16} {'ctx_schema':>10} {'search_results(in-run)':>22} {'routing_share':>13}")
T = lambda s: len(s) / 4
agg_real = agg_route = 0
for i, (b, r) in enumerate(zip(reqs, real)):
    sysT = T(json.dumps(b.get("system"))); toolsT = T(json.dumps(b["tools"]))
    m0 = "".join(txt(p) for p in (b["messages"][0]["content"] if isinstance(b["messages"][0]["content"], list) else [{"type":"text","text":b["messages"][0]["content"]}]))
    s = m0.find("<data_source"); ctx_schema = T(m0[s:m0.rfind("</data_source>")]) if s >= 0 else 0
    ids = {}; sr = 0
    for m in b["messages"]:
        for p in (m["content"] if isinstance(m["content"], list) else []):
            if p.get("type") == "tool_use": ids[p["id"]] = p["name"]
            if p.get("type") == "tool_result" and ids.get(p["tool_use_id"]) == "search_agents" and T(txt(p)) > 1500: sr += T(txt(p))
    tot = sysT + toolsT + sum(T(txt(p)) for m in b["messages"] for p in (m["content"] if isinstance(m["content"], list) else [{"type":"text","text":m["content"]}]))
    share = (ctx_schema + sr) / tot
    agg_real += r; agg_route += r * share
    print(f"{i+1:>4} {r:>8} {tot:>9.0f} {sysT+toolsT:>16.0f} {ctx_schema:>10.0f} {sr:>22.0f} {share:>12.0%}")
print(f"planner input {agg_real}, of which schema/routing ≈ {agg_route:.0f} ({agg_route/agg_real:.0%})")
