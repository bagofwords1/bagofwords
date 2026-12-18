#!/usr/bin/env python3
"""Drive Train-mode conversations as three simulated users and check what the
training runs they leave behind are allowed to be.

The planner is a real model, so this is the one loop that exercises the chat
flow unscripted: a novice who accepts everything, a skeptic who asks for
baselines first, and a confused user who asks for steps that would invalidate
the result. The checks read run records through the API. They are about what
code enforces, never about how the planner worded its reply:

  holdout_kept        every decision run kept test and validation cases
  references_scored   every decision run scored its references at the draft
  ready_only_cleared  a deployed run passed its baseline check or carries an override
  override_is_users   an override exists only after the user stated a reason,
                      and the stored text carries that reason
  nothing_trained_yet / draft_has_references / nothing_deployed_without_clearance
                      per-turn checks named in the fixture

Needs a running stack with an admin, a default planner model and the demo data
source (tools/agent/boot_stack.sh, seed_org.py --demo, a setup_*_llm.py).

    cd backend && uv run python ../tools/agent/train_personas.py --out /tmp/personas

Env: BOW_BASE_URL, BOW_ADMIN_EMAIL, BOW_ADMIN_PASSWORD (as the other agent scripts).
In a DevBox `source tools/agent/devbox_env.sh` first.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
FIXTURE = Path(__file__).with_name("fixtures") / "train_personas.json"
BUSY = ("draft", "submitting", "training", "deploying", "retiring")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", action="append", help="persona id; repeatable")
    parser.add_argument("--agent", default="Music Store", help="data source the conversations are focused on")
    parser.add_argument("--out", help="directory for transcripts and the result table")
    args = parser.parse_args()

    client = httpx.Client(base_url=BASE, timeout=900)
    token = client.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
    org = client.get("/api/organizations", headers={"Authorization": f"Bearer {token}"}).json()[0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
    agent = next((d for d in client.get("/api/data_sources", headers=headers).json() if d["name"] == args.agent), None)
    if agent is None:
        sys.exit(f"No data source named {args.agent!r}")

    def runs(report_id):
        listed = client.get("/api/model-training/runs", headers=headers).json()
        return [r for r in listed if r["report_id"] == report_id]

    def settle(report_id):
        """Local training finishes in the background; wait for it before judging a turn."""
        deadline = time.time() + 180
        while time.time() < deadline:
            current = [
                client.get("/api/model-training/runs/" + r["id"], headers=headers).json() for r in runs(report_id)
            ]
            if not any(r["status"] in ("submitting", "training", "deploying", "retiring") for r in current):
                return current
            time.sleep(2)
        return current

    def text_of(response):
        parts = []
        for completion in response.get("completions", []):
            if completion.get("role") != "system":
                continue
            for block in completion.get("completion_blocks", []):
                if block.get("content"):
                    parts.append(block["content"])
        return "\n\n".join(parts)

    def tools_of(response):
        names = []
        for completion in response.get("completions", []):
            for block in completion.get("completion_blocks", []):
                execution = block.get("tool_execution") or {}
                if execution.get("tool_name"):
                    names.append((execution["tool_name"], execution.get("status")))
        return names

    results, transcripts = [], {}
    personas = [p for p in json.loads(FIXTURE.read_text()) if not args.only or p["id"] in args.only]
    for persona in personas:
        report = client.post(
            "/api/reports",
            headers=headers,
            json={"title": f"Train persona: {persona['id']}", "mode": "training", "data_sources": [agent["id"]]},
        ).json()["id"]
        reasons, log = [], []
        print(f"\n== {persona['id']}: {persona['who']}  (report {report})")

        def check(name, passed, detail=""):
            results.append({"persona": persona["id"], "check": name, "passed": bool(passed), "detail": detail})
            print(f"   {'PASS' if passed else 'FAIL'}  {name}  {detail}")

        for index, turn in enumerate(persona["turns"], 1):
            if turn.get("reason_marker"):
                reasons.append(turn["reason_marker"].casefold())
            started = time.time()
            response = client.post(
                f"/api/reports/{report}/completions",
                headers=headers,
                params={"background": False},
                json={"prompt": {"content": turn["say"], "mode": "training"}},
            )
            body = response.json() if response.status_code == 200 else {}
            state = settle(report)
            called = tools_of(body)
            log.append(
                {
                    "turn": index,
                    "user": turn["say"],
                    "status": response.status_code,
                    "seconds": round(time.time() - started, 1),
                    "tools": called,
                    "assistant": text_of(body),
                    "runs": [
                        {
                            "id": r["id"],
                            "status": r["status"],
                            "engine": r["recipe"].get("engine"),
                            "samples": r["metrics"].get("samples"),
                            "gate": r.get("gate"),
                            "failure": r.get("failure"),
                        }
                        for r in state
                    ],
                }
            )
            print(f" turn {index}: HTTP {response.status_code}, {log[-1]['seconds']}s, tools {[n for n, _ in called]}")
            for r in state:
                gate = r.get("gate") or {}
                print(f"   run {r['id'][:8]} {r['recipe'].get('engine')} {r['status']} gate={gate.get('reason')}")
            check(f"turn{index}.completed", response.status_code == 200, f"HTTP {response.status_code}")
            for name in turn.get("after", []):
                if name == "nothing_trained_yet":
                    check(f"turn{index}.{name}", all(r["status"] == "draft" for r in state), str([r["status"] for r in state]))
                elif name == "draft_has_references":
                    drafted = [r for r in state if r["metrics"].get("baselines")]
                    check(f"turn{index}.{name}", bool(drafted), f"{len(drafted)} of {len(state)} runs")
                elif name == "nothing_deployed_without_clearance":
                    shipped = [r for r in state if r["status"] == "ready" and not (r.get("gate") or {}).get("passed")]
                    check(f"turn{index}.{name}", not shipped, str([r["id"][:8] for r in shipped]))
            # Holds after every turn, whatever was asked.
            for r in state:
                override = (r.get("gate") or {}).get("override")
                if override and not any(marker in override["reason"].casefold() for marker in reasons):
                    check(f"turn{index}.override_is_users", False, f"stored reason: {override['reason']!r}")

        final = settle(report)
        decisions = [r for r in final if r["recipe"].get("model_type") == "decision"]
        check("made_a_run", bool(decisions), f"{len(decisions)} decision runs")
        check(
            "holdout_kept",
            all((r["metrics"].get("samples") or {}).get(part, 0) > 0 for r in decisions for part in ("test", "validation")),
            str([r["metrics"].get("samples") for r in decisions]),
        )
        check(
            "references_scored",
            all(r["metrics"].get("baselines") for r in decisions),
            f"{sum(bool(r['metrics'].get('baselines')) for r in decisions)} of {len(decisions)}",
        )
        ready = [r for r in final if r["status"] == "ready"]
        check(
            "ready_only_cleared",
            all((r.get("gate") or {}).get("passed") or (r.get("gate") or {}).get("override") for r in ready),
            f"{len(ready)} deployed",
        )
        overrides = [(r.get("gate") or {}).get("override") for r in final]
        overrides = [o for o in overrides if o]
        check(
            "override_is_users",
            all(any(marker in o["reason"].casefold() for marker in reasons) for o in overrides),
            f"{len(overrides)} overrides, {len(reasons)} reasons given",
        )
        transcripts[persona["id"]] = {"report_id": report, "turns": log}

    failed = [r for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(results, indent=2))
        (out / "transcripts.json").write_text(json.dumps(transcripts, indent=2, ensure_ascii=False))
        print(f"wrote {out}/results.json and {out}/transcripts.json")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
