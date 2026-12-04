#!/usr/bin/env python3
"""Measure what a reader waits for on a published dashboard: the old blocking
run against the per-tile jobs (docs/feedback-loops/2026-12-04-dashboard-per-tile-loading.md).

    BOW_TOKEN=... BOW_ORG=... python tools/agent/dashboard_tiles_probe.py <artifact_id> old
    BOW_TOKEN=... BOW_ORG=... python tools/agent/dashboard_tiles_probe.py <artifact_id> jobs [--trigger refresh]
    BOW_TOKEN=... BOW_ORG=... python tools/agent/dashboard_tiles_probe.py <artifact_id> jobs --stop-after 2
    BOW_TOKEN=... BOW_ORG=... python tools/agent/dashboard_tiles_probe.py <artifact_id> jobs --close-after 3

`old`: POST /d/{id}/run, the page's wait before this change (nothing shows
until every chart is done).
`jobs`: POST /d/{id}/runs, then follow GET /d/{id}/runs/stream; prints when
each chart ends (seconds from the click) and the time to the first and last.
`--stop-after N`: press Stop after N charts ended (`--stop-at S`: S seconds in). `--close-after S`: close
the tab (stop following and sending heartbeats) S seconds in; the jobs then end
`unwatched` after the grace period, which the probe checks from history.
Tokens come from the environment only.
"""
import argparse
import json
import os
import sys
import threading
import time
import uuid

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")


def headers():
    return {"Authorization": f"Bearer {os.environ['BOW_TOKEN']}", "X-Organization-Id": os.environ["BOW_ORG"]}


def old(aid):
    t0 = time.monotonic()
    r = httpx.post(f"{BASE}/api/d/{aid}/run", headers=headers(), timeout=900)
    took = time.monotonic() - t0
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    out = {"mode": "old", "http": r.status_code, "first_chart_s": round(took, 1), "all_charts_s": round(took, 1),
           **{k: body.get(k) for k in ("steps_total", "steps_succeeded", "steps_failed", "executed_as")}}
    print(json.dumps(out))


def jobs(aid, trigger, stop_after, close_after, stop_at=0.0):
    tab = f"probe-{uuid.uuid4().hex[:8]}"
    ended: dict[str, dict] = {}
    t0 = time.monotonic()
    done = threading.Event()
    closed = threading.Event()

    def follow():
        with httpx.stream("GET", f"{BASE}/api/d/{aid}/runs/stream", params={"tab_id": tab}, headers=headers(),
                          timeout=httpx.Timeout(None, connect=10)) as s:
            event = None
            last_beat = time.monotonic()
            for line in s.iter_lines():
                if closed.is_set():
                    return
                # A tab says it is open (the server cannot see a closed
                # stream): answer the stream's frames, as the page does.
                if time.monotonic() - last_beat >= 8:
                    last_beat = time.monotonic()
                    httpx.post(f"{BASE}/api/d/{aid}/runs/heartbeat", json={"tab_id": tab}, headers=headers(),
                               timeout=10)
                if line.startswith("event:"):
                    event = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and event == "job":
                    job = json.loads(line[5:])
                    if job["status"] in ("succeeded", "failed", "cancelled", "superseded") and job["id"] in wanted:
                        if job["id"] not in ended:
                            ended[job["id"]] = {"at_s": round(time.monotonic() - t0, 1), "status": job["status"],
                                                "result": job.get("result_status"), "rows": job.get("rows"),
                                                "cancel_reason": job.get("cancel_reason")}
                            print(json.dumps({"chart_ended": ended[job["id"]]}), flush=True)
                        if len(ended) >= len(wanted):
                            done.set()
                            return

    r = httpx.post(f"{BASE}/api/d/{aid}/runs", json={"tab_id": tab, "trigger": trigger}, headers=headers(),
                   timeout=60)
    accepted_s = round(time.monotonic() - t0, 2)
    body = r.json()
    if r.status_code != 200:
        print(json.dumps({"http": r.status_code, "body": body}))
        sys.exit(1)
    wanted = {j["id"] for j in body["jobs"] if j["status"] in ("queued", "running")}
    for j in body["jobs"]:
        if j["id"] not in wanted:
            ended[j["id"]] = {"at_s": accepted_s, "status": j["status"]}
    print(json.dumps({"queued": len(wanted), "joined_or_done": len(body["jobs"]) - len(wanted),
                      "skipped": body.get("skipped"), "accepted_s": accepted_s}), flush=True)
    if not wanted:
        return
    th = threading.Thread(target=follow, daemon=True)
    th.start()
    stopped = False
    while not done.is_set():
        time.sleep(0.2)
        if not stopped and ((stop_after and len(ended) >= stop_after) or
                            (stop_at and time.monotonic() - t0 >= stop_at)):
            stopped = True
            s = httpx.post(f"{BASE}/api/d/{aid}/runs/stop", headers=headers(), timeout=30).json()
            print(json.dumps({"stop_pressed_s": round(time.monotonic() - t0, 1), **s}), flush=True)
        if close_after and time.monotonic() - t0 >= close_after:
            closed.set()
            print(json.dumps({"tab_closed_s": round(time.monotonic() - t0, 1)}), flush=True)
            break
    if closed.is_set():
        return
    times = sorted(v["at_s"] for k, v in ended.items() if k in wanted)
    statuses: dict[str, int] = {}
    for k in wanted:
        statuses[ended[k]["status"]] = statuses.get(ended[k]["status"], 0) + 1
    print(json.dumps({"mode": "jobs", "accepted_s": accepted_s, "first_chart_s": times[0] if times else None,
                      "all_charts_s": times[-1] if times else None, "statuses": statuses}))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("artifact_id")
    p.add_argument("mode", choices=["old", "jobs"])
    p.add_argument("--trigger", default="refresh")
    p.add_argument("--stop-after", type=int, default=0)
    p.add_argument("--close-after", type=float, default=0)
    p.add_argument("--stop-at", type=float, default=0, help="press Stop S seconds in")
    a = p.parse_args()
    if a.mode == "old":
        old(a.artifact_id)
    else:
        jobs(a.artifact_id, a.trigger, a.stop_after, a.close_after, a.stop_at)


if __name__ == "__main__":
    main()
