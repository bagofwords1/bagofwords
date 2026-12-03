import json, glob, os, re, sys, hashlib
files = sorted(glob.glob(sys.argv[1] + "/*.json"))
def txt(c):
    if isinstance(c, str): return c
    out = []
    for p in c or []:
        if p.get("type") == "text": out.append(p["text"])
        elif p.get("type") == "tool_result": out.append(txt(p.get("content")))
        elif p.get("type") == "tool_use": out.append(json.dumps(p.get("input")))
    return "\n".join(out)
T = lambda s: len(s) // 4  # rough tokens
for f in files:
    b = json.load(open(f))
    tools = b.get("tools") or []
    if len(tools) < 10: continue  # planner calls carry the big tool list
    sys_t = txt(b.get("system") if isinstance(b.get("system"), list) else [{"type":"text","text":b.get("system") or ""}])
    msgs = b["messages"]
    parts = []
    for i, m in enumerate(msgs):
        c = m["content"] if isinstance(m["content"], list) else [{"type":"text","text":m["content"]}]
        for p in c:
            kind = p.get("type"); s = txt([p])
            name = ""
            if kind == "tool_result":
                name = id2name.get(p.get("tool_use_id"), "?")
            if kind == "tool_use": id2name = globals().setdefault("id2name", {}); id2name[p["id"]] = p["name"]; name = p["name"]
            parts.append((i, m["role"], kind, name, s))
    globals().setdefault("id2name", {})
    total = T(sys_t) + T(json.dumps(tools)) + sum(T(p[4]) for p in parts)
    print(f"\n### {os.path.basename(f)} ~{total} tok | system {T(sys_t)} | tools({len(tools)}) {T(json.dumps(tools))} | msgs {len(msgs)}")
    for i, role, kind, name, s in parts:
        if T(s) < 300: continue
        tags = re.findall(r"<(available_agents|agent |data_source|instructions|schemas|folder_routing|tables_index|table )", s)
        cnt = {}
        for t in tags: cnt[t.strip()] = cnt.get(t.strip(), 0) + 1
        print(f"   msg{i} {role}/{kind} {name} ~{T(s)} tok tags={cnt}")
