#!/usr/bin/env python3
"""Live loop for "prepare on share" (dashboard_prerun.prepare_shared): a
per-reader dashboard shared with people who never opened it prepares their
charts right away, so their first open has nothing left to run.

Steps, each printed as one JSON line:
  setting   turn the organization's pre-run on (default) or off (--off: the "before")
  forget    the readers never opened it: their visits and their own chart results are removed
  unshare   the dashboard is shared with nobody ("Specific people", empty list)
  share     the owner shares it with the readers (PUT /sharing)
  wait      until the share's pre-run ends (skipped with --off): who was prepared, who was skipped
  open      each reader opens it: charts left to run, and seconds until their last chart is current

Runs against the live sandbox backend and its database, from backend/ with
the server's environment (like dashboard_prerun_flow.py):

    cd backend && TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/runjobs.db \\
      BOW_ENCRYPTION_KEY=... .venv/bin/python ../tools/agent/dashboard_share_prerun_flow.py \\
      --artifact <id> --owner admin@example.com --reader reader1@example.com --reader reader2@example.com

Passwords come from BOW_PASSWORD (sandbox users only); nothing secret is printed.
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time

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


def _db():
    sys.path.insert(0, os.getcwd())  # backend/: the server's entrypoint registers every model
    import main  # noqa: F401
    from app.dependencies import async_session_maker
    return async_session_maker


async def forget(artifact_id: str, user_ids: list[str]) -> dict:
    from sqlalchemy import delete

    from app.models.dashboard_visit import DashboardVisit
    from app.models.step_user_result import StepUserResult

    async with _db()() as db:
        visits = await db.execute(delete(DashboardVisit).where(DashboardVisit.artifact_id == artifact_id,
                                                               DashboardVisit.user_id.in_(user_ids)))
        results = await db.execute(delete(StepUserResult).where(StepUserResult.user_id.in_(user_ids)))
        await db.commit()
        return {"visits": visits.rowcount, "results": results.rowcount}


async def share_run(artifact_id: str, since: float) -> dict:
    from datetime import datetime

    from sqlalchemy import func, select

    from app.ee.audit.models import AuditLog
    from app.models.dashboard_refresh_run import DashboardRefreshRun
    from app.models.dashboard_run_job import DashboardRunJob

    async with _db()() as db:
        run = (await db.execute(
            select(DashboardRefreshRun).where(DashboardRefreshRun.artifact_id == artifact_id,
                                              DashboardRefreshRun.trigger == "share",
                                              DashboardRefreshRun.started_at >= datetime.utcfromtimestamp(since))
            .order_by(DashboardRefreshRun.started_at.desc()).limit(1))).scalar()
        audit = (await db.execute(
            select(AuditLog.details).where(AuditLog.action == "dashboard.prerun",
                                           AuditLog.resource_id == artifact_id,
                                           AuditLog.created_at >= datetime.utcfromtimestamp(since))
            .order_by(AuditLog.created_at.desc()).limit(1))).scalar()
        if run is None:
            return {"audit": audit}
        rows = (await db.execute(
            select(DashboardRunJob.user_id, DashboardRunJob.status, func.count())
            .where(DashboardRunJob.prerun_id == str(run.id))
            .group_by(DashboardRunJob.user_id, DashboardRunJob.status))).all()
        return {"run": {"status": run.status, "people": run.people_total, "succeeded": run.steps_succeeded,
                        "total": run.steps_total}, "audit": audit,
                "jobs": [{"user": u, "status": s, "n": n} for u, s, n in rows]}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--artifact", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--reader", action="append", default=[])
    p.add_argument("--off", action="store_true", help="the organization's pre-run off: the before")
    p.add_argument("--timeout", type=int, default=600)
    args = p.parse_args()
    aid = args.artifact

    with httpx.Client(base_url=BASE, timeout=120) as client:
        owner = login(client, args.owner)
        readers = {email: login(client, email) for email in args.reader}
        ids = {email: client.get("/api/users/me", headers=h).json()["id"] for email, h in readers.items()}

        r = client.put("/api/organization/settings", headers=owner,
                       json={"config": {"dashboard_prerun_with_user_signins": {"value": not args.off}}})
        say("setting", status=r.status_code, prerun=not args.off)
        say("forget", **asyncio.run(forget(aid, list(ids.values()))))
        r = client.put(f"/api/artifacts/{aid}/sharing", headers=owner, json={"visibility": "shared", "user_ids": []})
        say("unshare", status=r.status_code)

        since = time.time() - 1
        t0 = time.monotonic()
        r = client.put(f"/api/artifacts/{aid}/sharing", headers=owner,
                       json={"visibility": "shared", "user_ids": list(ids.values())})
        say("share", status=r.status_code, seconds=round(time.monotonic() - t0, 2), people=len(ids))

        if not args.off:
            state = {}
            while time.monotonic() - t0 < args.timeout:
                state = asyncio.run(share_run(aid, since))
                if state.get("run") and state["run"]["status"] not in ("running", "finishing"):
                    break
                if not state.get("run") and state.get("audit") and time.monotonic() - t0 > 10:
                    break  # nobody to prepare: audited, no run
                time.sleep(2)
            say("wait", seconds=round(time.monotonic() - t0, 1), **state)

        for email, headers in readers.items():
            t1 = time.monotonic()
            tab = f"share-flow-{int(t1)}"
            r = client.post(f"/api/d/{aid}/runs", headers=headers, json={"tab_id": tab, "trigger": "open"})
            body = r.json() if r.status_code == 200 else {"detail": r.text[:200]}
            jobs = body.get("jobs") or []
            left = len(jobs)
            statuses = {}
            while jobs and time.monotonic() - t1 < args.timeout:
                listed = client.get(f"/api/d/{aid}/runs", headers=headers, params={"tab_id": tab})
                items = listed.json().get("jobs", []) if listed.status_code == 200 else []
                statuses = {}
                for j in items:
                    statuses[j.get("status")] = statuses.get(j.get("status"), 0) + 1
                if items and not any(j.get("status") in ("queued", "running") for j in items):
                    break
                time.sleep(1)
            say("open", reader=email, status=r.status_code, left_to_run=left, statuses=statuses,
                seconds_until_current=round(time.monotonic() - t1, 1))


if __name__ == "__main__":
    main()
