import json, glob, re, collections, sys
def texts(b):
    for m in b["messages"]:
        c = m["content"]
        if isinstance(c, str): yield c; continue
        for p in c:
            if p.get("type") == "text": yield p["text"]
            elif p.get("type") == "tool_result":
                cc = p.get("content"); cc = cc if isinstance(cc, str) else "".join(x.get("text", "") for x in cc)
                try: yield json.loads(cc).get("summary", cc)
                except Exception: yield cc
for tag, d in zip(sys.argv[1::2], sys.argv[2::2]):
    out = []
    for f in sorted(glob.glob(d + "/*.json")):
        b = json.load(open(f))
        if len(b.get("tools") or []) < 40: continue
        c = collections.Counter(n for t in texts(b) for n in re.findall(r'<data_source name="([^"]+)"', t))
        out.append(f"{max(c.values()) if c else 0}x/{len(c)}")
    print(f"{tag:7s} max copies of one agent's schema / agents with schema, per request:", " ".join(out))
