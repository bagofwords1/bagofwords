"""Nested agent folders, each agent a SQLite DB with realistic wide tables."""
import json, os, random, sqlite3, sys, time, pathlib
import httpx
random.seed(7)
BASE = "http://localhost:8000"; DB_DIR = pathlib.Path(sys.argv[1]); DB_DIR.mkdir(parents=True, exist_ok=True)
c = httpx.Client(base_url=BASE, timeout=120)
tok = c.post("/api/auth/jwt/login", data={"username": "admin@example.com", "password": "Password123!"}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

COMMON = ["id INTEGER PRIMARY KEY", "created_at TEXT", "updated_at TEXT", "region TEXT", "country TEXT", "currency TEXT"]
def tbl(name, cols): return (name, COMMON + cols)
TREE = {
 "Marketing/Paid Media": [
   ("Google Ads", "Google Ads spend, campaigns, keywords, clicks, conversions and CPA by campaign.",
    [tbl("campaigns", ["name TEXT","status TEXT","budget_daily REAL","bid_strategy TEXT","channel_type TEXT"]),
     tbl("ad_groups", ["campaign_id INTEGER","name TEXT","cpc_bid REAL","status TEXT"]),
     tbl("keywords", ["ad_group_id INTEGER","text TEXT","match_type TEXT","quality_score INTEGER"]),
     tbl("daily_performance", ["campaign_id INTEGER","date TEXT","impressions INTEGER","clicks INTEGER","cost REAL","conversions REAL","conversion_value REAL"]),
     tbl("search_terms", ["ad_group_id INTEGER","term TEXT","clicks INTEGER","cost REAL"]),
     tbl("conversions", ["campaign_id INTEGER","action TEXT","count REAL","value REAL","date TEXT"]),
     tbl("budgets", ["campaign_id INTEGER","month TEXT","planned REAL","actual REAL"]),
     tbl("geo_performance", ["campaign_id INTEGER","geo TEXT","clicks INTEGER","cost REAL","conversions REAL"])]),
   ("Meta Ads", "Facebook and Instagram paid social spend, ad sets, creatives, reach and cost per acquisition.",
    [tbl("campaigns", ["name TEXT","objective TEXT","status TEXT","budget REAL"]),
     tbl("ad_sets", ["campaign_id INTEGER","name TEXT","audience TEXT","placement TEXT","bid REAL"]),
     tbl("ads", ["ad_set_id INTEGER","creative_id INTEGER","status TEXT"]),
     tbl("creatives", ["format TEXT","headline TEXT","body TEXT","cta TEXT"]),
     tbl("daily_insights", ["ad_id INTEGER","date TEXT","reach INTEGER","impressions INTEGER","spend REAL","clicks INTEGER","purchases REAL","purchase_value REAL"]),
     tbl("audiences", ["name TEXT","type TEXT","size INTEGER"]),
     tbl("pixel_events", ["event TEXT","count INTEGER","date TEXT"])]),
   ("LinkedIn Ads", "LinkedIn B2B paid campaigns, lead gen forms, spend and cost per lead.",
    [tbl("campaigns", ["name TEXT","objective TEXT","budget REAL","status TEXT"]),
     tbl("creatives", ["campaign_id INTEGER","format TEXT","headline TEXT"]),
     tbl("daily_stats", ["campaign_id INTEGER","date TEXT","impressions INTEGER","clicks INTEGER","spend REAL","leads INTEGER"]),
     tbl("lead_forms", ["campaign_id INTEGER","name TEXT","fields TEXT"]),
     tbl("leads", ["form_id INTEGER","company TEXT","title TEXT","seniority TEXT","date TEXT"]),
     tbl("company_targeting", ["campaign_id INTEGER","industry TEXT","company_size TEXT"])])],
 "Marketing/Analytics": [
   ("Attribution", "Multi-touch attribution: channel credit, touchpoints, conversion paths and acquisition cost (CAC).",
    [tbl("touchpoints", ["user_id INTEGER","channel TEXT","campaign TEXT","ts TEXT","source TEXT","medium TEXT"]),
     tbl("conversions", ["user_id INTEGER","type TEXT","value REAL","ts TEXT"]),
     tbl("conversion_paths", ["conversion_id INTEGER","path TEXT","path_length INTEGER"]),
     tbl("channel_credit", ["conversion_id INTEGER","channel TEXT","model TEXT","credit REAL"]),
     tbl("channel_spend", ["channel TEXT","month TEXT","spend REAL"]),
     tbl("cac_monthly", ["channel TEXT","month TEXT","new_customers INTEGER","spend REAL","cac REAL"]),
     tbl("attribution_models", ["name TEXT","lookback_days INTEGER","description TEXT"])]),
   ("Web Analytics", "Website sessions, pageviews, funnels, bounce rate and on-site conversion rate.",
    [tbl("sessions", ["visitor_id TEXT","source TEXT","medium TEXT","landing_page TEXT","device TEXT","duration_s INTEGER","bounced INTEGER"]),
     tbl("pageviews", ["session_id INTEGER","path TEXT","ts TEXT","time_on_page_s INTEGER"]),
     tbl("events", ["session_id INTEGER","name TEXT","ts TEXT","value REAL"]),
     tbl("funnels", ["name TEXT","step INTEGER","step_name TEXT"]),
     tbl("funnel_daily", ["funnel_id INTEGER","date TEXT","step INTEGER","users INTEGER"]),
     tbl("goals", ["name TEXT","type TEXT","value REAL"]),
     tbl("experiments", ["name TEXT","variant TEXT","users INTEGER","conversions INTEGER"]),
     tbl("referrers", ["domain TEXT","sessions INTEGER","date TEXT"])]),
   ("Marketing Mix", "Marketing mix model outputs: channel ROI, saturation curves, budget scenarios.",
    [tbl("channel_roi", ["channel TEXT","quarter TEXT","roi REAL","contribution REAL"]),
     tbl("response_curves", ["channel TEXT","spend_level REAL","predicted_revenue REAL"]),
     tbl("budget_scenarios", ["name TEXT","channel TEXT","budget REAL","predicted_revenue REAL"]),
     tbl("weekly_inputs", ["week TEXT","channel TEXT","spend REAL","revenue REAL","seasonality REAL"]),
     tbl("model_runs", ["run_date TEXT","r_squared REAL","mape REAL"])])],
 "Marketing/Lifecycle": [
   ("Email Campaigns", "Email marketing sends, opens, clicks, unsubscribes and revenue per campaign.",
    [tbl("campaigns", ["name TEXT","sent_at TEXT","segment TEXT","subject TEXT"]),
     tbl("sends", ["campaign_id INTEGER","recipients INTEGER","delivered INTEGER","bounced INTEGER"]),
     tbl("engagement", ["campaign_id INTEGER","opens INTEGER","clicks INTEGER","unsubscribes INTEGER","revenue REAL"]),
     tbl("segments", ["name TEXT","size INTEGER","criteria TEXT"]),
     tbl("templates", ["name TEXT","category TEXT"]),
     tbl("ab_tests", ["campaign_id INTEGER","variant TEXT","open_rate REAL","click_rate REAL"])]),
   ("CRM Lifecycle", "Customer lifecycle stages, MQL/SQL conversion, churn risk and retention cohorts.",
    [tbl("contacts", ["email TEXT","stage TEXT","source TEXT","score INTEGER"]),
     tbl("stage_changes", ["contact_id INTEGER","from_stage TEXT","to_stage TEXT","ts TEXT"]),
     tbl("cohorts", ["cohort_month TEXT","month_n INTEGER","retained INTEGER","size INTEGER"]),
     tbl("churn_scores", ["contact_id INTEGER","score REAL","date TEXT"]),
     tbl("nps", ["contact_id INTEGER","score INTEGER","date TEXT","comment TEXT"])])],
 "Finance": [
   ("Billing", "Invoices, subscriptions, MRR, ARR and payments.",
    [tbl("invoices", ["customer_id INTEGER","amount REAL","status TEXT","issued_at TEXT","due_at TEXT"]),
     tbl("subscriptions", ["customer_id INTEGER","plan TEXT","mrr REAL","started_at TEXT","ended_at TEXT"]),
     tbl("payments", ["invoice_id INTEGER","amount REAL","method TEXT","paid_at TEXT"]),
     tbl("customers", ["name TEXT","segment TEXT","industry TEXT"]),
     tbl("mrr_monthly", ["month TEXT","new_mrr REAL","expansion REAL","churned REAL","net REAL"])]),
   ("Expenses", "Company expenses, vendors, cost centers and marketing spend actuals.",
    [tbl("expenses", ["vendor_id INTEGER","cost_center TEXT","amount REAL","category TEXT","date TEXT"]),
     tbl("vendors", ["name TEXT","category TEXT"]),
     tbl("cost_centers", ["name TEXT","owner TEXT","budget REAL"]),
     tbl("approvals", ["expense_id INTEGER","approver TEXT","status TEXT"])])],
 "Sales/EMEA": [
   ("Pipeline EMEA", "EMEA sales opportunities, pipeline stages, win rates and bookings.",
    [tbl("opportunities", ["account TEXT","stage TEXT","amount REAL","close_date TEXT","owner TEXT","source TEXT"]),
     tbl("accounts", ["name TEXT","industry TEXT","employees INTEGER"]),
     tbl("activities", ["opportunity_id INTEGER","type TEXT","ts TEXT"]),
     tbl("quotas", ["owner TEXT","quarter TEXT","quota REAL"])])],
 "Sales/North America": [
   ("Pipeline NA", "North America sales opportunities, pipeline stages, win rates and bookings.",
    [tbl("opportunities", ["account TEXT","stage TEXT","amount REAL","close_date TEXT","owner TEXT","source TEXT"]),
     tbl("accounts", ["name TEXT","industry TEXT","employees INTEGER"]),
     tbl("activities", ["opportunity_id INTEGER","type TEXT","ts TEXT"]),
     tbl("quotas", ["owner TEXT","quarter TEXT","quota REAL"])])],
}
CH = ["google","meta","linkedin","email","organic","referral"]
def fake(col):
    n, t = col.split(" ", 1)
    if "INTEGER" in t: return random.randint(1, 500)
    if "REAL" in t: return round(random.uniform(1, 5000), 2)
    if n in ("date","month","week","ts") or n.endswith("_at") or n.endswith("_date"): return f"2026-{random.randint(1,11):02d}-{random.randint(1,28):02d}"
    if n == "channel": return random.choice(CH)
    if n == "region": return random.choice(["EMEA","NA","APAC"])
    return f"{n}_{random.randint(1,40)}"

folders = {}
def ensure(path):
    if path in folders: return folders[path]
    r = c.post("/api/folders/ensure", headers=H, json={"parent_id": None, "path_segments": path.split("/")})
    r.raise_for_status(); folders[path] = r.json()["id"]; return folders[path]

ROOT=os.environ.get("ROOT","Marketing"); WIDE=int(os.environ.get("WIDE","0"))
TREE={k.replace("Marketing",ROOT):[(n if ROOT=="Marketing" else f"{n} ({ROOT})",d,t+[tbl(f"mart_{t[0][0]}_{k2}",[f"metric_{j} REAL" for j in range(12)]+["dim_a TEXT","dim_b TEXT"]) for k2 in range(WIDE)]) for n,d,t in v] for k,v in TREE.items() if k.startswith("Marketing")} if ROOT!="Marketing" else TREE
out = {"folders": {}, "agents": {}}
for path, agents in TREE.items():
    fid = ensure(path); out["folders"][path] = fid
    out["folders"][path.split("/")[0]] = ensure(path.split("/")[0])
    for name, desc, tables in agents:
        f = DB_DIR / (name.replace(" ", "_").lower() + ".db")
        if f.exists(): f.unlink()
        con = sqlite3.connect(f)
        for tname, cols in tables:
            con.execute(f"CREATE TABLE {tname} ({', '.join(cols)})")
            rows = [[i] + [fake(col) for col in cols[1:]] for i in range(1, 41 if WIDE else 121)]
            con.executemany(f"INSERT INTO {tname} VALUES ({','.join('?'*len(cols))})", rows)
        con.commit(); con.close()
        r = c.post("/api/data_sources", headers=H, json={"name": name, "description": desc, "type": "sqlite",
            "config": {"database": str(f)}, "credentials": {}, "folder_id": fid, "is_public": True})
        if r.status_code != 200: sys.exit(f"{name}: {r.status_code} {r.text[:300]}")
        dsid = r.json()["id"]; want = {t for t, _ in tables}
        for _ in range(90):
            body = c.get(f"/api/data_sources/{dsid}/full_schema", headers=H).json()
            items = body.get("tables", body) if isinstance(body, dict) else body
            if want <= {t.get("name") for t in items}: break
            time.sleep(1)
        a = c.put(f"/api/data_sources/{dsid}/update_tables_status", headers=H, json={"activate": sorted(want), "deactivate": []})
        out["agents"][name] = {"id": dsid, "folder": path, "tables": len(want), "activate": a.status_code}
        print(name, dsid, path, len(want), a.status_code, flush=True)
json.dump(out, open(DB_DIR / f"seed_{ROOT}.json", "w"), indent=1)
