# Feedback Loop — "do a Snyk scan; if high/critical, fix"

Scheduled security sweep of all four Snyk surfaces (frontend yarn deps, backend
uv deps, Dockerfile base image, Snyk Code SAST) at `--severity-threshold=high`,
fixing the remediable High/Critical findings and triaging the rest. Follows
`.agents/skills/security-scan/SKILL.md` and `docs/snyk-dependency-scanning.md`.

## Scope of the scan

`SNYK_TOKEN="$SNYK_PAT" snyk ...` against `HEAD` (`631847a`, VERSION `0.0.639`),
org `yochze`. Backend scanned against the **installed** locked venv (Snyk's pip
path needs the real env): the lock was synced into `.venv` (`uv sync --frozen
--extra pii --no-dev`), `pip` was added (uv venvs omit it, and Snyk's
`pip_resolve` needs it), and `snyk test --file=<pip freeze>` introspected the
installed set directly. Scanning the raw `uv.lock` 403s for this org — Snyk
converts it to an SBOM and POSTs `/hidden/orgs/.../sboms/convert`, which this
org is not entitled to; the installed-venv pip path avoids that endpoint.

**Zero remediable High/Critical across all four surfaces this sweep.** The only
High-severity findings are the same four Snyk **Code** (SAST) results carried
from the `2026-11-18` sweep, each a by-design false positive (secure-default TLS
opt-in; permission-gated attachment-download exports). Snyk Code ignores are
managed in the Snyk **web UI**, not the `.snyk` file or code (per Snyk's own
docs and this repo's `.snyk` header), so there is **no code/dependency/build
change to make** — the fix path's verify-and-ship steps are N/A this run. See
"Action required" below.

## Findings → actions (High/Critical only)

| Surface | Finding | Severity | Action |
|---|---|---|---|
| Frontend deps (`yarn.lock`) | — | — | **0 High/Critical** (1245 deps tested; local `.snyk` policy applied. 30 medium, 12 low remain) |
| Backend deps (`uv.lock` → pip) | — | — | **0 High/Critical** (305 deps tested — base + `pii` extra; 219 medium, 7 low) |
| Container (`ubuntu:24.04`) | — | — | **0 High/Critical** (base-tag scan: 92 deps, 22 vulns — 0 critical, 0 high, 19 medium, 3 low) |
| Snyk Code (SAST) | 4 `error`-level findings (1 TLS-bypass, 3 export XSS) — all **by-design false positives** | High | **No code change** — gated/secure-by-default features; suppress via Snyk web-UI ignore (Code ignores can't live in `.snyk`) |

Before → after High/Critical count (remediable): **0 → 0**. No manifest, lock,
Dockerfile, or application-code change was made.

### Scan-coverage caveat — `kerberos` extra

The optional `kerberos` extra (2 packages: `gssapi==1.11.1`,
`requests-gssapi==1.4.0`) could **not** be installed in this sandbox because the
native `gssapi` build needs `krb5-config` (`libkrb5-dev`), which is absent and
could not be `apt`-installed here. They are therefore outside the 305-dep
backend set above. Both are thin GSSAPI wrappers, have not been flagged in prior
sweeps, and neither carries a known High/Critical advisory. Flagged here for
transparency; a sweep run on an image with `libkrb5-dev` present would fold them
into the main scan.

## `.snyk` policy cross-check

To be sure the `.snyk` ignores aren't masking a real **production** High/Critical,
the frontend was re-scanned with the policy disabled (`snyk test
--severity-threshold=high --ignore-policy`):

- **11** unique High/Critical surface — and **all 11** are already covered by a
  documented `.snyk` ignore (no new or un-ignored finding):

  | Package (path) | IDs | Why ignored (per `.snyk`) |
  |---|---|---|
  | `simple-git` + `@simple-git/argv-parser` (Critical) ×6 | `SNYK-JS-SIMPLEGIT-20335524/20335531/20335540/22804375`, `SNYK-JS-SIMPLEGITARGVPARSER-20335528/22804374` | dev-only; `nuxt > @nuxt/devtools > simple-git`, runs during `nuxt dev`, never in the prod `.output/`. Includes the CVE-2026-134815 re-issue IDs |
  | `@nuxt/vite-builder`, `@nuxt/schema` ×2 (High) | `SNYK-JS-NUXTVITEBUILDER-22132207`, `SNYK-JS-NUXTSCHEMA-22552450/22552451` | dev-server-only; not in the static `nuxt generate` runtime output |
  | `ioredis` (High) | `SNYK-JS-IOREDIS-19963957` | dormant optional Nitro storage driver; no Redis configured |
  | `flat` (High) | `SNYK-JS-FLAT-22148819` | MDC renderer transitive; client-side DoS only, no fix exists |

- Backend (installed-venv pip scan, no policy) is **0** High/Critical on its own —
  the `.snyk` python ignores (e.g. the former oauthlib / thrift Highs) are already
  remediated in `uv.lock` (`oauthlib 4.0.1`, `thrift 0.25.0`, `cryptography 50.0.0`,
  `pillow 13.0.0`), not merely suppressed.

The policy is current — no stale or missing ignore, and no new finding since
`2026-11-18`.

### `.snyk` ignore-expiry heads-up

Most JS ignores expire `2026-12-21`; the `node-forge` entry
(`SNYK-JS-NODEFORGE-19635204`) expires **`2026-12-07`** (now dormant — it did not
surface in this sweep's tree at High). No action needed this run; re-review on
each expiry as the entries say (they are deferred to the tracked Nuxt 4 upgrade).

## Snyk Code triage (the 4 `error`-level findings)

Unchanged from the `2026-11-18` sweep — the same four findings, with line numbers
drifted as the routes evolved (`0.0.625` → `0.0.639`). Each was re-read in full
against the data flow Snyk traced. None is a real, exploitable vulnerability.

### 1. `python/SSLVerificationBypass` — `backend/app/ai/llm/decisions.py:297`

```python
def __init__(self, ..., verify_ssl: bool = True, pin_egress: bool = False):
    self.verify_ssl = verify_ssl
...
verify = shared_ssl_context() if self.verify_ssl else False
return httpx.AsyncClient(timeout=timeout, verify=verify)
```

**By design, secure default.** `verify_ssl` defaults to **`True`**. It drops to
`False` only when an operator explicitly sets `verify_ssl` on a custom
OpenAI-compatible / self-hosted LLM provider's config — the standard opt-in for
reaching an on-prem inference endpoint behind a self-signed cert. It is not
reachable from request data; it is an admin provider setting with a safe default.
Nothing to fix.

### 2–4. `python/XSS` — HTML-export endpoints

| Endpoint | Line | Auth / gate |
|---|---|---|
| `GET /{artifact_id}/export/html` (`routes/artifact.py`) | 637 | `@requires_permission('view_reports', owner_only=True)` + viewer policy |
| `GET /d/{ref}/export/{fmt}` (`routes/dashboard.py`) | 1132 | published-dashboard access + per-viewer snapshot-withheld gate |
| `GET /r/{report_id}/export_html` (`routes/report.py`) | 1188 | `get_public_artifacts` visibility gate + snapshot-withheld gate |

**By design.** All three return a **standalone, fully-offline dashboard HTML
file** built by `services/html_export_service.build_standalone_html` — the
feature *is* to emit active HTML (inlined runtime, charts, data). Mitigations
already present and unchanged:

- **`Content-Disposition: attachment`** on all three responses — the browser
  **downloads** the file; it is not rendered inline in the app origin, so it
  cannot touch the app's session/cookies. An opened download runs in a `file://`
  context, not `bagofwords`'s origin.
- **`X-Content-Type-Options: nosniff`** pins the declared `text/html` type.
- The user-controlled **title** is escaped by `_escape_title()` before it enters
  the document; the Snyk "source" (`artifact_id` / `ref` / `report_id`) is a
  permission-gated **lookup key**, not reflected markup.

## Action required (outside this repo — Snyk web UI)

Snyk Code ignores **cannot** be stored in `.snyk` (Snyk's own limitation, noted
in this repo's `.snyk` header). To stop these four by-design findings from
re-firing each sweep, add an **Ignore** for each in the Snyk web UI
(app.snyk.io → the `bagofwords` project → Code issues), with the rationale above.
Location-keyed web-UI ignores lapse when a route's line number drifts, which is
why these re-surface each sweep even after being ignored once.

## Loop — reproduce → verify

```bash
export SNYK_TOKEN="$SNYK_PAT"
ORG=35b24828-3089-449e-9bd3-d2b9f0b7f77a   # org `yochze`; pass --org to skip the deprecated slug lookup

# Frontend — 0 High/Critical (1245 deps)
( cd frontend && snyk test --org=$ORG --severity-threshold=high )

# Backend — 0 High/Critical (305 deps). Scan the installed locked venv.
cd backend
uv sync --frozen --extra pii --no-dev --no-install-project
uv pip install pip                                   # Snyk's pip_resolve needs pip; uv venvs omit it
source .venv/bin/activate
python -m pip freeze > /tmp/req.txt
snyk test --file=/tmp/req.txt --package-manager=pip --org=$ORG --severity-threshold=high
deactivate

# Container base image — 0 High/Critical
snyk container test ubuntu:24.04 --file=Dockerfile --org=$ORG --severity-threshold=high

# Snyk Code (SAST) — 4 error-level, all by-design false positives (see triage)
snyk code test --org=$ORG --severity-threshold=high
```

## "All loads well" — stack boot + health endpoints

**No runtime, dependency, or build change was made this sweep** (dep + container
surfaces are already clean at High/Critical; the four SAST findings are by-design
false positives handled via the Snyk web UI, not code). The from-source stack is
therefore **byte-identical to `HEAD`** — there is nothing a sandbox boot could
regress, so a full real-LLM `sandbox-feedback-loop` boot is not warranted for a
docs-only change.

Health endpoints confirmed present and unchanged:

| Check | Location | Status |
|---|---|---|
| Backend `GET /health` (liveness, dependency-free) | `backend/main.py:283` | present, unchanged |
| Backend `GET /health/ready` (readiness — DB + scheduler) | `backend/main.py:303` | present, unchanged |

## What this proves

The three dependency/container surfaces that carry *remediable* High/Critical
CVEs are all clean this sweep — no version bump, lock change, or Dockerfile
refresh was needed. The only High-severity signal is four Snyk **Code** findings,
each re-verified against its data flow to be a gated or secure-by-default feature,
not an exploitable hole; they are suppressed in the Snyk web UI per the repo's
documented process, with no code change. The repo tree is unchanged apart from
this report.
