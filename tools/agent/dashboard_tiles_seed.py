#!/usr/bin/env python3
"""Seed the per-tile loading loop's dashboard: 12 charts over a 1,000,000-row
Postgres table, each chart's query slow on purpose, published and shared.

(docs/feedback-loops/2026-12-04-dashboard-per-tile-loading.md, Loop A)

Prerequisites:
  - a running backend (tools/agent/dashboard_tiles_serve.py), an admin
    registered (tools/agent/seed_org.py) and readers invited (--invite);
  - a Postgres `warehouse` database with `sales(id, region, product, sold_on,
    amount)` holding 1M rows (see the feedback-loop doc for the generator).

How slow each chart is: chart i sleeps `SLEEPS[i] * tile_config.scale`
seconds inside its query (pg_sleep), read from the warehouse at run time,
so the same dashboard runs fast (scale 0, while publishing) or at 30-50 s
a chart (scale 1) without republishing:

    psql ... -c "UPDATE tile_config SET scale = 1"

Run with the live backend's environment so the models bind its database:

    cd backend && TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/runjobs.db \
      BOW_ENCRYPTION_KEY=... uv run python ../tools/agent/dashboard_tiles_seed.py \
      --reader reader1@example.com --reader reader2@example.com

Prints JSON {report_id, artifact_id, release_id, data_source_id, steps}.
Credentials come from the environment (PG_USER / PG_PASSWORD, BOW_EMAIL /
BOW_PASSWORD), never from this file's defaults beyond the local sandbox's.
"""
import argparse
import asyncio
import json
import os
import time
import uuid

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
PG = {"host": os.environ.get("PG_HOST", "localhost"), "port": int(os.environ.get("PG_PORT", "5432")),
      "database": os.environ.get("PG_DATABASE", "warehouse")}

# (title, seconds at scale 1, kind, SQL body over `sales` with `w` the sleep)
TILES = [
    ("Revenue by region", 30, "rank", "SELECT region, ROUND(SUM(amount)::numeric, 2) AS revenue FROM sales, w GROUP BY region ORDER BY 2 DESC"),
    ("Revenue by product", 34, "rank", "SELECT product, ROUND(SUM(amount)::numeric, 2) AS revenue FROM sales, w GROUP BY product ORDER BY 2 DESC"),
    ("Monthly revenue", 38, "trend", "SELECT to_char(date_trunc('month', sold_on), 'YYYY-MM') AS month, ROUND(SUM(amount)::numeric, 2) AS revenue FROM sales, w GROUP BY 1 ORDER BY 1"),
    ("Orders by region", 42, "rank", "SELECT region, COUNT(*) AS orders FROM sales, w GROUP BY region ORDER BY 2 DESC"),
    ("Average order by product", 46, "rank", "SELECT product, ROUND(AVG(amount)::numeric, 2) AS avg_order FROM sales, w GROUP BY product ORDER BY 2 DESC"),
    ("Monthly orders", 50, "trend", "SELECT to_char(date_trunc('month', sold_on), 'YYYY-MM') AS month, COUNT(*) AS orders FROM sales, w GROUP BY 1 ORDER BY 1"),
    ("Total revenue", 31, "kpi", "SELECT ROUND(SUM(amount)::numeric, 2) AS value FROM sales, w"),
    ("Total orders", 35, "kpi", "SELECT COUNT(*) AS value FROM sales, w"),
    ("Largest order", 39, "kpi", "SELECT ROUND(MAX(amount)::numeric, 2) AS value FROM sales, w"),
    ("Average order", 43, "kpi", "SELECT ROUND(AVG(amount)::numeric, 2) AS value FROM sales, w"),
    ("Top 10 days", 47, "table", "SELECT sold_on::date AS day, ROUND(SUM(amount)::numeric, 2) AS revenue FROM sales, w GROUP BY 1 ORDER BY 2 DESC LIMIT 10"),
    ("Region x product", 49, "table", "SELECT region, product, COUNT(*) AS orders, ROUND(SUM(amount)::numeric, 2) AS revenue FROM sales, w GROUP BY 1, 2 ORDER BY 1, 2"),
]

STEP_CODE = '''
def generate_df(ds_clients, excel_files):
    client = ds_clients[next(iter(ds_clients))]
    return client.execute_query("""
        WITH w AS (SELECT pg_sleep({sleep} * (SELECT scale FROM tile_config LIMIT 1)) AS slept)
        {body}
    """)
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
  let body;
  if (kind === 'rank') body = <RankChart viz={v} rows={rows} label={cols[0]} value={cols[1]} height={240} />;
  else if (kind === 'trend') body = <TrendChart viz={v} rows={rows} x={cols[0]} y={cols[1]} height={240} />;
  else body = <DataTable viz={v} rows={rows} pageSize={10} />;
  return <SectionCard viz={v} title={v.title}>{body}</SectionCard>;
}

function App() {
  const data = useArtifactData();
  if (!data) return <div className="flex items-center justify-center h-screen"><LoadingSpinner /></div>;
  const tiles = __TILES__;
  return (
    <div className="min-h-full p-6 space-y-4">
      <PageHeader title="Sales (1M orders)" subtitle="Each chart is its own query against Postgres" />
      <div className="grid grid-cols-4 gap-4">
        {tiles.filter(t => t.kind === 'kpi').map(t => <Tile key={t.id} {...t} />)}
      </div>
      <div className="grid grid-cols-2 gap-4">
        {tiles.filter(t => t.kind !== 'kpi').map(t => <Tile key={t.id} {...t} />)}
      </div>
    </div>
  );
}
ReactDOM.createRoot(document.getElementById('root')).render(<App />);
</script>"""

VIEW = {"rank": "bar_chart", "trend": "line_chart", "kpi": "count", "table": "table"}


def login(c, email, password):
    r = c.post("/api/auth/jwt/login", data={"username": email, "password": password})
    r.raise_for_status()
    return r.json()["access_token"]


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
    tiles, steps = [], []
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        org_id, user_id = report.organization_id, report.user_id
        for i, (title, sleep, kind, body) in enumerate(TILES):
            widget = Widget(title=title, slug=f"tile{i}-{suffix}", report_id=report_id)
            db.add(widget)
            await db.flush()
            query = Query(title=title, report_id=report_id, widget_id=widget.id, organization_id=org_id,
                          user_id=user_id)
            db.add(query)
            await db.flush()
            step = Step(title=title, slug=f"tile{i}-{suffix}", status="success", widget_id=widget.id,
                        query_id=query.id, code=STEP_CODE.format(sleep=sleep, body=body),
                        data={"rows": [], "columns": []})
            db.add(step)
            await db.flush()
            query.default_step_id = step.id
            viz = Visualization(title=title, status="success", report_id=report_id, query_id=query.id,
                                view={"type": VIEW[kind]})
            db.add(viz)
            await db.flush()
            tiles.append({"id": str(viz.id), "kind": kind})
            steps.append({"title": title, "sleep_s": sleep, "step_id": str(step.id), "query_id": str(query.id)})
        version = await new_artifact(
            db, report_id=report_id, user_id=user_id, organization_id=org_id, mode="page",
            title="Sales (1M orders)", status="completed",
            content={"code": ARTIFACT_CODE.replace("__TILES__", json.dumps(tiles)),
                     "visualization_ids": [t["id"] for t in tiles]})
        await db.commit()
        return str(version.artifact_id), steps


def main_():
    p = argparse.ArgumentParser()
    p.add_argument("--reader", action="append", default=[])
    args = p.parse_args()
    email = os.environ.get("BOW_EMAIL", "admin@example.com")
    password = os.environ.get("BOW_PASSWORD", "Password123!")
    c = httpx.Client(base_url=BASE, timeout=120)
    tok = login(c, email, password)
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    h = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

    r = c.post("/api/data_sources", json={
        "name": f"Warehouse {uuid.uuid4().hex[:4]}", "type": "postgresql", "config": PG,
        "credentials": {"user": os.environ.get("PG_USER", "bow"), "password": os.environ.get("PG_PASSWORD", "bowpw")},
        "auth_policy": "system_only", "is_public": True,
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    }, headers=h)
    r.raise_for_status()
    ds_id = r.json()["id"]
    # Indexing is async: wait for the catalog, then enable the tables the charts read.
    names: list[str] = []
    for _ in range(120):
        fr = c.get(f"/api/data_sources/{ds_id}/full_schema", headers=h)
        body = fr.json() if fr.status_code == 200 else {}
        items = body.get("tables", body) if isinstance(body, dict) else body
        names = [t.get("name") for t in items] if isinstance(items, list) else []
        if {"sales", "tile_config"} <= {str(n).split(".")[-1] for n in names}:
            break
        time.sleep(1)
    r = c.put(f"/api/data_sources/{ds_id}/update_tables_status", json={"activate": names, "deactivate": []},
              headers=h)
    r.raise_for_status()

    r = c.post("/api/reports", json={"title": "Sales (1M orders)", "widget": None, "files": [],
                                      "data_sources": [ds_id]}, headers=h)
    r.raise_for_status()
    report_id = r.json()["id"]
    artifact_id, steps = asyncio.run(seed_graph(report_id))

    r = c.post(f"/api/artifacts/{artifact_id}/publish", json={}, headers=h)
    r.raise_for_status()
    status = {}
    for _ in range(240):
        status = c.get(f"/api/artifacts/{artifact_id}/publish", headers=h).json()
        if (status.get("published_release_id") or status.get("release_id")) and \
                status.get("status") not in ("running", "queued", "publishing"):
            break
        time.sleep(1)
    r = c.put(f"/api/artifacts/{artifact_id}/sharing", json={"visibility": "internal"}, headers=h)
    r.raise_for_status()
    print(json.dumps({"report_id": report_id, "artifact_id": artifact_id, "data_source_id": ds_id,
                      "publish": status, "steps": steps}, indent=2))


if __name__ == "__main__":
    main_()
