
"""Loop B setup (docs/feedback-loops/2026-12-04-live-saved-queries.md): a mutable SQLite 'meters' agent and two saved queries on it
(one live, one not), created through the running app's real API."""
# Usage (stack running, seeded with seed_org.py --demo --invite member@example.com):
#   cd backend && uv run python ../tools/agent/live_entity_setup.py /tmp/live/state.json
import json, sqlite3, sys, time
import httpx

BASE = "http://localhost:8000"
OUT = sys.argv[1]
DB = OUT.rsplit("/", 1)[0] + "/meters.sqlite"

conn = sqlite3.connect(DB)
conn.execute("DROP TABLE IF EXISTS readings")
conn.execute("CREATE TABLE readings (meter TEXT, kwh INTEGER)")
conn.executemany("INSERT INTO readings VALUES (?, ?)", [("north", 100), ("south", 200)])
conn.commit(); conn.close()

c = httpx.Client(base_url=BASE, timeout=120)
def login(email):
    r = c.post("/api/auth/jwt/login", data={"username": email, "password": "Password123!"})
    r.raise_for_status(); return r.json()["access_token"]
admin = login("admin@example.com"); member = login("member@example.com")
orgs = c.get("/api/organizations", headers={"Authorization": f"Bearer {admin}"}).json()
org = orgs[0]["id"]
H = {"Authorization": f"Bearer {admin}", "X-Organization-Id": org}

ds = c.post("/api/data_sources", headers=H, json={
    "name": "Meters", "type": "sqlite", "config": {"database": DB}, "credentials": {},
    "is_public": True,
})
ds.raise_for_status(); ds = ds.json()
# wait for the background indexing, then select the table (as the wizard does)
conn_id = ds["connections"][0]["id"]
for _ in range(120):
    st = c.get(f"/api/connections/{conn_id}/indexing", headers=H)
    if st.status_code == 404 or st.json().get("status") in ("completed", "failed", "cancelled"):
        break
    time.sleep(0.5)
r = c.put(f"/api/data_sources/{ds['id']}/update_tables_status", headers=H,
          json={"activate": ["readings"], "deactivate": [], "excluded_columns": {}})
print("activate:", r.status_code)

CODE = '''def generate_df(ds_clients, excel_files):
    client = ds_clients[sorted(ds_clients)[0]]
    return client.execute_query("SELECT meter, kwh FROM readings ORDER BY meter")
'''
ids = {}
for title, live in [("Meter readings (live)", True), ("Meter readings (stored)", False)]:
    e = c.post("/api/entities", headers=H, json={
        "type": "model", "title": title, "code": CODE, "data": {}, "status": "published",
        "data_source_ids": [ds["id"]], "auto_refresh_enabled": live,
        "description": "kWh per meter. Use for: meter readings, energy use.",
    })
    e.raise_for_status(); e = e.json()
    run = c.post(f"/api/entities/{e['id']}/run", headers=H, json={})
    print(title, "run:", run.status_code, run.json().get("data", {}).get("rows"))
    ids[title] = e["id"]

json.dump({"org": org, "admin": admin, "member": member, "ds": ds["id"], "db": DB, "ids": ids}, open(OUT, "w"))
print("ok", ids)
