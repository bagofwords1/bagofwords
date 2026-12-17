# Feedback Loop — "do a Snyk scan; if high/critical, fix"

Scheduled security sweep of all four Snyk surfaces (frontend yarn deps, backend
uv deps, Dockerfile base image, Snyk Code SAST) at `--severity-threshold=high`,
fixing the remediable High/Critical findings and triaging the rest. Follows
`.agents/skills/security-scan/SKILL.md` and `docs/snyk-dependency-scanning.md`.

## Scope of the scan

`SNYK_TOKEN="$SNYK_PAT" snyk ...` against `HEAD` (`e45fbd3`, VERSION `0.0.648`),
org `yochze`. Snyk CLI `1.1309.1`, `uv 0.11.32`. Backend scanned against the
**installed** locked venv (Snyk's pip path needs the real env), per the docs —
the requirements list was derived from `uv pip freeze` of the synced `.venv` so
Snyk's set matches the installed env exactly. The native `snyk test --file=uv.lock`
path still **403**s on this org (the hidden SBOM-convert endpoint is not entitled
for the `SNYK_PAT`), exactly as the docs note.

**One remediable High fixed this sweep** — a FastAPI DoS (CVSS 8.7) — whose only
fixed version (`fastapi 0.163.2`) dragged the whole OpenTelemetry stack forward
one release train (a documented transitive-cap chain; analysis below). The two
backend no-fix High/Critical from the 2026-12-06 sweep (the curl-cffi SSRF and
the httpx2 resource-allocation DoS) remain accepted under their time-boxed
`.snyk` ignores (expiry `2026-12-21`, not yet reached). Frontend, container and
Snyk Code carry **0 remediable** High/Critical: the 5 Snyk Code Highs are the
same by-design false positives as prior sweeps (nothing new).

## Findings → actions (High/Critical only)

| Surface | Finding (Snyk ID) | Severity | Action |
|---|---|---|---|
| Backend deps | Inefficient Algorithmic Complexity in `fastapi` (`SNYK-PYTHON-FASTAPI-23787148`, CVSS 8.7, `[0.123.2,0.163.2)`) | **High** | **FIXED** — `fastapi 0.138.0 → 0.163.2` in `pyproject.toml` + `uv.lock`; forced the otel-stack bump below |
| Backend deps | otel stack (transitive-cap chain forced by the fastapi fix) | — | **BUMPED** — `opentelemetry-*` core `1.42.1 → 1.46.1`, instrumentation `0.63b1 → 0.67b1` (fastapi 0.163.2 now requires `opentelemetry-api>=1.44.0`) |
| Backend deps | SSRF in `curl-cffi` (`SNYK-PYTHON-CURLCFFI-23775794`, CVE-2026-144579, CVSS 9.2) | **Critical** | **ACCEPTED — not reachable** (no fixed version); time-boxed `.snyk` ignore from 2026-12-06 still valid (expires 2026-12-21) |
| Backend deps | Resource Allocation in `httpx2` (`SNYK-PYTHON-HTTPX2-23745956`, CVE-2026-142230, CVSS 8.2) | High | **ACCEPTED** — availability-only, trusted-upstream; time-boxed `.snyk` ignore from 2026-12-06 still valid (expires 2026-12-21) |
| Frontend deps | — | — | **0 Open High/Critical** (1243 deps; 11 ignored by policy: 6 critical, 5 high) |
| Container (`ubuntu:24.04`) | — | — | **0 High/Critical** (92 deps, 16 vulns: 0 critical, 0 high, 13 medium, 3 low) |
| Snyk Code (SAST) | 5 × High (1 path-traversal + 1 SSL + 3 XSS) | High | **No code change** — the same by-design false positives as 2026-12-06; suppress via Snyk web UI |

Remediable High/Critical across the dependency + container surfaces this sweep:
**1 → 0**.

## The backend fix (`backend/pyproject.toml` + `backend/uv.lock`)

### FastAPI DoS — `SNYK-PYTHON-FASTAPI-23787148` (High, CVSS 8.7)

Inefficient Algorithmic Complexity, vulnerable range `[0.123.2,0.163.2)`, so the
pinned `fastapi 0.138.0` was exposed. CVSS vector `AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H`
— a network-reachable, no-auth **availability** (DoS) bug, which for an HTTP
framework on the request path is the worst exposure profile. **Only** fixed in
`0.163.2` (no earlier patch line), so the pin was widened
`>=0.138.0,<0.139` → `>=0.163.2,<0.164`.

starlette (`1.3.1`) and pydantic (`2.13.4`) already satisfy fastapi 0.163.2's
requirements (`starlette>=0.46.0`, `pydantic>=2.9.0`) and **did not move**.

### The forced OpenTelemetry bump (transitive-cap chain)

fastapi 0.163.2 added a **base** (non-extra) dependency on
`opentelemetry-api>=1.44.0` (recent FastAPI ships built-in OTel), which collided
with the project's otel stack pinned at `>=1.42.1,<1.43`:

```
Because fastapi==0.163.2 depends on opentelemetry-api>=1.44.0 and your
project depends on opentelemetry-api>=1.42.1,<1.43, ... unsatisfiable.
```

This is the exact "transitive caps — let `uv lock` surface the chain and bump
each blocker" trap the skills warn about. The otel Python packages move as one
release train (core `1.XX` ↔ instrumentation `0.(XX+21)bN`), so all nine pins
were moved together to the current stable minor:

- core (`api`, `sdk`, `exporter-otlp`, `-proto-grpc`, `-proto-http`): `1.42.1 → 1.46.1`
- instrumentation (`-fastapi`, `-sqlalchemy`, `-httpx`, `-logging`): `0.63b1 → 0.67b1`

Kept on a single minor (`<1.47` / `<0.68`) so the sdk/exporter/instrumentation
ABI stays internally consistent — the whole stack is loaded together in
`backend/app/core/otel.py`. The move also clears the two medium `opentelemetry-api`
advisories (fixed `>=1.45.1`) as a free side effect, though those were out of
this sweep's High/Critical scope.

`uv lock --check` is consistent. Only the fastapi + otel tree moves in the lock:
`fastapi 0.138.0→0.163.2`, the nine otel packages above, their shared transitives
(`opentelemetry-proto`, `-semantic-conventions`, `-util-http`, `-instrumentation`,
`-instrumentation-asgi`, `-exporter-otlp-proto-common` → `1.46.1`/`0.67b1`), two
new otel split-packages (`opentelemetry-exporter-otlp-common`,
`opentelemetry-exporter-http-transport` `0.67b1`), and fastapi 0.163.2's own new
base deps (`annotated-doc 0.0.4`, `typing-inspection 0.4.2`).

## The accepted no-fix backend findings (`.snyk` + `backend/.snyk`) — unchanged

Both carried over from 2026-12-06 with their full reachability analyses; neither
has a fixed version yet and both ignores are time-boxed to **2026-12-21** (not
reached). Re-verified they still read **Ignored**, not Open, in this sweep's
backend scan (`Ignored: 2 [ 1 CRITICAL  1 HIGH ]`):

- **curl-cffi SSRF** (`SNYK-PYTHON-CURLCFFI-23775794`, CVE-2026-144579, Critical,
  CVSS 9.2) — **not reachable**: both shipped curl-cffi call sites
  (`app/ai/http/safe_client.py`, `app/ai/tools/implementations/web_fetch.py`)
  use `allow_redirects=False` and re-validate every hop through the repo's own
  egress guard (`app/core/egress.py`), which already blocks the exact addresses
  the CVE's `'safe'`-mode bypass relies on. See the 2026-12-06 sweep doc for the
  empirical block-list proof.
- **httpx2 Resource Allocation** (`SNYK-PYTHON-HTTPX2-23745956`, CVE-2026-142230,
  High, CVSS 8.2) — availability-only, reached only by the MCP SDK's HTTP client
  talking to an **admin-configured** upstream (`Policy.ADMIN`), never
  attacker-controlled inbound data; analogous to the long-accepted httpx entry.

## Snyk Code (SAST) — 5 Highs, all by-design false positives (unchanged)

`snyk code test --severity-threshold=high` → **5** Highs, byte-identical set to
2026-12-06 (nothing new introduced since):

| Finding | Location | Why it is a false positive |
|---|---|---|
| Path Traversal | `backend/app/routes/broadcast.py:470` | The only HTTP input is `index: int` (FastAPI-typed, bounds-checked); the served path is server-stored delivery metadata behind `delivery_for_recipient` authz, built at write time through a strict allowlist sanitizer. |
| SSL Verification Bypass | `backend/app/ai/llm/decisions.py:304` | `verify` drops to `False` only on an admin's explicit opt-in for a self-hosted LLM endpoint; defaults to `True`. |
| XSS | `backend/app/routes/artifact.py:637` | HTML-export endpoint; `Content-Disposition: attachment` + `nosniff` + `no-store`, permission-gated; emitting HTML *is* the feature. |
| XSS | `backend/app/routes/dashboard.py:1183` | Published-dashboard HTML export; same attachment/nosniff gating. |
| XSS | `backend/app/routes/report.py:1211` | Public-share HTML export; same gating. |

No code change (per the repo's "only change code for a real finding" stance).
Snyk Code ignores cannot be written via `.snyk`, and the entitlement-limited
`SNYK_PAT` 403s on the web-UI ignore API — see "Action required" below.

## "All loads well" — verification after the fixes

All changes are dependency version bumps — **no application code changed** — but
this sweep moved the **web framework itself** (fastapi) and the **ASGI
instrumentation layer** (otel), so verification centered on a real backend boot
(which registers every router — FastAPI validates all route signatures and
dependencies at registration, so a breaking 0.163 change would throw there) plus
the health baseline and a direct exercise of the bumped otel instrumentors.
Frontend was not touched this sweep, so no frontend build was needed.

| Check | Command / location | Result |
|---|---|---|
| Backend boot (migrations + app startup) with upgraded deps | `alembic upgrade head` + `python main.py` | ✅ `Application startup complete`, `Uvicorn running on 0.0.0.0:8000`, 0 tracebacks, version `0.0.648` |
| `GET /health` (liveness) | `backend/main.py:291` | ✅ `200` `{"status":"ok","version":"0.0.648",...}` |
| `GET /health/ready` (readiness — DB + scheduler) | `backend/main.py:310` | ✅ `200` `{"status":"ok","checks":{"database":"ok" (0.97ms),"scheduler":"ok, running, leader"}}` |
| Routing / middleware | `GET /api/config/i18n`, `GET /nonexistent` | ✅ `200` and `404` |
| OTel instrumentors wire against fastapi 0.163.2 | `FastAPIInstrumentor.instrument_app` + SQLAlchemy/httpx/logging instrumentors, then a `TestClient` request | ✅ all instrument; instrumented app serves `200` through the OTel ASGI middleware |
| `app.core.otel` imports under new versions | `import app.core.otel` | ✅ imports; `instrument_app` callable |
| Route-level unit tests under new fastapi | `pytest tests/unit/test_health.py tests/unit/test_security_headers.py` | ✅ **71 passed** in 0.34s |
| Changed-dep versions | `importlib.metadata` | ✅ fastapi `0.163.2`; otel core `1.46.1`; instrumentation `0.67b1`; starlette `1.3.1` / pydantic `2.13.4` unchanged |

Observation (non-blocking, flagged for a future change): the boot surfaces
pre-existing `DeprecationWarning`s for `@app.on_event("startup"/"shutdown")` in
`main.py` — fastapi 0.163 still supports `on_event` but recommends lifespan
handlers. Not introduced by this sweep; worth a dedicated lifespan migration.

## Re-scan after the fixes (reproduce → verify)

```bash
export SNYK_TOKEN="$SNYK_PAT"

# Frontend — 0 Open High/Critical (11 ignored by policy)
( cd frontend && snyk test --severity-threshold=high )

# Backend — 0 Open High/Critical (2 ignored by backend/.snyk). Installed venv.
cd backend
uv sync --frozen --extra dev && uv pip install --python .venv/bin/python pip
uv pip freeze --python .venv/bin/python | grep -E '^[A-Za-z0-9_.-]+==' \
  | grep -ivE '^(pip|setuptools|wheel)==' > /tmp/req.txt
snyk test --file=/tmp/req.txt --package-manager=pip --command=.venv/bin/python \
  --skip-unresolved=true --severity-threshold=high --policy-path=.snyk
rm /tmp/req.txt   # do not commit
# NOTE: an out-of-tree --file needs --policy-path=.snyk so backend/.snyk is read.

# Container base image — 0 High/Critical
snyk container test ubuntu:24.04 --file=Dockerfile --severity-threshold=high

# Snyk Code (SAST) — 5 Highs, all by-design false positives (see above)
snyk code test --severity-threshold=high
```

Observed after the fix: backend `Open: 0 [ 0 CRITICAL  0 HIGH ]`,
`Ignored: 2 [ 1 CRITICAL  1 HIGH ]`.

## Action required (outside this repo — Snyk web UI)

The five Snyk **Code** Highs cannot be ignored via `.snyk` (Snyk limitation).
To stop them re-firing each sweep, add an **Ignore** for each in the Snyk web UI
(app.snyk.io → `bagofwords` project → Code issues) with the rationale above — the
SSL/XSS FPs plus the `broadcast.py:470` path-traversal FP. The
entitlement-limited `SNYK_PAT` 403s on the web-UI ignore API, so this must be
done interactively.
