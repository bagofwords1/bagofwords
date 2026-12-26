#!/usr/bin/env python3
"""Seed the workspace for docs/feedback-loops/prehook-decisions.md.

Run against a booted stack that already has the admin, the org, the demo
"Music Store" (Chinook) data source and a chat model:

    tools/agent/boot_stack.sh --dev
    cd backend
    uv run python ../tools/agent/seed_org.py --demo
    ANTHROPIC_API_KEY=... uv run python ../tools/agent/setup_haiku_llm.py
    TYPESAFE_API_KEY=... uv run python ../tools/agent/prehook_decisions_setup.py

What it sets up (idempotent):

- TypeSafe Jev as a decision model and the org's default decision model.
- Five agents over the one Chinook connection, each with its own tables, so
  "which agent?" is a real question: Music Store (catalog), Sales, Customers,
  Staff, Playlists. More than four agents puts an Auto report in "pick" mode,
  where the planner has to search and load an agent before it can query.
- Five saved queries (published catalog entities) without parameters.

Keys come from the environment and are never printed.
"""
import os
import sys

import httpx
import yaml

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
JEV_MODEL_ID = os.environ.get("JEV_MODEL_ID", "jev-1.14.0")
CONNECTION = "SQLite Chinook"

jev_key = os.environ.get("TYPESAFE_API_KEY")
if not jev_key:
    sys.exit("TYPESAFE_API_KEY is not set.")

c = httpx.Client(base_url=BASE, timeout=120, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def ok(r, what):
    if r.status_code >= 400:
        sys.exit(f"{what} failed: {r.status_code} {r.text[:400]}")
    return r.json() if r.content else None


# 1. Decision model -------------------------------------------------------------
providers = ok(c.get("/api/llm/providers", headers=H), "list providers")
if not any(p["name"] == "TypeSafe" for p in providers):
    ok(c.post("/api/llm/providers", headers=H, json={
        "name": "TypeSafe", "provider_type": "custom",
        "credentials": {"base_url": "https://api.typesafe.ai/v1", "api_key": jev_key},
        "models": [{"model_id": JEV_MODEL_ID, "name": "Jev 1.14", "is_custom": True,
                    "model_kind": "decision", "config": {"decision_format": "systemone"},
                    "input_cost_per_million_tokens_usd": 0.042, "output_cost_per_million_tokens_usd": 0}],
    }), "create TypeSafe provider")
    print("created TypeSafe provider")
models = ok(c.get("/api/llm/models", headers=H, params={"kind": "all"}), "list models")
decision = next((m for m in models if m["model_kind"] == "decision"), None)
if decision is None:
    sys.exit("no decision model listed after creating the provider")
r = c.post(f"/api/llm/models/{decision['id']}/test_decision", headers=H)
print("decision model:", decision["name"], "test:", r.status_code, str(r.json())[:120])
ok(c.put("/api/organization/settings", headers=H, json={"config": {
    "default_decision_model_id": {"value": decision["id"]},
    # Keep the planner on one model for every run: the comparison is about
    # the pre-hook, not about routing to a stronger model.
    "model_routing": {"value": False},
}}), "org settings")
print("default decision model set; Auto model router off")

# 2. Agents -----------------------------------------------------------------------
AGENTS = [
    ("Music Store", "The music catalog: artists, albums, tracks, genres and media types. No sales or customer data.",
     ["Album", "Artist", "Track", "Genre", "MediaType"]),
    ("Sales", "Invoices and invoice lines: revenue, sales by date and by billing country, units sold per track.",
     ["Invoice", "InvoiceLine"]),
    ("Customers", "The customer directory and what each customer bought: names, companies, country, support rep, and their invoices.",
     ["Customer", "Invoice"]),
    ("Staff", "Employees: names, job titles, who reports to whom, hire dates and office locations.",
     ["Employee"]),
    ("Playlists", "Playlists and which tracks each playlist contains.",
     ["Playlist", "PlaylistTrack"]),
]
agent_ids = {}
for name, description, tables in AGENTS:
    manifest = {
        "name": name, "description": description, "is_public": True, "use_llm_sync": False,
        "connections": [CONNECTION],
        "tables": {"include": [f"{CONNECTION}.{t}" for t in tables], "exclude": []},
    }
    r = c.post("/api/agents/apply", headers={**H, "Content-Type": "application/yaml"},
               content=yaml.safe_dump(manifest, sort_keys=False))
    body = ok(r, f"apply agent {name}")
    if isinstance(body, dict) and body.get("errors"):
        sys.exit(f"apply agent {name}: {body['errors']}")
for a in ok(c.get("/api/agents", headers=H), "list agents"):
    agent_ids[a["name"]] = a["id"]
missing = [n for n, _, _ in AGENTS if n not in agent_ids]
if missing:
    sys.exit(f"agents missing after apply: {missing}")
print("agents:", ", ".join(sorted(agent_ids)))

# 3. Saved queries ---------------------------------------------------------------
def code(sql: str) -> str:
    return (
        "def generate_df(ds_clients, excel_files, params):\n"
        "    client = next(iter(ds_clients.values()))\n"
        f"    return client.execute_query({sql!r})\n"
    )


QUERIES = [
    ("Monthly revenue", "monthly-revenue", ["Sales"],
     "Total invoice revenue for every month on record, one row per month.",
     "SELECT strftime('%Y-%m', InvoiceDate) AS month, ROUND(SUM(Total), 2) AS revenue "
     "FROM Invoice GROUP BY 1 ORDER BY 1"),
    ("Revenue by country", "revenue-by-country", ["Sales"],
     "Total invoice revenue per billing country, highest first, all time.",
     "SELECT BillingCountry AS country, ROUND(SUM(Total), 2) AS revenue "
     "FROM Invoice GROUP BY 1 ORDER BY 2 DESC"),
    # On Customers only: a saved query runs as its first agent, and table
    # access is per agent, so that agent must hold every table it reads.
    ("Top 10 customers by total spend", "top-customers-by-total-spend", ["Customers"],
     "The ten customers who spent the most across all their invoices, with their total.",
     "SELECT c.FirstName || ' ' || c.LastName AS customer, c.Country AS country, ROUND(SUM(i.Total), 2) AS total_spend "
     "FROM Invoice i JOIN Customer c ON c.CustomerId = i.CustomerId GROUP BY c.CustomerId ORDER BY 3 DESC LIMIT 10"),
    ("Tracks per genre", "tracks-per-genre", ["Music Store"],
     "How many tracks the catalog holds in each genre, largest first.",
     "SELECT g.Name AS genre, COUNT(*) AS tracks FROM Track t JOIN Genre g ON g.GenreId = t.GenreId "
     "GROUP BY 1 ORDER BY 2 DESC"),
    ("Employees and their managers", "employees-and-managers", ["Staff"],
     "Every employee with their job title and the name of the person they report to.",
     "SELECT e.FirstName || ' ' || e.LastName AS employee, e.Title AS title, "
     "m.FirstName || ' ' || m.LastName AS reports_to FROM Employee e "
     "LEFT JOIN Employee m ON m.EmployeeId = e.ReportsTo ORDER BY e.EmployeeId"),
]
existing = {e["slug"]: e for e in ok(c.get("/api/entities", headers=H), "list entities")}
for title, slug, agents, description, sql in QUERIES:
    ent = existing.get(slug)
    if ent is None:
        ent = ok(c.post("/api/entities", headers=H, json={
            "type": "model", "title": title, "slug": slug, "description": description,
            "code": code(sql), "data": {}, "status": "published",
            "data_source_ids": [agent_ids[a] for a in agents],
        }), f"create saved query {title}")
    # A plain run as an admin writes the shared snapshot: its rows and columns.
    ran = ok(c.post(f"/api/entities/{ent['id']}/run", headers=H, json={}), f"run saved query {title}")
    rows = len(((ran or {}).get("data") or {}).get("rows") or [])
    print(f"saved query: {title} ({rows} rows) on {', '.join(agents)}")
    if not rows:
        sys.exit(f"saved query {title} returned no rows")

# 4. Smart instructions ------------------------------------------------------------
# Load mode "intelligent": advertised by title, read on demand. Their titles
# share no keyword with the test prompts, so keyword matching alone would not
# load them: whether they are needed is a judgement.
INSTRUCTIONS = [
    ("Money figures and currency", ["Sales", "Customers"],
     "How to report any monetary figure: revenue, sales, spend or invoice totals.",
     "All monetary figures are in US dollars (USD). State the currency once in the answer and round to two "
     "decimals. Invoice.Total already includes tax, so never add tax on top."),
    ("Showing people from the customer directory", ["Customers"],
     "How to display customers in a list or ranking.",
     "Show a customer as 'First Last (Country)'. Never show email addresses or phone numbers unless the user asks."),
    ("Tenure and seniority", ["Staff"],
     "How to compute how long an employee has worked here.",
     "Tenure is the number of whole years between Employee.HireDate and today. Call it 'tenure', not 'seniority'."),
    ("Catalog duration units", ["Music Store"],
     "How to present the length of a track, album or playlist.",
     "Track.Milliseconds is in milliseconds. Present durations in minutes with one decimal, never in milliseconds."),
]
listed = ok(c.get("/api/instructions", headers=H, params={"limit": 200}), "list instructions")
have = {i.get("title") for i in (listed.get("items", []) if isinstance(listed, dict) else listed)}
for title, agents, description, text in INSTRUCTIONS:
    if title in have:
        continue
    ok(c.post("/api/instructions/global", headers=H, json={
        "title": title, "description": description, "text": text, "status": "published",
        "load_mode": "intelligent", "category": "general",
        "data_source_ids": [agent_ids[a] for a in agents],
    }), f"create instruction {title}")
    print(f"smart instruction: {title} on {', '.join(agents)}")

print("PREHOOK WORKSPACE READY")
