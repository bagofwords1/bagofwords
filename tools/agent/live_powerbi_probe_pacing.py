#!/usr/bin/env python3
"""Live loop for Power BI item-shared model probing (PR #2221): a user's own
catalog with more item-shared models than the probe cap, refreshed through
the product's own API, against a real tenant.

Loop: docs/feedback-loops/powerbi-probe-pacing-live.md

    cd backend
    set -a; . /path/outside/the/repo/pbi.env; set +a     # PBI_* below
    export BOW_ENCRYPTION_KEY=<fixed fernet key>
    uv run python ../tools/agent/live_powerbi_probe_pacing.py serve &   # backend :8000
    uv run python ../tools/agent/live_powerbi_probe_pacing.py setup
    uv run python ../tools/agent/live_powerbi_probe_pacing.py refresh --background
    uv run python ../tools/agent/live_powerbi_probe_pacing.py refresh

`serve` runs the backend on its own SQLite file, with an enterprise license
faked in-process (Power BI is an enterprise connector), and records every
executeQueries attempt the backend sends to Power BI (time, kind, HTTP
status; never a token or a URL) to PROBE_LOG.

`setup` creates the admin and a member through the real API, a Power BI agent
with "Require user authentication" on the service principal (which indexes
the shared catalog), signs the member in as PBI_MEMBER_UPN (a password grant
yields the same delegated token the "Sign in with Microsoft" callback stores:
the hosted login page cannot render in the sandbox), and pads the agent's
catalog with --pad models Power BI no longer has (random ids, which the API
answers 404), so the member's catalog holds more unlisted models than the
probe cap. Real models are untouched; nothing is written to the tenant.

`refresh` refreshes the member's own catalog through
POST /api/connections/{id}/my-schema/refresh (background: the tracked run a
Reindex starts; without: the refresh a user waits on) and reports what the
member can see afterwards and the executeQueries rate the run used.

Secrets come only from the environment: PBI_TENANT_ID, PBI_CLIENT_ID,
PBI_CLIENT_SECRET, PBI_MEMBER_UPN, PBI_DEMO_PASSWORD.
"""
import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DB = Path(os.environ.get("BOW_SANDBOX_DB") or BACKEND / "db" / "pbi_probe_pacing.db").resolve()
PROBE_LOG = Path(os.environ.get("PROBE_LOG") or BACKEND / "db" / "pbi_probe_pacing.requests.jsonl").resolve()
STATE = Path(os.environ.get("STATE") or BACKEND / "db" / "pbi_probe_pacing.state.json").resolve()
PORT = int(os.environ.get("BOW_SANDBOX_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"
ADMIN, MEMBER, PASSWORD = "admin@example.com", "member@example.com", "Password123!"
PAD_WORKSPACE = os.environ.get("PBI_PAD_WORKSPACE", "obo-itemshare2")


def _env_db():
    os.environ.setdefault("BOW_DATABASE_URL", f"sqlite:///{DB}")
    os.environ.setdefault("TEST_DATABASE_URL", f"sqlite:///{DB}")
    os.environ.setdefault("TESTING", "true")


def serve():
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    _env_db()
    if not os.environ.get("BOW_ENCRYPTION_KEY"):
        sys.exit("Set BOW_ENCRYPTION_KEY to a fixed Fernet key: stored credentials depend on it.")
    from app.ee import license as lic

    lic._get_license_key = lambda: "sandbox"
    lic._validate_license_key = lambda key: lic.LicenseInfo(
        licensed=True, tier="enterprise", org_name="pbi-probe-sandbox", features=["rls"],
    )
    lic.clear_license_cache()

    # Record every executeQueries attempt at the HTTP layer (retries included).
    import app.data_sources.clients.powerbi_client as pbi

    lock = threading.Lock()
    real_session = pbi.pinned_session

    def recording_session(*a, **k):
        session = real_session(*a, **k)
        send = session.request

        def request(method, url, *args, **kwargs):
            resp = send(method, url, *args, **kwargs)
            if str(url).endswith("/executeQueries"):
                kind = "probe" if "/myorg/datasets/" in str(url) else "read"
                with lock, open(PROBE_LOG, "a") as f:
                    f.write(json.dumps({"t": time.time(), "kind": kind, "status": resp.status_code}) + "\n")
            return resp

        session.request = request
        return session

    pbi.pinned_session = recording_session

    from alembic.config import Config
    from alembic import command
    command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")

    import uvicorn
    from main import app
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


def _login(c, email):
    r = c.post("/api/auth/jwt/login", data={"username": email, "password": PASSWORD})
    r.raise_for_status()
    tok = r.json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    return {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def _delegated_token(upn):
    import httpx
    from app.services.connection_oauth_service import _OBO_SCOPES

    r = httpx.post(
        f"https://login.microsoftonline.com/{os.environ['PBI_TENANT_ID']}/oauth2/v2.0/token",
        data={"grant_type": "password", "client_id": os.environ["PBI_CLIENT_ID"],
              "client_secret": os.environ["PBI_CLIENT_SECRET"], "username": upn,
              "password": os.environ["PBI_DEMO_PASSWORD"], "scope": _OBO_SCOPES["powerbi"]},
        timeout=30)
    if r.status_code != 200:
        sys.exit(f"password grant refused: HTTP {r.status_code} {r.json().get('error')}")
    td = r.json()
    return {"access_token": td["access_token"], "refresh_token": td.get("refresh_token"),
            "expires_at": datetime.fromtimestamp(time.time() + int(td.get("expires_in", 3600)),
                                                 tz=timezone.utc).isoformat(),
            "token_type": td.get("token_type", "Bearer")}


async def _connect_member_and_pad(connection_id, ds_id, pad):
    import main  # noqa: F401 -- the full model registry
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.models.connection_table import ConnectionTable
    from app.models.datasource_table import DataSourceTable
    from app.models.user import User
    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.services.connection_oauth_service import parse_expires_at

    async with async_session_maker() as db:
        conn = await db.get(Connection, connection_id)
        member = (await db.execute(select(User).where(User.email == MEMBER))).scalar_one()
        tokens = _delegated_token(os.environ["PBI_MEMBER_UPN"])
        row = UserConnectionCredentials(
            connection_id=connection_id, user_id=str(member.id), organization_id=str(conn.organization_id),
            auth_mode="oauth", is_active=True, is_primary=True)
        row.encrypt_credentials(tokens)
        row.expires_at = parse_expires_at(tokens["expires_at"])
        db.add(row)

        # Models the catalog once indexed that Power BI no longer has.
        real = (await db.execute(select(DataSourceTable).where(DataSourceTable.datasource_id == ds_id))).scalars().all()
        ws = next(((t.metadata_json or {}).get("powerbi", {}).get("workspaceId") for t in real
                   if (t.metadata_json or {}).get("powerbi", {}).get("workspaceName") == PAD_WORKSPACE), None)
        if ws is None:
            sys.exit(f"no indexed model in workspace {PAD_WORKSPACE!r} to pad")
        for i in range(pad):
            meta = {"powerbi": {"datasetId": str(uuid.uuid4()), "workspaceId": ws,
                                "workspaceName": PAD_WORKSPACE, "datasetName": f"retired_{i:03d}",
                                "tableName": "T"}}
            cols = [{"name": "id", "dtype": "int64"}]
            ct = ConnectionTable(name=f"retired_{i:03d}/T", connection_id=connection_id, columns=cols,
                                 pks=[], fks=[], metadata_json=meta)
            db.add(ct)
            await db.flush()
            db.add(DataSourceTable(name=f"retired_{i:03d}/T", datasource_id=ds_id, connection_table_id=ct.id,
                                   is_active=False, columns=cols, pks=[], fks=[], metadata_json=meta))
        await db.commit()
        return len(real)


def setup(a):
    import httpx

    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)
    _env_db()
    subprocess.run(
        [sys.executable, str(ROOT / "tools" / "agent" / "seed_org.py"), "--base-url", BASE, "--email", ADMIN,
         "--password", PASSWORD, "--org-name", "PBI probe sandbox", "--invite", MEMBER, "--db-path", str(DB)],
        capture_output=True, text=True, check=True, cwd=BACKEND)
    with sqlite3.connect(DB) as db:
        db.execute("UPDATE users SET is_verified = 1 WHERE email IN (?, ?)", (ADMIN, MEMBER))
    with httpx.Client(base_url=BASE, timeout=600, trust_env=False) as c:
        h = _login(c, ADMIN)
        c.put("/api/organization/onboarding", json={"completed": True, "dismissed": True}, headers=h)
        r = c.post("/api/data_sources", headers=h, json={
            "name": "Power BI (item-shared)", "type": "powerbi", "config": {},
            "credentials": {"tenant_id": os.environ["PBI_TENANT_ID"], "client_id": os.environ["PBI_CLIENT_ID"],
                            "client_secret": os.environ["PBI_CLIENT_SECRET"]},
            "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"], "is_public": True,
            "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
        })
        if r.status_code >= 400:
            sys.exit(f"data source refused: HTTP {r.status_code} {r.text[:300]}")
        ds = r.json()
        cid = ds["connections"][0]["id"]
        # Index the shared catalog with the service principal (an admin Reindex).
        c.post(f"/api/connections/{cid}/reindex", headers=h).raise_for_status()
        for _ in range(1800):
            p = c.get(f"/api/connections/{cid}/indexing", headers=h)
            if p.status_code == 200 and p.json().get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(1)
        indexed = p.json().get("status")
    real = asyncio.run(_connect_member_and_pad(cid, ds["id"], a.pad))
    STATE.write_text(json.dumps({"data_source_id": ds["id"], "connection_id": cid}))
    print(json.dumps({"shared_catalog_indexing": indexed, "real_model_tables": real, "padded_models": a.pad,
                      "data_source_id": ds["id"], "connection_id": cid}, indent=1))


async def _member_view(ds_id):
    import main  # noqa: F401
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.user import User
    from app.models.user_data_source_overlay import UserDataSourceTable

    async with async_session_maker() as db:
        member = (await db.execute(select(User).where(User.email == MEMBER))).scalar_one()
        rows = (await db.execute(select(UserDataSourceTable).where(
            UserDataSourceTable.data_source_id == ds_id,
            UserDataSourceTable.user_id == str(member.id)))).scalars().all()
    models = lambda rs: sorted({r.table_name.split("/")[0] for r in rs})
    return models([r for r in rows if r.is_accessible]), models([r for r in rows if not r.is_accessible])


def refresh(a):
    import httpx

    sys.path.insert(0, str(BACKEND))
    os.chdir(BACKEND)
    _env_db()
    state = json.loads(STATE.read_text())
    cid, ds_id = state["connection_id"], state["data_source_id"]
    with httpx.Client(base_url=BASE, timeout=1800, trust_env=False) as c:
        h = _login(c, MEMBER)
        start = time.time()
        r = c.post(f"/api/connections/{cid}/my-schema/refresh",
                   params={"background": str(a.background).lower()}, headers=h)
        body = r.json()
        status = r.status_code
        if a.background and status == 200:
            while True:
                p = c.get(f"/api/connections/{cid}/indexing", params={"scope": "user"}, headers=h).json()
                if p.get("status") in ("completed", "failed", "cancelled"):
                    body = {"job": p.get("status"), "error": p.get("error"),
                            "unreadable": len((p.get("stats") or {}).get("unreadable_datasets") or [])}
                    break
                time.sleep(2)
        end = time.time()
    accessible, revoked = asyncio.run(_member_view(ds_id))
    log = [json.loads(line) for line in PROBE_LOG.read_text().splitlines()] if PROBE_LOG.exists() else []
    run = sorted(x["t"] - start for x in log if start <= x["t"] <= end + 1)
    kinds = Counter((x["kind"], x["status"]) for x in log if start <= x["t"] <= end + 1)
    busiest = max((sum(1 for b in run if s <= b < s + 60) for s in run), default=0)
    print(json.dumps({
        "mode": "background" if a.background else "waited", "http": status, "result": body,
        "seconds": round(end - start, 1),
        "member_accessible_models": len(accessible),
        "member_accessible_real": [m for m in accessible if not m.startswith("retired_")],
        "member_accessible_retired": sum(1 for m in accessible if m.startswith("retired_")),
        "member_revoked_models": len(revoked),
        "executeQueries": dict((f"{k}:{s}", n) for (k, s), n in sorted(kinds.items())),
        "busiest_minute": busiest,
    }, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["serve", "setup", "refresh"])
    p.add_argument("--pad", type=int, default=93)
    p.add_argument("--background", action="store_true")
    a = p.parse_args()
    {"serve": lambda: serve(), "setup": lambda: setup(a), "refresh": lambda: refresh(a)}[a.cmd]()
