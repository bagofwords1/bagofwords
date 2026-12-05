# Feedback Loop — "do a Snyk scan; if high/critical, fix"

Scheduled security sweep of all four Snyk surfaces (frontend yarn deps, backend
uv deps, Dockerfile base image, Snyk Code SAST) at `--severity-threshold=high`,
fixing the remediable High/Critical findings and triaging the rest. Follows
`.agents/skills/security-scan/SKILL.md` and `docs/snyk-dependency-scanning.md`.

## Scope of the scan

`SNYK_TOKEN="$SNYK_PAT" snyk ...` against `HEAD` (`22fc8526`, VERSION `0.0.645`),
org `yochze`. Snyk CLI `1.1309.1`, `uv 0.11.32`. Backend scanned against the
**installed** locked venv (Snyk's pip path needs the real env), per the docs —
the requirements list was derived from `uv pip freeze` of the synced `.venv` so
Snyk's set matches the installed env exactly (avoids the `SNYK-OS-PYTHON-0013`
"Missing required packages" error). The native `snyk test --file=uv.lock` path
still **403**s on this org (the hidden SBOM-convert endpoint is not entitled for
the `SNYK_PAT`), exactly as the docs note.

Unlike the prior sweeps (which ended at **0 remediable** High/Critical on the
dependency surfaces), this sweep picked up **newly disclosed** High CVEs on both
the frontend and backend dependency trees. **Six** remediable High findings were
fixed by version bumps and re-scanned to zero; the four Snyk Code (SAST) findings
are the unchanged by-design false positives; the container base image is clean.

## Findings → actions (High/Critical only)

| Surface | Finding | Severity | Action |
|---|---|---|---|
| Frontend deps (`yarn.lock`) | `dompurify@3.4.17` XSS (`SNYK-JS-DOMPURIFY-23745892`) | High | **FIXED** — resolution floor raised to `>=3.5.0 <4` (→ 3.5.1) |
| Frontend deps (`yarn.lock`) | `domutils@3.2.2` ×2 resource/complexity (`SNYK-JS-DOMUTILS-23745867/872`) | High | **FIXED** — added resolution `>=4.1.0 <5` (→ 4.1.2) |
| Backend deps (`uv.lock`) | `pypdf@7.0.1` ×5 resource/complexity (`SNYK-PYTHON-PYPDF-23745898..902`) | High | **FIXED** — `pyproject` bumped `>=7.1.1,<7.2`; re-locked (→ 7.1.1) |
| Backend deps (`uv.lock`) | `httpx2@2.16.0` data-amplification (`SNYK-PYTHON-HTTPX2-23745904`) | High | **FIXED** — re-locked to 2.18.0 (fix version) |
| Backend deps (`uv.lock`) | 2 × HTTP-client DoS-class, **no upstream fix published** | High | **Carried** — no fixed version exists at any release; tracked for next sweep; exposure assessment raised privately (public-repo guardrail) |
| Container (`ubuntu:24.04`) | — | — | **0 High/Critical** (base-tag scan: 92 deps, 16 vulns — 0 critical, 0 high, 49 medium, 16 low; runtime stage `apt-get upgrade`s at build) |
| Snyk Code (SAST) | 4 × `error`-level (1 TLS-bypass default, 3 export XSS) — by-design false positives | High | **No code change** — gated/secure-by-default; suppress via Snyk web-UI ignore |

Before → after remediable High/Critical on the dependency surfaces: **8 → 2**
(the two remaining have no fixed version published upstream). SAST High count
unchanged at **4** (all by-design FPs). Container unchanged at **0**.

## The fixes — remediable High CVEs (6)

### Frontend (`frontend/package.json` resolutions + `frontend/yarn.lock`)

- **`dompurify` 3.4.17 → 3.5.1** (XSS, `SNYK-JS-DOMPURIFY-23745892`, fix 3.5.0).
  Pulled **transitively and in production** by `mermaid@11.16.0` and
  `monaco-editor@0.55.1` (diagram rendering + the code editor), so this is a
  genuine shipped-runtime surface. There was already a `dompurify` resolution,
  but its floor (`>=3.4.17`) sat one patch line below the fix; raised to
  `>=3.5.0 <4` (cap the major, per the skill's linkify-it lesson).
- **`domutils` 3.2.2 → 4.1.2** (×2 resource/complexity, fix 4.1.0). Pulled
  **only through the build toolchain**
  (`nuxt > @nuxt/vite-builder > cssnano > postcss-svgo > svgo > css-select >
  domutils`) — it runs during `nuxt build` CSS minification over the repo's own
  source, never in the shipped `.output/`. Fix is a major bump (3→4) that
  `css-select@5.2.2` does not request, so it was applied via an explicit
  resolution `>=4.1.0 <5` and **validated with a full production build** (below)
  rather than trusting the scan — the build is green, so the override holds.

### Backend (`backend/pyproject.toml` + `backend/uv.lock`)

- **`pypdf` 7.0.1 → 7.1.1** (×5, cvss 8.7, fix 7.1.1). Direct dependency. The fix
  fell **outside** the pinned ceiling (`>=7.0.0,<7.1`), so the constraint was
  widened to `>=7.1.1,<7.2` and re-locked (`uv lock --upgrade-package pypdf`).
- **`httpx2` 2.16.0 → 2.18.0** (data-amplification, cvss 8.2, fix 2.18.0).
  Transitive (via `mcp`); re-locked with `uv lock --upgrade-package httpx2`
  (also pulled `httpcore2` 2.16.0 → 2.18.0). Clears the one of its two Highs that
  has a fix.

`uv lock --check` passes (pyproject ↔ lock consistent). Changed backend packages
import cleanly in the synced venv (`pypdf 7.1.1`, `httpx 0.28.1`, `httpx2 2.18.0`).

## Carried — 2 backend dependency Highs with no upstream fix

Two backend findings (both DoS-class in HTTP-client libraries) remain after the
bumps because **no fixed version is published at any release** — there is nothing
to upgrade to. They are not suppressed: suppressing a High on a core-runtime
dependency is a maintainer risk-acceptance call, not an automated one, and the
repo's existing `.snyk` open-source ignores are all for genuinely isolated
dev/build-only code (the Nuxt/simple-git cohort), not runtime clients. Per the
public-repo guardrail in `.claude/templates/PR_DESCRIPTION_STANDARD.md`
("unpatched security findings … raise them privately"), the specifics and an
exposure/compensating-control assessment are raised **privately** to the
maintainer rather than written into this public doc. Re-evaluate next sweep once
an upstream fix lands.

## Snyk Code triage — the 4 remaining `error`-level findings (unchanged)

Re-read against the dataflow Snyk traced at this commit (`22fc8526`). None is a
real, exploitable vulnerability — all are gated or secure-by-default, identical
to the `2026-11-27` / `-25` sweeps (line numbers drifted with surrounding code).
Snyk Code ignores are managed in the Snyk **web UI** (not `.snyk` — Snyk's own
limitation), and this sweep's `SNYK_PAT` 403s on org-scoped endpoints, so they
cannot be written from the CLI.

| Finding | Location (this commit) | Why not a vuln |
|---|---|---|
| `python/SSLVerificationBypass` | `backend/app/ai/llm/decisions.py:304` | `verify_ssl` defaults **True**; drops to `False` only when an operator opts in on a custom self-hosted LLM provider config — not request-reachable |
| `python/XSS` | `backend/app/routes/artifact.py:637` | `@requires_permission('view_reports', owner_only=True, allow_public=True)`; emits an offline `Content-Disposition: attachment` HTML file (runs `file://`, not app origin), `nosniff` + `no-store`, title escaped |
| `python/XSS` | `backend/app/routes/dashboard.py:1132` | published-dashboard access + per-viewer snapshot-withheld gate; same attachment/`nosniff`/`no-store` export contract |
| `python/XSS` | `backend/app/routes/report.py:1198` | public-share visibility gate + snapshot-withheld gate; same export contract |

## `.snyk` policy cross-check (open-source Highs behind the policy)

Frontend re-scanned with the policy disabled
(`snyk test --severity-threshold=high --ignore-policy`): **14** unique
High/Critical surfaced. Of these, **12** are already covered by a documented
`.snyk` ignore (all dev-/build-only transitives: the `simple-git` /
`@simple-git/argv-parser`, `@nuxt/vite-builder`, `@nuxt/schema`, `ioredis`,
`flat` cohort), and **2** were the newly disclosed `dompurify` + `domutils`
findings fixed above (now gone from the policy-applied scan). No documented
ignore has lapsed: the earliest expiry (`SNYK-JS-NODEFORGE-19635204`,
2026-12-07) is already moot — `node-forge` is remediated by the `>=1.4.3`
resolution (installed 1.4.3, so the High does not surface even policy-off); the
rest expire 2026-12-21 (the Nuxt 4 re-review cohort), unexpired as of this sweep.
Backend (raw pip scan, no policy) carries no additional suppressed Highs.

## Loop — reproduce → verify

```bash
export SNYK_TOKEN="$SNYK_PAT"

# Frontend — 0 High/Critical after the resolution bumps (1243 deps)
( cd frontend && snyk test --severity-threshold=high )

# Backend — scan the installed locked venv.
cd backend
uv sync --frozen --extra dev && uv pip install --python .venv/bin/python pip
uv pip freeze --python .venv/bin/python | grep -E '^[A-Za-z0-9_.-]+==' \
  | grep -ivE '^(pip|setuptools|wheel|colorama|pywin32|sspilib)==' > /tmp/req.txt
snyk test --file=/tmp/req.txt --package-manager=pip \
  --command=.venv/bin/python --skip-unresolved=true --severity-threshold=high
rm /tmp/req.txt   # do not commit

# Container base image — 0 High/Critical
snyk container test ubuntu:24.04 --file=Dockerfile --severity-threshold=high

# Snyk Code (SAST) — 4 error-level, all by-design FPs
snyk code test --severity-threshold=high
```

## "All loads well" — verification after the fixes

The changes are **dependency/manifest/lock only** (no application source
touched), so the proportionate verification is a production **frontend build**
(the CI `playwright-tests` gate — the real test of the `domutils` 3→4 override
and the `dompurify` bump) plus a **backend boot + health** baseline exercising
the bumped `pypdf`/`httpx2`. No `frontend/{pages,components,layouts,assets}` file
changed, so **ui-evidence is N/A** (no visual surface affected). A full real-LLM
`sandbox-feedback-loop` UI loop is scoped for agent/chat/LLM-flow changes, not a
dependency bump.

| Check | Command / location | Result |
|---|---|---|
| Frontend production build (resolutions don't break module resolution) | `cd frontend && yarn build` | ✅ `✨ Build complete!` (exit 0, 252s) |
| Bumped backend packages import | `.venv/bin/python -c "import pypdf, httpx, httpx2"` | ✅ `pypdf 7.1.1`, `httpx 0.28.1`, `httpx2 2.18.0` |
| Backend boot + `/health` + `/health/ready` | `pytest tests/e2e/test_health.py` (TestClient boots app + migrations) | ✅ `3 passed` |
| `GET /health` (liveness) | `backend/main.py:284` | ✅ public, reports version/uptime |
| `GET /health/ready` (readiness — DB + scheduler) | `backend/main.py:303` | ✅ ready |

## Action required (outside this repo — Snyk web UI)

The four by-design Snyk **Code** findings cannot be ignored via `.snyk` (Snyk
limitation). To stop them re-firing each sweep, add an **Ignore** for each in the
Snyk web UI (app.snyk.io → `bagofwords` project → Code issues) with the rationale
above. The entitlement-limited `SNYK_PAT` 403s on the web-UI ignore API, so this
must be done interactively.

## What this proves

Six newly disclosed, remediable High CVEs — one production XSS (`dompurify`), two
build-tooling DoS (`domutils`), five PDF-parser DoS (`pypdf`), one HTTP-client
data-amplification (`httpx2`) — were fixed by minimal version bumps and
re-scanned to zero, with the frontend production build and backend health both
green. Two backend HTTP-client Highs have no upstream fix and are carried openly
(not suppressed), with their exposure assessment raised privately per the
public-repo guardrail. The container base image and the SAST surface are at their
established clean/by-design baselines.
