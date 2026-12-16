"""Seed + export for the agent-import status loop.

Gives the demo "Music Store" agent one Active (published) and one Inactive
(draft) instruction, prints the statuses the source agent holds, and writes
the agent export zip to ./music-store-export.zip.

Run from backend/ after `tools/agent/boot_stack.sh` and
`uv run python ../tools/agent/seed_org.py --demo`:

    uv run python ../tools/agent/agent_import_status_setup.py

Env: BOW_URL (default http://localhost:8000), BOW_EMAIL / BOW_PASSWORD
(default admin@example.com / Password123!), BOW_OUT_DIR (default cwd).
See docs/feedback-loops/instruction-import-keeps-status.md.
"""
import os

import httpx

BASE = os.environ.get("BOW_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_PASSWORD", "Password123!")
OUT = os.path.join(os.environ.get("BOW_OUT_DIR", "."), "music-store-export.zip")

c = httpx.Client(base_url=BASE, timeout=120)
r = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD})
r.raise_for_status()
h = {"Authorization": f"Bearer {r.json()['access_token']}"}
h["X-Organization-Id"] = c.get("/api/organizations", headers=h).json()[0]["id"]
ds = next(d for d in c.get("/api/data_sources", headers=h).json() if d["name"] == "Music Store")

for text, title, status in [
    ("Revenue is the sum of InvoiceLine.UnitPrice * Quantity.", "Revenue definition", "published"),
    ("Exclude invoices before 2010 from trend charts.", "Legacy invoice cutoff", "draft"),
]:
    r = c.post("/api/instructions", headers=h, json={
        "text": text, "title": title, "status": status,
        "category": "general", "data_source_ids": [ds["id"]],
    })
    assert r.status_code == 200, r.text

items = c.get("/api/instructions", headers=h, params={
    "data_source_ids": ds["id"], "include_global": False, "include_drafts": True}).json()
items = items["items"] if isinstance(items, dict) else items
print("source agent:", [(i.get("title") or i["text"][:30], i["status"]) for i in items])

z = c.get(f"/api/data_sources/{ds['id']}/instructions/export", headers=h)
assert z.status_code == 200, z.text
with open(OUT, "wb") as f:
    f.write(z.content)
print("wrote", OUT)
