# Feedback Loop — "do a Snyk scan; if high/critical, fix"

Scheduled security sweep of all four Snyk surfaces (frontend yarn deps, backend
uv deps, Dockerfile base image, Snyk Code SAST) at `--severity-threshold=high`,
remediating the remediable High/Critical findings and triaging the rest.
Follows `.agents/skills/security-scan/SKILL.md` and
`docs/snyk-dependency-scanning.md`.

## Scope of the scan

`SNYK_TOKEN="$SNYK_PAT" snyk ...` against `HEAD` (`b700b56`, VERSION `0.0.649`),
org `yochze`. Snyk CLI `1.1309.1`, `uv 0.11.32`. Backend scanned against the
**installed** locked venv (Snyk's pip path needs the real env), per the docs —
the requirements list was derived from `uv pip freeze` of the synced `.venv` so
Snyk's set matches the installed env exactly. The native `snyk test
--file=uv.lock` path still **403**s on this org (the hidden SBOM-convert
endpoint is not entitled for the `SNYK_PAT`), exactly as the docs note.

**One new Critical this sweep** — an orjson out-of-bounds write (CVE-2026-120506,
CVSS 9.3) — which has **no fixed version in any release** and is **not reachable**
in this backend, so it is accepted under a time-boxed `.snyk` ignore with a full
reachability analysis (mirrored into `backend/.snyk`), alongside the two no-fix
backend findings carried from the 2026-12-06/08 sweeps (curl-cffi SSRF, httpx2
resource-allocation). **No dependency version or application code changed this
sweep** — the only edits are to the three `.snyk` policy files. Frontend,
container and Snyk Code carry **0 remediable** High/Critical: the 5 Snyk Code
Highs are the same by-design false positives as prior sweeps (nothing new).

Housekeeping: the expired `SNYK-JS-NODEFORGE-19635204` ignore (High, CVSS 8.7)
was **removed** from `frontend/.snyk` and the repo-root `.snyk` on its
2026-12-07 re-review date — node-forge now resolves to `1.4.3`, which Snyk no
longer reports for that advisory, so the ignore matched nothing.

## Findings → actions (High/Critical only)

| Surface | Finding (Snyk ID) | Severity | Action |
|---|---|---|---|
| Backend deps | Out-of-bounds Write in `orjson` (`SNYK-PYTHON-ORJSON-24169316`, CVE-2026-120506, CVSS 9.3, `[0,]`) | **Critical** | **ACCEPTED — not reachable** (no fixed version in any release). New time-boxed `.snyk` + `backend/.snyk` ignore (expires 2026-12-21) with the reachability analysis below. |
| Backend deps | SSRF in `curl-cffi` (`SNYK-PYTHON-CURLCFFI-23775794`, CVE-2026-144579, CVSS 9.2) | **Critical** | **ACCEPTED — not reachable** (no fixed version); time-boxed `backend/.snyk` ignore from 2026-12-06 still valid (expires 2026-12-21). Unchanged. |
| Backend deps | Resource Allocation in `httpx2` (`SNYK-PYTHON-HTTPX2-23745956`, CVE-2026-142230, CVSS 8.2) | High | **ACCEPTED** — availability-only, trusted-upstream; time-boxed `backend/.snyk` ignore from 2026-12-06 still valid (expires 2026-12-21). Unchanged. |
| Frontend deps | — | — | **0 Open High/Critical** (1243 deps; 12 ignored by policy: 6 critical, 6 high) |
| Frontend deps (hygiene) | `node-forge` (`SNYK-JS-NODEFORGE-19635204`, High) | High | **IGNORE REMOVED** — expired 2026-12-07; node-forge upgraded to `1.4.3` and Snyk no longer reports this advisory. Only `SNYK-JS-NODEFORGE-23188830` (Medium) remains, below threshold. |
| Container (`ubuntu:24.04`) | — | — | **0 High/Critical** (92 deps, 16 vulns: 0 critical, 0 high, 13 medium, 3 low) |
| Snyk Code (SAST) | 5 × High (1 path-traversal + 1 SSL + 3 XSS) | High | **No code change** — the same by-design false positives as prior sweeps; suppress via Snyk web UI (see "Action required"). |

Remediable (fixable-by-upgrade) High/Critical across the dependency + container
surfaces this sweep: **0**. Net Open High/Critical after the sweep: **0** on all
four surfaces.

## The new Critical — `orjson` out-of-bounds write (`SNYK-PYTHON-ORJSON-24169316`)

CVE-2026-120506, Critical, **CVSS 9.3** (`CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H`,
CWE-787), disclosed 2026-12-08. The heap overflow is in orjson's Rust
`NumpyF64Array::write`: it reserves only `size_of::<f64>()` (8 bytes) per element
for the output buffer, but a float64 can render to as many as 24 bytes of JSON
text, and no per-element capacity check runs (the upstream bounds checks are
`debug_assert!`, compiled out of release wheels). Serializing a crafted NumPy
float64 array sized to cross an allocation boundary therefore overflows the heap.

### Why it is not reachable here

The bug is **serialize-only** and reached **only** through
`orjson.dumps(<numpy float64 array>, option=OPT_SERIALIZE_NUMPY)`:

- Without `OPT_SERIALIZE_NUMPY`, orjson raises `TypeError` on a numpy value and
  never enters the numpy writer.
- `orjson.loads` is not affected at all.

The **only two consumers of `OPT_SERIALIZE_NUMPY` in the entire dependency tree**
are FastAPI's `ORJSONResponse` and plotly's figure JSON serializer
(`plotly/io/_json.py:147`) — and **both are unused** by this backend:

- `backend/main.py:163` builds `FastAPI()` with **no `default_response_class`**,
  so responses use Starlette's stdlib `JSONResponse`, and `ORJSONResponse`
  appears **nowhere** in `backend/app`. Row-heavy payloads go through
  `app/core/json_response.py`, which calls `orjson.dumps` **without** the numpy
  option and, on `orjson.JSONEncodeError`, **falls back to the stdlib writer** —
  so even a stray numpy object would raise and fall back, never reaching the
  numpy path.
- `plotly` is pulled in **only** by the `verticapy` connector and is **never
  imported in `backend/app`**; DataFrame→JSON serialization uses pandas
  `.to_json()`, not plotly/orjson.

The app's own two orjson call sites never pass the numpy option:

- `app/core/json_response.py` — `orjson.dumps(data)` (no option; stdlib fallback).
- `app/ee/encryption/types.py` — `_orjson.dumps(value, option=OPT_NON_STR_KEYS)`
  on write; `_orjson.loads(raw)` on read (reads **app-written, decrypted** data,
  and `loads` is not the vulnerable path anyway).

Transitive consumers are safe too: `trino` uses orjson only for `json.loads`
(lines 768, 1556 — deserialize), and `clickhouse_connect` binds `orjson.dumps`
with **no option** (a numpy value would `TypeError`).

### Why there is no upgrade

Every orjson version is affected (semver `[0,]`, `fixedIn []`); the latest
`3.13.0` is still vulnerable, and bumping there would additionally expose the
sibling CVE-2026-120505 (3.12+). orjson therefore stays pinned `>=3.11.0,<4`
(lock `3.11.9`). Accepted as not-reachable and time-boxed to **2026-12-21**
(the Dec nuxt-4 cohort). Re-review on expiry: drop the ignore and bump the
moment a fixed orjson ships, and re-check reachability if the backend ever
adopts `ORJSONResponse` or server-side plotly JSON serialization.

The entry was added to **both** `backend/.snyk` (which the backend pip scan reads
via `--policy-path=.snyk`) and the repo-root `.snyk` (the documented mirror).

## The accepted no-fix backend findings (`backend/.snyk`) — unchanged

Both carried over with their full reachability analyses; neither has a fixed
version yet and both ignores are time-boxed to **2026-12-21** (not reached).
Re-verified they still read **Ignored**, not Open, in this sweep's backend scan:

- **curl-cffi SSRF** (`SNYK-PYTHON-CURLCFFI-23775794`, CVE-2026-144579, Critical,
  CVSS 9.2) — **not reachable**: both shipped curl-cffi call sites
  (`app/ai/http/safe_client.py`, `app/ai/tools/implementations/web_fetch.py`)
  use `allow_redirects=False` and re-validate every hop through the repo's own
  egress guard (`app/core/egress.py`).
- **httpx2 Resource Allocation** (`SNYK-PYTHON-HTTPX2-23745956`, CVE-2026-142230,
  High, CVSS 8.2) — availability-only, reached only by the MCP SDK's HTTP client
  talking to an **admin-configured** upstream (`Policy.ADMIN`).

## Frontend housekeeping — expired node-forge ignore removed

`SNYK-JS-NODEFORGE-19635204` (Improper Verification of Cryptographic Signature,
High, CVSS 8.7) was time-boxed to **2026-12-07**, which has now passed. On
re-review: node-forge resolves to **1.4.3** in `frontend/yarn.lock`, and Snyk no
longer reports that advisory for it (the frontend scan reads `Open: 0` with the
ignore gone — if it still applied, an expired ignore would surface it as Open).
The only node-forge finding left is `SNYK-JS-NODEFORGE-23188830` (**Medium**),
below the High/Critical sweep threshold. The dead ignore was removed from
`frontend/.snyk` and the repo-root `.snyk`, each replaced with a `NOTE` recording
why (matching the repo's oauthlib/thrift removal convention). The other 11
frontend ignores remain valid (all expire 2026-12-21).

## Snyk Code (SAST) — 5 Highs, all by-design false positives (unchanged)

`snyk code test --severity-threshold=high` → **5** Highs, the same set as the
2026-12-06/08 sweeps (nothing new introduced):

| Finding | Location | Why it is a false positive |
|---|---|---|
| Path Traversal | `backend/app/routes/broadcast.py` | The only HTTP input is a FastAPI-typed, bounds-checked index; the served path is server-stored delivery metadata behind `delivery_for_recipient` authz, built at write time through a strict allowlist sanitizer. |
| SSL Verification Bypass | `backend/app/ai/llm/decisions.py:304` | `verify` drops to `False` only on an admin's explicit opt-in for a self-hosted LLM endpoint; defaults to `True`. |
| XSS | `backend/app/routes/artifact.py:637` | HTML-export endpoint; `Content-Disposition: attachment` + `nosniff` + `no-store`, permission-gated; emitting HTML *is* the feature. |
| XSS | `backend/app/routes/dashboard.py:1151` | Published-dashboard HTML export; same attachment/nosniff gating. (Line shifted from 1183 as the file moved; same finding.) |
| XSS | `backend/app/routes/report.py:1211` | Public-share HTML export; same gating. |

No code change (per the repo's "only change code for a real finding" stance).
Snyk Code ignores cannot be written via `.snyk` (Snyk limitation), and the
entitlement-limited `SNYK_PAT` 403s on the web-UI ignore API — see "Action
required".

## "All loads well" — verification after the triage

This sweep changed **only the three `.snyk` policy files** — no dependency
versions, no lockfiles, no application code — and `.snyk` files have **zero
runtime or build effect**, so the running artifact is byte-identical to `HEAD`
(`uv lock --check` consistent; `git diff --name-only` = `.snyk`, `backend/.snyk`,
`frontend/.snyk` only). A real backend boot + health baseline was still run to
confirm the tree is healthy:

| Check | Command / location | Result |
|---|---|---|
| `.snyk` files parse | `yaml.safe_load` on all three | ✅ all valid YAML |
| orjson + both call sites import & serialize | `import orjson` + `json_response({...})` + `import app.ee.encryption.types` | ✅ orjson `3.11.9`; `json_response` returns bytes; both modules import |
| Backend boot (migrations + startup) | `alembic upgrade head` + `python main.py` | ✅ `Uvicorn running on 0.0.0.0:8000`, 0 tracebacks, version `0.0.649` |
| `GET /health` (liveness) | `backend/main.py:291` | ✅ `200` `{"status":"ok","version":"0.0.649",...}` |
| `GET /health/ready` (readiness — DB + scheduler) | `backend/main.py:310` | ✅ `200` — database `ok` (1.86ms), scheduler `ok, running, leader` |
| Routing / middleware | `GET /api/config/i18n`, `GET /nonexistent` | ✅ `200` and `404` |
| Route-level unit tests | `pytest tests/unit/test_health.py tests/unit/test_security_headers.py` | ✅ **71 passed** in 0.40s |

Observation (non-blocking, pre-existing): the boot surfaces `DeprecationWarning`s
for `@app.on_event("startup"/"shutdown")` in `main.py` — flagged in the 2026-12-08
sweep too; worth a dedicated lifespan migration, but not introduced here.

## Re-scan after the triage (reproduce → verify)

```bash
export SNYK_TOKEN="$SNYK_PAT"

# Frontend — 0 Open High/Critical (12 ignored by policy)
( cd frontend && snyk test --severity-threshold=high --org=yochze )

# Backend — 0 Open High/Critical (3 ignored by backend/.snyk). Installed venv.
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

Observed after the triage: backend `Open: 0 [ 0 CRITICAL  0 HIGH ]`,
`Ignored: 3 [ 2 CRITICAL  1 HIGH ]`; frontend `Open: 0`, 12 ignored.

## Action required (outside this repo — Snyk web UI)

The five Snyk **Code** Highs cannot be ignored via `.snyk` (Snyk limitation).
To stop them re-firing each sweep, add an **Ignore** for each in the Snyk web UI
(app.snyk.io → `bagofwords` project → Code issues) with the rationale above — the
SSL/XSS FPs plus the `broadcast.py` path-traversal FP. The entitlement-limited
`SNYK_PAT` 403s on the web-UI ignore API, so this must be done interactively.
