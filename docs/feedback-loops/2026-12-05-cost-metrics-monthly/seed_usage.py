"""Loop B: seed LLM usage rows into the running sandbox's SQLite DB.

No public API writes usage without calling a real LLM (no key in this sandbox),
so a provider, two models and usage rows are inserted directly. Same records
as the Loop A test (Sep + Nov 2026, nothing in Oct, edge-of-month timestamps).
"""
import json, sqlite3, sys, uuid
db, org_id = sys.argv[1], sys.argv[2]
c = sqlite3.connect(db)
now = "2026-12-05 00:00:00"
def ins(table, **kw):
    kw.setdefault("id", str(uuid.uuid4())); kw.setdefault("created_at", now); kw.setdefault("updated_at", now)
    c.execute(f"insert into {table} ({','.join(kw)}) values ({','.join('?'*len(kw))})", list(kw.values()))
    return kw["id"]
def cols(t): return {r[1] for r in c.execute(f"pragma table_info({t})")}
def fill(table, kw):
    # Required NOT NULL columns without defaults get a neutral value.
    for _, name, typ, notnull, dflt, _pk in c.execute(f"pragma table_info({table})"):
        if notnull and dflt is None and name not in kw and name not in ("id","created_at","updated_at"):
            kw[name] = 0 if typ.upper() in ("INTEGER","BOOLEAN","NUMERIC","FLOAT") or typ.upper().startswith("NUMERIC") else ""
    return kw
pa = ins("llm_providers", **fill("llm_providers", dict(organization_id=org_id, name="Anthropic", provider_type="anthropic")))
po = ins("llm_providers", **fill("llm_providers", dict(organization_id=org_id, name="OpenAI", provider_type="openai")))
mc = ins("llm_models", **fill("llm_models", dict(organization_id=org_id, provider_id=pa, name="Claude Sonnet 4.5", model_id="claude-sonnet-4-5")))
mg = ins("llm_models", **fill("llm_models", dict(organization_id=org_id, provider_id=po, name="GPT-5", model_id="gpt-5")))
rows = [
 (mc,"claude-sonnet-4-5","anthropic","2026-09-02 10:00:00",1200,300,4000,500,0.042),
 (mg,"gpt-5","openai","2026-09-30 23:59:30",5000,700,3000,0,0.031),
 (mc,"claude-sonnet-4-5","anthropic","2026-11-01 00:00:05",800,900,0,0,0.017),
 (mg,"gpt-5","openai","2026-11-18 14:00:00",2500,100,0,0,0.0093),
 (mg,"gpt-5","openai","2026-11-30 23:00:00",100,50,0,0,0.0011),
 (mc,"claude-sonnet-4-5","anthropic","2026-12-01 00:00:01",99999,1,0,0,9.0),
]
for m, mid, pt, at, p, comp, cr, cw, cost in rows:
    ins("llm_usage_records", **fill("llm_usage_records", dict(scope="planner", organization_id=org_id, llm_model_id=m,
        model_id=mid, provider_type=pt, prompt_tokens=p, completion_tokens=comp, cache_read_tokens=cr,
        cache_creation_tokens=cw, input_cost_usd=cost/2, output_cost_usd=cost/2, total_cost_usd=cost, created_at=at)))
c.commit(); print(json.dumps({"claude": mc, "gpt": mg}))
