# Feedback Loop — "do a Snyk scan; if high/critical, fix"

Scheduled security sweep of all four Snyk surfaces (frontend yarn deps, backend
uv deps, Dockerfile base image, Snyk Code SAST) at `--severity-threshold=high`.
Follows `.agents/skills/security-scan/SKILL.md` and
`docs/snyk-dependency-scanning.md`.

## Scope of the scan

`SNYK_TOKEN="$SNYK_PAT" snyk ...` against `HEAD` (`8def1c9`, VERSION `0.0.654`),
org `yochze`. Snyk CLI `1.1309.1`, `uv 0.11.32`, Python 3.13. Backend scanned
against the **installed** locked venv (Snyk's pip path needs the real env), per
`docs/snyk-dependency-scanning.md` — the requirements list was derived from
`uv pip freeze` of the synced `.venv` so Snyk's set matches `uv.lock` exactly.
The native `snyk test --file=uv.lock` path still **403**s on this org (the hidden
SBOM-convert endpoint is not entitled for the `SNYK_PAT`), exactly as the docs
note.

**No remediable High/Critical this sweep, and nothing changed.** All four
surfaces read **0 Open** High/Critical. Every High/Critical that Snyk reports is
already covered by a valid, committed, time-boxed `.snyk` ignore (backend +
frontend), none of which has expired (all expire **2026-12-21**; today is
2026-12-15). Snyk reports **`fixedIn: []` / `isUpgradable: false`** for every one
of them, so there is no version bump to apply. No new finding appeared that the
policy did not already cover, so **no dependency version, lockfile, application
code, or `.snyk` policy changed** — this PR adds only this report. A full backend
boot + health baseline and the route-level unit suite were still run to confirm
the tree is healthy (see "All loads well").

## Findings → actions (High/Critical only)

| Surface | Result | Action |
|---|---|---|
| Frontend deps (yarn) | **0 Open** High/Critical (1243 deps; 12 ignored by policy: 6 critical, 6 high) | None — ignores valid, all expire 2026-12-21 |
| Backend deps (uv/pip) | **0 Open** High/Critical (307 deps; 5 ignored by `backend/.snyk`: 3 critical, 2 high) | None remediable — every finding `fixedIn: []`; ignores valid (expire 2026-12-21). See the carry-over table below. |
| Container (`ubuntu:24.04`) | **0 High/Critical** (92 deps; "most secure version of the selected base image") | None |
| Snyk Code (SAST) | **5 × High** (1 path-traversal + 1 SSL-verify + 3 XSS) | No code change — the same by-design false positives as prior sweeps (nothing new); suppress via Snyk web UI (see "Action required") |

Remediable (fixable-by-upgrade) High/Critical across the dependency + container
surfaces this sweep: **0**. Net Open High/Critical after the sweep: **0** on all
four surfaces.

## Backend ignored findings (carried over, all `fixedIn: []`) — unchanged

All five were already present in `backend/.snyk` from prior sweeps, each with a
full reachability analysis in the policy file. Re-verified this sweep: each reads
**Ignored**, not Open, and Snyk still reports **no fixed version** for any of
them. Severity/ID only below — the exploit detail and reachability reasoning live
in the committed `backend/.snyk`, which is where this repo keeps it (public
repo — unpatched specifics are not re-printed here):

| Snyk ID | Severity | Fixed version | Posture (per `backend/.snyk`) |
|---|---|---|---|
| `SNYK-PYTHON-CURLCFFI-23775794` | Critical | none (`fixedIn: []`) | Accepted — not reachable (both callers pin redirects off + re-validate via the egress guard) |
| `SNYK-PYTHON-ORJSON-24169316` | Critical | none (`fixedIn: []`) | Accepted — not reachable (numpy serialize path unused) |
| `SNYK-PYTHON-ORJSON-24223713` | Critical | none (`fixedIn: []`) | **Accepted risk — reachable**; no upstream fix; code mitigation explicitly left to a maintainer decision (see below) |
| `SNYK-PYTHON-ORJSON-24337611` | High | none (`fixedIn: []`) | Accepted — org-authenticated data only |
| `SNYK-PYTHON-HTTPX-23352778` | High | none (`fixedIn: []`) | Accepted — availability-only, trusted upstream |

### The one reachable Critical — needs a maintainer call, not an autofix

`SNYK-PYTHON-ORJSON-24223713` (Critical) is the only reachable one, and its
`backend/.snyk` entry is explicit that the code mitigation "regresses
orjson-optimized hot paths and is left to a maintainer decision in the PR." This
scheduled sweep did **not** make that change on its own: it is a performance /
architecture tradeoff on the row-serialization hot path, reserved for a human.
There is also still **no version to upgrade to** — orjson is pinned
`>=3.11.0,<4` (lock `3.11.9`); the latest release `3.13.0` is still vulnerable
(`fixedIn: []`) and would additionally expose the sibling CVE-2026-120505. The
ignore remains the correct posture until a fixed orjson ships; **re-review on its
2026-12-21 expiry.**

## Snyk Code (SAST) — 5 Highs, all by-design false positives (unchanged)

`snyk code test --severity-threshold=high` → **5** Highs, the same set as prior
sweeps (nothing new introduced). Re-read each site this sweep to confirm the
guard is still in place (line numbers drift as the files move):

| Finding | Location | Why it is a false positive |
|---|---|---|
| Path Traversal | `backend/app/routes/broadcast.py:481` | The DB-sourced path is confined to `FILES_DIR` by `ensure_within(...)` (raises `UnsafePathError`) before any filesystem access — Snyk can't see the sanitizer. |
| SSL Verification Bypass | `backend/app/ai/llm/decisions.py:304` | `verify` drops to `False` only on an admin's explicit `verify_ssl=False` opt-in for a self-hosted LLM endpoint; default is `True` (shared SSL context). |
| XSS | `backend/app/routes/artifact.py:641` | HTML-export endpoint; `Content-Disposition: attachment` + `no-store` + nosniff, permission-gated. Emitting HTML *is* the feature. |
| XSS | `backend/app/routes/dashboard.py:1154` | Published-dashboard HTML export; same attachment/nosniff gating. |
| XSS | `backend/app/routes/report.py:1213` | Public-share HTML export; same gating. |

No code change (per the repo's "only change code for a real finding" stance).
Snyk Code ignores cannot be written via `.snyk` (Snyk limitation), and the
entitlement-limited `SNYK_PAT` 403s on the web-UI ignore API — see "Action
required".

## "All loads well" — verification after the triage

This sweep changed **no** dependency versions, lockfiles, application code, or
`.snyk` policy (only this report is added), so the running artifact is
byte-identical to `HEAD` (`git status` clean; `uv lock --check` consistent). A
real stack boot + health baseline was still run to confirm the tree is healthy,
via `tools/agent/boot_stack.sh --dev` (fresh sandbox, `BOW_SANDBOX_DEVBOX` unset):

| Check | Command / location | Result |
|---|---|---|
| Health + security-headers unit tests | `pytest tests/unit/test_health.py tests/unit/test_security_headers.py` | ✅ **71 passed** in 0.58s |
| orjson + both call sites import & serialize | `import orjson` + `json_response({...})` + `import app.ee.encryption.types` | ✅ orjson `3.11.9`; `json_response` returns a `Response`; both modules import |
| Backend boot (migrations + startup) | `alembic upgrade head` + `python main.py` | ✅ `Uvicorn running on 0.0.0.0:8000`, version `0.0.654` |
| `GET /health` (liveness) | `backend/main.py:291` | ✅ `200` `{"status":"ok","version":"0.0.654",...}` |
| `GET /health/ready` (readiness — DB + scheduler) | `backend/main.py:310` | ✅ `200` — database `ok` (10.63ms), scheduler `ok, running, leader` |
| Routing / middleware | `GET /api/config/i18n`, `GET /nonexistent` | ✅ `200` and `404` |
| Frontend boot + API proxy | `node`/`nuxt dev` on `:3000`, `GET /api/config/i18n` via `:3000` | ✅ `200` (page) and `200` (proxied to `:8000`) |

Observation (non-blocking, pre-existing): the boot surfaces `DeprecationWarning`s
for `@app.on_event("startup"/"shutdown")` in `main.py` — flagged in prior sweeps
too; worth a dedicated lifespan migration, but not introduced here.

## Re-scan commands (reproduce → verify)

```bash
export SNYK_TOKEN="$SNYK_PAT"

# Frontend — 0 Open High/Critical (12 ignored by policy)
( cd frontend && snyk test --severity-threshold=high --org=yochze )

# Backend — 0 Open High/Critical (5 ignored by backend/.snyk). Installed venv.
cd backend
uv sync --frozen --extra dev && uv pip install --python .venv/bin/python pip
uv pip freeze --python .venv/bin/python | grep -E '^[A-Za-z0-9_.-]+==' \
  | grep -ivE '^(pip|setuptools|wheel)==' > /tmp/req.txt
snyk test --file=/tmp/req.txt --package-manager=pip --command=.venv/bin/python \
  --skip-unresolved=true --severity-threshold=high --policy-path=.snyk --org=yochze
rm /tmp/req.txt   # do not commit
# NOTE: an out-of-tree --file needs --policy-path=.snyk so backend/.snyk is read.

# Container base image — 0 High/Critical
snyk container test ubuntu:24.04 --file=Dockerfile --severity-threshold=high --org=yochze

# Snyk Code (SAST) — 5 Highs, all by-design false positives (see above)
snyk code test --severity-threshold=high --org=yochze
```

Observed this sweep: backend `Open: 0 [ 0 CRITICAL  0 HIGH ]`,
`Ignored: 5 [ 3 CRITICAL  2 HIGH ]`; frontend `Open: 0`, 12 ignored.

## Action required (outside this repo — Snyk web UI)

Two items both need the Snyk **web UI** (the entitlement-limited `SNYK_PAT`
`403`s on the ignore API, so they can't be scripted from here):

1. **The 5 Snyk Code Highs** cannot be ignored via `.snyk` (Snyk limitation).
   Add an **Ignore** for each in the Snyk web UI (app.snyk.io → `bagofwords`
   project → Code issues) with the rationale above, so they stop re-firing each
   sweep.
2. **All dependency ignores expire 2026-12-21** (6 days out). The next sweep on
   or after that date must re-review each: drop any whose CVE now has a fixed
   version and bump it, and in particular decide the `orjson` reachable-Critical
   mitigation if orjson still ships no fix.
