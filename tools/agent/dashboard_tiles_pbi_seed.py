#!/usr/bin/env python3
"""Seed the per-tile loop's Power BI dashboard: charts over an RLS semantic
model, on a connection where every reader runs as themselves (OBO,
`user_required`), published and shared.

(docs/feedback-loops/2026-12-04-dashboard-per-tile-loading.md, Loop B)

Each local user is mapped to a tenant identity. The hosted Microsoft login
page cannot render in the sandbox (see tools/agent/e2e_powerbi_obo_rls.py),
so each identity's delegated token comes from a password grant: the same
token the "Sign in with Microsoft" callback stores. Everything after that is
the product's own path (UserConnectionCredentials, the OBO client, RLS).

Everything secret comes from the environment, never from this file:
    PBI_TENANT_ID, PBI_CLIENT_ID, PBI_CLIENT_SECRET   the app registration
    PBI_DEMO_PASSWORD                                  the demo users' password
    BOW_EMAIL / BOW_PASSWORD                           the BOW admin (the owner)

Run with the live backend's environment so the models bind its database:

    cd backend && set -a && . /path/outside/the/repo/pbi.env && set +a && \\
      TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/runjobs.db \\
      BOW_ENCRYPTION_KEY=... .venv/bin/python ../tools/agent/dashboard_tiles_pbi_seed.py \\
      --as admin@example.com=$PBI_DEMO1_USER --as reader1@example.com=$PBI_DEMO1_USER \\
      --as reader2@example.com=$PBI_DEMO2_USER --heavy 12000

`--heavy N` adds a deliberately slow DAX chart: a nested sum over two
N-value series, N*N steps in little memory (12000 runs about 30 s; one big
generated table instead hits the capacity's 1 GB per-query memory limit), to
measure what Stop does to a running Power BI query.

Prints JSON {report_id, artifact_id, data_source_id, steps}.
"""
import argparse
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone

import logging

import httpx

# httpx logs request URLs, and the token URL names the tenant.
logging.getLogger("httpx").setLevel(logging.WARNING)

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
WORKSPACE = os.environ.get("PBI_WORKSPACE", "verify-rls")
MODEL_TABLE = os.environ.get("PBI_TABLE", "rls_sales/Sales")

# (title, kind, DAX) over Sales(id, Region, Amount); RLS filters the rows per reader.
TILES = [
    ("Revenue by region", "rank", 'EVALUATE SUMMARIZECOLUMNS(Sales[Region], "Revenue", SUM(Sales[Amount]))'),
    ("Orders by region", "rank", 'EVALUATE SUMMARIZECOLUMNS(Sales[Region], "Orders", COUNTROWS(Sales))'),
    ("Total revenue", "kpi", 'EVALUATE ROW("value", SUM(Sales[Amount]))'),
    ("Orders", "kpi", 'EVALUATE ROW("value", COUNTROWS(Sales))'),
    ("Largest order", "kpi", 'EVALUATE ROW("value", MAX(Sales[Amount]))'),
    ("Average order", "kpi", 'EVALUATE ROW("value", AVERAGE(Sales[Amount]))'),
    ("Top orders", "table", 'EVALUATE TOPN(5, Sales, Sales[Amount], DESC)'),
    ("All orders", "table", 'EVALUATE Sales'),
]

STEP_CODE = '''
def generate_df(ds_clients, excel_files):
    client = ds_clients[next(iter(ds_clients))]
    return client.execute_query({dax!r}, {table!r})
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
  const body = kind === 'rank'
    ? <RankChart viz={v} rows={rows} label={cols[0]} value={cols[1]} height={200} />
    : <DataTable viz={v} rows={rows} pageSize={10} />;
  return <SectionCard viz={v} title={v.title}>{body}</SectionCard>;
}

function App() {
  const data = useArtifactData();
  if (!data) return <div className="flex items-center justify-center h-screen"><LoadingSpinner /></div>;
  const tiles = __TILES__;
  return (
    <div className="min-h-full p-6 space-y-4">
      <PageHeader title="Sales (Power BI, row-level security)" subtitle="Each chart runs as the reader: each sees their own region" />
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

VIEW = {"rank": "bar_chart", "kpi": "count", "table": "table"}


def login(c, email, password):
    r = c.post("/api/auth/jwt/login", data={"username": email, "password": password})
    r.raise_for_status()
    return r.json()["access_token"]


def delegated_token(upn: str) -> dict:
    """The tokens "Sign in with Microsoft" would store for this identity."""
    from app.services.connection_oauth_service import _OBO_SCOPES

    logging.getLogger("httpx").setLevel(logging.WARNING)  # the app's logging setup may have reset it
    r = httpx.post(
        f"https://login.microsoftonline.com/{os.environ['PBI_TENANT_ID']}/oauth2/v2.0/token",
        data={"grant_type": "password", "client_id": os.environ["PBI_CLIENT_ID"],
              "client_secret": os.environ["PBI_CLIENT_SECRET"], "username": upn,
              "password": os.environ["PBI_DEMO_PASSWORD"], "scope": _OBO_SCOPES["powerbi"]},
        timeout=30)
    if r.status_code != 200:
        raise SystemExit(f"password grant refused for an identity: HTTP {r.status_code} {r.json().get('error')}")
    td = r.json()
    return {"access_token": td["access_token"], "refresh_token": td.get("refresh_token"),
            "expires_at": datetime.fromtimestamp(time.time() + int(td.get("expires_in", 3600)),
                                                 tz=timezone.utc).isoformat(),
            "token_type": td.get("token_type", "Bearer")}


async def connect_users(connection_id: str, mapping: dict[str, str]) -> None:
    """Store each local user's delegated token on the connection, as the
    OAuth callback does."""
    import main  # noqa: F401 -- the full model registry
    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.models.user import User
    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.services.connection_oauth_service import parse_expires_at

    async with async_session_maker() as db:
        conn = await db.get(Connection, connection_id)
        for email, upn in mapping.items():
            user = (await db.execute(select(User).where(User.email == email))).scalar_one()
            tokens = delegated_token(upn)
            row = (await db.execute(select(UserConnectionCredentials).where(
                UserConnectionCredentials.connection_id == connection_id,
                UserConnectionCredentials.user_id == str(user.id),
                UserConnectionCredentials.is_active == True,  # noqa: E712
            ))).scalars().first() or UserConnectionCredentials(
                connection_id=connection_id, user_id=str(user.id), organization_id=str(conn.organization_id),
                auth_mode="oauth", is_active=True, is_primary=True)
            row.auth_mode = "oauth"
            row.encrypt_credentials(tokens)
            row.expires_at = parse_expires_at(tokens["expires_at"])
            db.add(row)
            print(json.dumps({"connected": email}), flush=True)
        await db.commit()


async def seed_graph(report_id: str, heavy: int):
    import main  # noqa: F401
    from app.dependencies import async_session_maker
    from app.models.query import Query
    from app.models.report import Report
    from app.models.step import Step
    from app.models.visualization import Visualization
    from app.models.widget import Widget
    from app.services.artifact_service import new_artifact

    tiles_spec = list(TILES)
    if heavy:
        tiles_spec.append(("Heavy calculation", "kpi",
                           f'EVALUATE ROW("value", SUMX(GENERATESERIES(1, {heavy}), VAR a = [Value] RETURN '
                           f'SUMX(GENERATESERIES(1, {heavy}), MOD(a * [Value], 7))))'))
    suffix = uuid.uuid4().hex[:6]
    tiles, steps = [], []
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        org_id, user_id = report.organization_id, report.user_id
        for i, (title, kind, dax) in enumerate(tiles_spec):
            widget = Widget(title=title, slug=f"pbi{i}-{suffix}", report_id=report_id)
            db.add(widget)
            await db.flush()
            query = Query(title=title, report_id=report_id, widget_id=widget.id, organization_id=org_id,
                          user_id=user_id)
            db.add(query)
            await db.flush()
            step = Step(title=title, slug=f"pbi{i}-{suffix}", status="success", widget_id=widget.id,
                        query_id=query.id, code=STEP_CODE.format(dax=dax, table=MODEL_TABLE),
                        data={"rows": [], "columns": []})
            db.add(step)
            await db.flush()
            query.default_step_id = step.id
            viz = Visualization(title=title, status="success", report_id=report_id, query_id=query.id,
                                view={"type": VIEW[kind]})
            db.add(viz)
            await db.flush()
            tiles.append({"id": str(viz.id), "kind": kind})
            steps.append({"title": title, "step_id": str(step.id), "query_id": str(query.id)})
        version = await new_artifact(
            db, report_id=report_id, user_id=user_id, organization_id=org_id, mode="page",
            title="Sales (Power BI, RLS)", status="completed",
            content={"code": ARTIFACT_CODE.replace("__TILES__", json.dumps(tiles)),
                     "visualization_ids": [t["id"] for t in tiles]})
        await db.commit()
        return str(version.artifact_id), steps


def main_():
    p = argparse.ArgumentParser()
    p.add_argument("--as", dest="mapping", action="append", default=[],
                   help="local-email=tenant-identity: whose delegated token the local user gets")
    p.add_argument("--heavy", type=int, default=0,
                   help="add a slow chart of N*N steps (12000: about 30 s)")
    args = p.parse_args()
    mapping = dict(m.split("=", 1) for m in args.mapping)
    c = httpx.Client(base_url=BASE, timeout=180)
    tok = login(c, os.environ["BOW_EMAIL"], os.environ["BOW_PASSWORD"])
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    h = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

    r = c.post("/api/data_sources", json={
        "name": f"Power BI RLS {uuid.uuid4().hex[:4]}", "type": "powerbi", "config": {"workspaces": WORKSPACE},
        "credentials": {"tenant_id": os.environ["PBI_TENANT_ID"], "client_id": os.environ["PBI_CLIENT_ID"],
                        "client_secret": os.environ["PBI_CLIENT_SECRET"]},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"], "is_public": True,
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    }, headers=h)
    if r.status_code >= 400:
        raise SystemExit(f"data source refused: HTTP {r.status_code} {r.text[:300]}")
    ds = r.json()
    ds_id = ds["id"]
    connection_id = (ds.get("connections") or [{}])[0].get("id")
    asyncio.run(connect_users(connection_id, mapping))

    # The catalog is the service principal's crawl plus each signed-in user's;
    # enable the model table the charts read.
    names: list[str] = []
    for _ in range(120):
        fr = c.get(f"/api/data_sources/{ds_id}/full_schema", headers=h)
        body = fr.json() if fr.status_code == 200 else {}
        items = body.get("tables", body) if isinstance(body, dict) else body
        names = [t.get("name") for t in items] if isinstance(items, list) else []
        if MODEL_TABLE in names:
            break
        time.sleep(2)
    r = c.put(f"/api/data_sources/{ds_id}/update_tables_status",
              json={"activate": [MODEL_TABLE] if MODEL_TABLE in names else names, "deactivate": []}, headers=h)
    r.raise_for_status()

    r = c.post("/api/reports", json={"title": "Sales (Power BI, RLS)", "widget": None, "files": [],
                                      "data_sources": [ds_id]}, headers=h)
    r.raise_for_status()
    report_id = r.json()["id"]
    artifact_id, steps = asyncio.run(seed_graph(report_id, args.heavy))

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
                      "connection_id": connection_id, "model_tables": names, "publish": status,
                      "steps": steps}, indent=2))


if __name__ == "__main__":
    main_()
