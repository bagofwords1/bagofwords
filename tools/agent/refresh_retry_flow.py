#!/usr/bin/env python3
"""Drive the refresh-retry loop against the live sandbox (refretry01;
docs/feedback-loops/2026-12-08-dashboard-refresh-retry.md).

Each command prints JSON lines; run from anywhere with the dashboard id:

    refresh_retry_flow.py --artifact <id> --warehouse /abs/wh.db <command> [args]

Commands:
  status                 the publish status' last_run and the newest refreshes
  settings k=v ...       PUT the dashboard's settings (ints parsed)
  fire-in N              schedule the dashboard to fire N minutes from now
                         (server clock, UTC: the organization has no timezone)
  outage / restore       take the warehouse file away / put it back
  add-orders N           add N orders of 1,000 to the warehouse (new data)
  refresh [bg]           the owner's Refresh (POST /artifacts/{id}/refresh)
  wait-run N             until the dashboard has N refreshes that ended

Passwords come from BOW_PASSWORD (sandbox users only); nothing secret is printed.
"""
import argparse
import json
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")


def say(step: str, **fields) -> None:
    print(json.dumps({"step": step, "at": datetime.now(timezone.utc).strftime("%H:%M:%S"), **fields}, default=str),
          flush=True)


def headers(c: httpx.Client) -> dict:
    r = c.post("/api/auth/jwt/login", data={"username": os.environ.get("BOW_EMAIL", "admin@example.com"),
                                             "password": os.environ.get("BOW_PASSWORD", "Password123!")})
    r.raise_for_status()
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    h["X-Organization-Id"] = str(c.get("/api/organizations", headers=h).json()[0]["id"])
    return h


def runs(c, h, aid, n=8):
    body = c.get(f"/api/artifacts/{aid}/refresh-runs?limit={n}", headers=h).json()
    return [{k: r.get(k) for k in ("trigger", "attempt", "status", "error_source", "error", "started_at")}
            for r in body.get("runs", [])]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--artifact", required=True)
    p.add_argument("--warehouse", required=True)
    p.add_argument("command")
    p.add_argument("args", nargs="*")
    a = p.parse_args()
    c = httpx.Client(base_url=BASE, timeout=180)
    h = headers(c)
    aid, wh, away = a.artifact, a.warehouse, a.warehouse + ".away"

    if a.command == "status":
        last = c.get(f"/api/artifacts/{aid}/publish", headers=h).json().get("last_run")
        say("status", last_run=last, runs=runs(c, h, aid))
    elif a.command == "settings":
        body = {k: (int(v) if v.lstrip("-").isdigit() else v) for k, v in (x.split("=", 1) for x in a.args)}
        r = c.put(f"/api/artifacts/{aid}/settings", json=body, headers=h)
        say("settings", http=r.status_code, sent=body, saved={k: r.json().get(k) for k in body} if r.is_success
            else r.text)
    elif a.command == "fire-in":
        at = datetime.now(timezone.utc) + timedelta(minutes=int(a.args[0]))
        cron = f"{at.minute} {at.hour} * * *"
        r = c.put(f"/api/artifacts/{aid}/settings", json={"cron_schedule": cron, "refresh_on_view": False},
                  headers=h)
        say("fire-in", cron=cron, fires_at=at.strftime("%H:%M"), http=r.status_code)
    elif a.command == "outage":
        os.replace(wh, away)
        say("outage", warehouse_exists=os.path.exists(wh))
    elif a.command == "restore":
        if os.path.exists(away):
            os.replace(away, wh)
        say("restore", warehouse_exists=os.path.exists(wh))
    elif a.command == "add-orders":
        target = wh if os.path.exists(wh) else away
        conn = sqlite3.connect(target)
        conn.executemany("INSERT INTO orders (region, amount) VALUES (?, ?)",
                         [("north", 1000)] * int(a.args[0]))
        conn.commit()
        n, total = conn.execute("SELECT COUNT(*), SUM(amount) FROM orders").fetchone()
        conn.close()
        say("add-orders", orders=n, revenue=total)
    elif a.command == "refresh":
        bg = "?background=true" if a.args[:1] == ["bg"] else ""
        r = c.post(f"/api/artifacts/{aid}/refresh{bg}", headers=h)
        body = r.json()
        say("refresh", http=r.status_code, status=body.get("status"), error=body.get("error"),
            error_code=body.get("error_code"), run_id=body.get("run_id"))
    elif a.command == "wait-run":
        want, deadline = int(a.args[0]), time.time() + float(a.args[1] if len(a.args) > 1 else 600)
        while time.time() < deadline:
            ended = [r for r in runs(c, h, aid, 50) if r["status"] not in ("running",)]
            if len(ended) >= want:
                break
            time.sleep(3)
        last = c.get(f"/api/artifacts/{aid}/publish", headers=h).json().get("last_run")
        say("wait-run", ended=len(ended), newest=ended[0] if ended else None, last_run=last)
    else:
        raise SystemExit(f"unknown command {a.command}")


if __name__ == "__main__":
    main()
