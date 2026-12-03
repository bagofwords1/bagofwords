import httpx, json, sys, time
S, label, root, mode = sys.argv[1:5]
seed = json.load(open(f"{S}/seed_{root}.json"))
c = httpx.Client(base_url="http://localhost:8000", timeout=3600)
tok = c.post("/api/auth/jwt/login", data={"username": "admin@example.com", "password": "Password123!"}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
if mode == "rule":
    r = c.post(f"/api/folders/{seed['folders'][root]}/knowledge/instructions", headers=H, json={"title": f"{root} routing",
        "text": "Routing: acquisition cost and CAC questions go to Attribution. Paid channel spend and campaign efficiency go to the agent of that platform (Google Ads, Meta Ads, LinkedIn Ads). Email performance goes to Email Campaigns.", "load_mode": "always"})
    print("rule", r.status_code); sys.exit()
body = {"title": label, "files": []}
if mode == "folder":
    body.update(data_sources=[], agent_folder_ids=[seed["folders"][root]])
else:
    body["data_sources"] = [a["id"] for a in seed["agents"].values()]
r = c.post("/api/reports", headers=H, json=body); r.raise_for_status(); rid = r.json()["id"]
print("report", rid, flush=True); json.dump({"report_id": rid}, open(f"{S}/run_{label}.json", "w"))
PROMPTS = [
 "Build a full-funnel paid marketing review: (1) spend, clicks, conversions and cost per conversion per platform for Google Ads, Meta Ads and LinkedIn Ads, "
 "(2) CAC by channel from attribution, (3) ROI by channel from the marketing mix model, (4) website conversion rate by month from web analytics. "
 "Inspect each agent's tables before querying it, run a separate query for each item, and chart each one.",
 "Now add email campaign revenue by segment and CRM lifecycle retention by cohort, then compare the email channel against the paid channels in one table.",
 "Write a short doc summarizing all of the above with a recommendation on which channel to cut budget from.",
]
for i, p in enumerate(PROMPTS):
    t = time.time()
    r = c.post(f"/api/reports/{rid}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": p, "widget_id": None, "step_id": None, "mentions": [{}], "mode": "chat"}})
    print(f"turn {i+1}: HTTP {r.status_code} in {time.time()-t:.0f}s", flush=True)
