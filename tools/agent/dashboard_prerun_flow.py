#!/usr/bin/env python3
"""Loop B of the viewer pre-run (docs/feedback-loops/2026-12-04-dashboard-viewer-prerun.md):
a scheduled per-reader dashboard prepares each recent reader's charts, and a
reader then opens it with nothing left to run.

Steps, each printed as one JSON line:
  visit     each reader opens the dashboard (GET /api/d/{id}): their visit is recorded
  schedule  the owner sets a daily schedule; the settings dialog's estimate
  fire      the schedule fires now (the APScheduler entrypoint, in this process;
            the server's runners pick the queued background jobs up)
  wait      until the pre-run's charts end: per reader, how long, how many succeeded
  open      each reader asks for their run on open: what is left to run

Runs against the live sandbox backend and its database (run from backend/
with the server's environment so the models bind the same database):

    cd backend && TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/runjobs.db \\
      BOW_ENCRYPTION_KEY=... .venv/bin/python ../tools/agent/dashboard_prerun_flow.py \\
      --artifact <id> --owner admin@example.com --reader reader1@example.com --reader reader2@example.com

Passwords come from BOW_PASSWORD (sandbox users only); nothing secret is printed.
"""
import argparse
import asyncio
import json
import os
import time

import logging

import httpx

# httpx logs request URLs; a token URL names the tenant.
logging.getLogger("httpx").setLevel(logging.WARNING)

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")


def say(step: str, **fields) -> None:
    print(json.dumps({"step": step, **fields}, default=str), flush=True)


def login(client: httpx.Client, email: str) -> dict:
    r = client.post("/api/auth/jwt/login", data={"username": email, "password": os.environ["BOW_PASSWORD"]})
    r.raise_for_status()
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    orgs = client.get("/api/organizations", headers=headers).json()
    headers["X-Organization-Id"] = str(orgs[0]["id"])
    return headers


async def fire(artifact_id: str) -> None:
    from unittest.mock import patch

    import sys
    sys.path.insert(0, os.getcwd())  # backend/: the server's entrypoint registers every model
    import main  # noqa: F401
    from app.services import dashboard_refresh

    # The multi-worker claim is infrastructure: this process is the one firing.
    with patch("app.services.dashboard_refresh.claim_scheduled_run", return_value=True):
        await dashboard_refresh.scheduled_refresh(artifact_id)


async def prerun_state(artifact_id: str) -> dict:
    from sqlalchemy import func, select

    from app.dependencies import async_session_maker
    from app.models.dashboard_refresh_run import DashboardRefreshRun
    from app.models.dashboard_run_job import DashboardRunJob

    async with async_session_maker() as db:
        run = (await db.execute(
            select(DashboardRefreshRun).where(DashboardRefreshRun.artifact_id == artifact_id,
                                              DashboardRefreshRun.people_total.is_not(None))
            .order_by(DashboardRefreshRun.started_at.desc()).limit(1))).scalar()
        if run is None:
            return {}
        rows = (await db.execute(
            select(DashboardRunJob.user_id, DashboardRunJob.status, func.count(),
                   func.min(DashboardRunJob.started_at), func.max(DashboardRunJob.finished_at))
            .where(DashboardRunJob.prerun_id == str(run.id))
            .group_by(DashboardRunJob.user_id, DashboardRunJob.status))).all()
        return {"run": {"id": str(run.id), "status": run.status, "people": run.people_total,
                        "started_at": run.started_at, "finished_at": run.finished_at,
                        "succeeded": run.steps_succeeded, "total": run.steps_total},
                "jobs": [{"user": u, "status": s, "n": n, "first_start": a, "last_end": b} for u, s, n, a, b in rows]}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--artifact", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--reader", action="append", default=[])
    p.add_argument("--cron", default="0 7 * * *")
    p.add_argument("--timeout", type=int, default=600)
    args = p.parse_args()
    aid = args.artifact

    with httpx.Client(base_url=BASE, timeout=60) as client:
        readers = {email: login(client, email) for email in args.reader}
        owner = login(client, args.owner)
        for email, headers in readers.items():
            r = client.get(f"/api/d/{aid}", headers=headers)
            say("visit", reader=email, status=r.status_code)
        time.sleep(1)  # the visit is recorded after the page answers

        r = client.put(f"/api/artifacts/{aid}/settings", headers=owner, json={"cron_schedule": args.cron})
        est = client.get(f"/api/artifacts/{aid}/prerun-estimate", headers=owner).json()
        say("schedule", status=r.status_code, cron=args.cron, estimate=est)

        t0 = time.monotonic()
        asyncio.run(fire(aid))
        state = asyncio.run(prerun_state(aid))
        say("fire", seconds=round(time.monotonic() - t0, 1), run=state.get("run"))

        while time.monotonic() - t0 < args.timeout:
            state = asyncio.run(prerun_state(aid))
            if state and state["run"]["status"] not in ("running", "finishing"):
                break
            time.sleep(2)
        say("wait", seconds=round(time.monotonic() - t0, 1), **state)

        for email, headers in readers.items():
            t1 = time.monotonic()
            r = client.post(f"/api/d/{aid}/runs", headers=headers, json={"tab_id": f"flow-{email}", "trigger": "open"})
            body = r.json() if r.status_code == 200 else {"detail": r.text[:200]}
            say("open", reader=email, status=r.status_code, seconds=round(time.monotonic() - t1, 2),
                left_to_run=len(body.get("jobs") or []))


if __name__ == "__main__":
    main()
