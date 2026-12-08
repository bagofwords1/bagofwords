#!/usr/bin/env python3
"""Seed the refresh-retry loop's dashboard (refretry01; docs/feedback-loops/
2026-12-08-dashboard-refresh-retry.md): three charts over a SQLite
warehouse file, published and shared with the organization.

The warehouse is a plain .db file, so the loop can take it away (an outage:
the source "cannot be reached") and bring it back, and add rows (new data a
refresh should show) -- see refresh_retry_flow.py.

Prerequisites: a running backend (tools/agent/boot_stack.sh) and an admin
(tools/agent/seed_org.py). Run with the live backend's environment so the
models bind its database:

    cd backend && TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/agent.db \\
      BOW_ENCRYPTION_KEY=... uv run python ../tools/agent/refresh_retry_seed.py --warehouse /abs/path/wh.db

Prints JSON {report_id, artifact_id, data_source_id, warehouse}.
"""
import argparse
import asyncio
import json
import os
import sqlite3
import time
import uuid

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")

TILES = [
    ("Revenue by region", "rank", "SELECT region, ROUND(SUM(amount), 2) AS revenue FROM orders GROUP BY region ORDER BY 2 DESC"),
    ("Total revenue", "kpi", "SELECT ROUND(SUM(amount), 2) AS value FROM orders"),
    ("Orders", "kpi", "SELECT COUNT(*) AS value FROM orders"),
]
STEP_CODE = '''
def generate_df(ds_clients, excel_files):
    client = ds_clients[next(iter(ds_clients))]
    return client.execute_query("""{body}""")
'''
ARTIFACT_CODE = """<script type="text/babel">
function Tile({ id, kind }) {
  const v = vizById(id) || { rows: [], columns: [] };
  const rows = v.rows || [];
  const cols = (v.columns || []).map(c => c.field);
  if (kind === 'kpi') {
    const value = rows[0] ? rows[0][cols[0]] : null;
    return <KPICard viz={v} title={v.title} value={value == null ? '—' : fmt(Number(value))} />;
  }
  return <SectionCard viz={v} title={v.title}><RankChart viz={v} rows={rows} label={cols[0]} value={cols[1]} height={260} /></SectionCard>;
}
function App() {
  const data = useArtifactData();
  if (!data) return <div className="flex items-center justify-center h-screen"><LoadingSpinner /></div>;
  const tiles = __TILES__;
  return (
    <div className="min-h-full p-6 pt-16 space-y-4">
      <PageHeader title="Regional sales" subtitle="Refreshed every morning from the warehouse" />
      <div className="grid grid-cols-2 gap-4">
        {tiles.filter(t => t.kind === 'kpi').map(t => <Tile key={t.id} {...t} />)}
      </div>
      {tiles.filter(t => t.kind !== 'kpi').map(t => <Tile key={t.id} {...t} />)}
    </div>
  );
}
ReactDOM.createRoot(document.getElementById('root')).render(<App />);
</script>"""
VIEW = {"rank": "bar_chart", "kpi": "count"}


def make_warehouse(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
        conn.execute("DELETE FROM orders")
        conn.executemany("INSERT INTO orders (region, amount) VALUES (?, ?)",
                         [(["north", "south", "east", "west"][i % 4], 100 + i) for i in range(40)])
        conn.commit()
    finally:
        conn.close()


async def seed_graph(report_id: str):
    import main  # noqa: F401 -- the full model registry, as at server boot
    from app.dependencies import async_session_maker
    from app.models.query import Query
    from app.models.report import Report
    from app.models.step import Step
    from app.models.visualization import Visualization
    from app.models.widget import Widget
    from app.services.artifact_service import new_artifact

    suffix = uuid.uuid4().hex[:6]
    tiles = []
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        org_id, user_id = report.organization_id, report.user_id
        for i, (title, kind, body) in enumerate(TILES):
            widget = Widget(title=title, slug=f"tile{i}-{suffix}", report_id=report_id)
            db.add(widget)
            await db.flush()
            query = Query(title=title, report_id=report_id, widget_id=widget.id, organization_id=org_id,
                          user_id=user_id)
            db.add(query)
            await db.flush()
            step = Step(title=title, slug=f"tile{i}-{suffix}", status="success", widget_id=widget.id,
                        query_id=query.id, code=STEP_CODE.format(body=body), data={"rows": [], "columns": []})
            db.add(step)
            await db.flush()
            query.default_step_id = step.id
            viz = Visualization(title=title, status="success", report_id=report_id, query_id=query.id,
                                view={"type": VIEW[kind]})
            db.add(viz)
            await db.flush()
            tiles.append({"id": str(viz.id), "kind": kind})
        version = await new_artifact(
            db, report_id=report_id, user_id=user_id, organization_id=org_id, mode="page",
            title="Regional sales", status="completed",
            content={"code": ARTIFACT_CODE.replace("__TILES__", json.dumps(tiles)),
                     "visualization_ids": [t["id"] for t in tiles]})
        await db.commit()
        return str(version.artifact_id)


def main_():
    p = argparse.ArgumentParser()
    p.add_argument("--warehouse", required=True, help="absolute path of the SQLite warehouse file to create")
    args = p.parse_args()
    make_warehouse(args.warehouse)
    c = httpx.Client(base_url=BASE, timeout=120)
    r = c.post("/api/auth/jwt/login", data={"username": os.environ.get("BOW_EMAIL", "admin@example.com"),
                                             "password": os.environ.get("BOW_PASSWORD", "Password123!")})
    r.raise_for_status()
    tok = r.json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    h = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
    r = c.post("/api/data_sources", json={
        "name": f"Warehouse {uuid.uuid4().hex[:4]}", "type": "sqlite", "config": {"database": args.warehouse},
        "credentials": {}, "auth_policy": "system_only", "is_public": True,
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    }, headers=h)
    r.raise_for_status()
    ds_id = r.json()["id"]
    names: list[str] = []
    for _ in range(60):
        fr = c.get(f"/api/data_sources/{ds_id}/full_schema", headers=h)
        body = fr.json() if fr.status_code == 200 else {}
        items = body.get("tables", body) if isinstance(body, dict) else body
        names = [t.get("name") for t in items] if isinstance(items, list) else []
        if "orders" in {str(n).split(".")[-1] for n in names}:
            break
        time.sleep(1)
    c.put(f"/api/data_sources/{ds_id}/update_tables_status", json={"activate": names, "deactivate": []},
          headers=h).raise_for_status()
    r = c.post("/api/reports", json={"title": "Regional sales", "widget": None, "files": [],
                                      "data_sources": [ds_id]}, headers=h)
    r.raise_for_status()
    report_id = r.json()["id"]
    artifact_id = asyncio.run(seed_graph(report_id))
    c.post(f"/api/artifacts/{artifact_id}/publish", json={}, headers=h).raise_for_status()
    status = {}
    for _ in range(120):
        status = c.get(f"/api/artifacts/{artifact_id}/publish", headers=h).json()
        if (status.get("published") or {}).get("status") == "ready":
            break
        time.sleep(1)
    c.put(f"/api/artifacts/{artifact_id}/sharing", json={"visibility": "internal"}, headers=h).raise_for_status()
    print(json.dumps({"report_id": report_id, "artifact_id": artifact_id, "data_source_id": ds_id,
                      "warehouse": args.warehouse, "published": (status.get("published") or {}).get("status")}))


if __name__ == "__main__":
    main_()
