"""Seed a large saved-query catalog on the demo Music Store agent.

Part of docs/feedback-loops/2026-12-22-search-saved-queries.md. A few queries
that really run are created first; hundreds of newer ones then bury them, so
only a match, the index or search_saved_queries can surface them.

    cd backend && uv run python ../tools/agent/saved_query_search_seed.py [noise-count]
"""
import os
import sys
import uuid

import httpx

BASE = os.environ.get("BOW_ORIGIN_API", "http://localhost:8000")
NOISE = int(sys.argv[1]) if len(sys.argv) > 1 else 250
c = httpx.Client(base_url=BASE, timeout=120)


def code(sql):
    return ("def generate_df(ds_clients, excel_files, params):\n"
            f"    df = ds_clients[sorted(ds_clients)[0]].execute_query({sql!r})\n"
            "    genre = params.get('genre')\n"
            "    return df[df['genre'] == genre] if genre else df\n")


REAL = [
    ("Customer attrition by country", "Customers with no purchase since July 2025, per country.",
     "SELECT Country, COUNT(*) AS customers FROM Customer WHERE CustomerId NOT IN "
     "(SELECT CustomerId FROM Invoice WHERE InvoiceDate >= '2025-07-01') GROUP BY Country ORDER BY 2 DESC", []),
    ("הכנסות לפי מדינה", "סך החשבוניות לכל מדינה",
     "SELECT BillingCountry, SUM(Total) AS revenue FROM Invoice GROUP BY BillingCountry ORDER BY 2 DESC", []),
    ("Übersicht Umsatz", "Umsatz pro Monat",
     "SELECT substr(InvoiceDate, 1, 7) AS month, SUM(Total) AS revenue FROM Invoice GROUP BY 1", []),
    ("Catalog depth", "Number of tracks per genre. Optional genre filter.",
     "SELECT g.Name AS genre, COUNT(*) AS tracks FROM Track t JOIN Genre g USING (GenreId) GROUP BY 1 ORDER BY 2 DESC",
     [{"name": "genre", "type": "string", "source": "input", "required": False, "default": None,
       "options": ["Rock", "Jazz", "Metal"]}]),
]

token = c.post("/api/auth/jwt/login", data={
    "username": os.environ.get("BOW_EMAIL", "admin@example.com"),
    "password": os.environ.get("BOW_PASSWORD", "Password123!")}).raise_for_status().json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {token}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
ds = next(d for d in c.get("/api/data_sources", headers=H).raise_for_status().json() if d["name"] == "Music Store")


def create(title, description, sql, parameters):
    created = c.post("/api/entities", headers=H, json={
        "type": "model", "title": title, "slug": f"sq-{uuid.uuid4().hex[:10]}", "description": description,
        "code": code(sql), "data": {}, "status": "published", "parameters": parameters,
        "data_source_ids": [ds["id"]]})
    if created.status_code != 200:
        sys.exit(f"{title}: {created.status_code} {created.text}")
    return created.json()["id"]


while olds := c.get("/api/entities", headers=H).raise_for_status().json():  # start clean, page by page
    for old in olds:
        c.delete(f"/api/entities/{old['id']}", headers=H).raise_for_status()
for title, description, sql, parameters in REAL:
    entity_id = create(title, description, sql, parameters)
    run = c.post(f"/api/entities/{entity_id}/run", headers=H, json={})
    print(title, entity_id, run.status_code, len((run.json().get("data") or {}).get("rows") or []), "rows")

SUBJECTS = ["Warehouse", "Shipping", "Marketing", "Support", "Billing", "Vendor", "Fleet", "Payroll", "Hiring", "Legal"]
for i in range(NOISE):
    # Run once, so that it counts as more recent than the real ones.
    c.post("/api/entities/" + create(f"{SUBJECTS[i % 10]} report {i + 1:03d}", f"Weekly {SUBJECTS[i % 10].lower()} figures, part {i + 1}.",
           "SELECT 1 AS n", []) + "/run", headers=H, json={}).raise_for_status()
print("noise:", NOISE)
