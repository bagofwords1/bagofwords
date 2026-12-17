# Feedback Loop — "do a Snyk scan; if high/critical, fix"

Scheduled security sweep of all four Snyk surfaces (frontend yarn deps, backend
uv deps, Dockerfile base image, Snyk Code SAST) at `--severity-threshold=high`,
fixing the remediable High/Critical findings and triaging the rest. Follows
`.agents/skills/security-scan/SKILL.md` and `docs/snyk-dependency-scanning.md`.

## Scope of the scan

`SNYK_TOKEN="$SNYK_PAT" snyk ...` against `HEAD` (`c8a94f65`, VERSION `0.0.646`),
org `yochze`. Snyk CLI `1.1309.1`, `uv 0.11.32`. Backend scanned against the
**installed** locked venv (Snyk's pip path needs the real env), per the docs —
the requirements list was derived from `uv pip freeze` of the synced `.venv` so
Snyk's set matches the installed env exactly. The native `snyk test --file=uv.lock`
path still **403**s on this org (the hidden SBOM-convert endpoint is not entitled
for the `SNYK_PAT`), exactly as the docs note.

**Seven remediable High fixed this sweep** (4 frontend, 3 — of 5 — backend), plus
three backend no-fix High/Critical accepted with documented, time-boxed `.snyk`
ignores (one of them the CVSS-9.2 curl-cffi SSRF, which is **not reachable** in
this codebase — analysis below). Container and Snyk Code carry **0 remediable**
High/Critical: the 5 Snyk Code Highs are all by-design false positives (one new
this sweep, analysed below).

## Findings → actions (High/Critical only)

| Surface | Finding (Snyk ID) | Severity | Action |
|---|---|---|---|
| Frontend deps | XSS in `dompurify` (`SNYK-JS-DOMPURIFY-23745892`) — runtime, via `mermaid` + `monaco-editor` | High | **FIXED** — resolution `dompurify >=3.5.0 <4` (→ 3.5.1) |
| Frontend deps | ReDoS in `postcss-selector-parser` (`SNYK-JS-POSTCSSSELECTORPARSER-23775765`) — build-time (tailwind/cssnano) | High | **FIXED** — resolution `postcss-selector-parser >=7.1.8 <8` (→ 7.2.1) |
| Frontend deps | Inefficient Algorithmic Complexity in `domutils` (`SNYK-JS-DOMUTILS-23745867`) — build-time (svgo→css-select) | High | **FIXED** — resolution `domutils >=4.1.0` (→ 4.1.2) |
| Frontend deps | Resource Allocation in `domutils` (`SNYK-JS-DOMUTILS-23745872`) — build-time | High | **FIXED** — same resolution |
| Backend deps | 4× Resource Allocation + 1× Inefficient Complexity in `pypdf` (`SNYK-PYTHON-PYPDF-23745898/899/900/901/902`) | High | **FIXED** — `pypdf>=7.1.1,<7.2` in `pyproject.toml` + `uv.lock` (7.0.1 → 7.1.1) |
| Backend deps | Data Amplification in `httpx2` (`SNYK-PYTHON-HTTPX2-23745904`) | High | **FIXED** — `uv lock --upgrade-package httpx2` (2.16.0 → 2.18.0, pulls httpcore2 2.18.0) |
| Backend deps | SSRF in `curl-cffi` (`SNYK-PYTHON-CURLCFFI-23775794`, CVE-2026-144579) | **Critical** | **ACCEPTED — not reachable**; time-boxed `.snyk` ignore (no fixed version exists) |
| Backend deps | Resource Allocation in `httpx2` (`SNYK-PYTHON-HTTPX2-23745956`, CVE-2026-142230) | High | **ACCEPTED** — availability-only, trusted-upstream; time-boxed `.snyk` ignore (no fix) |
| Backend deps | Data Amplification in `httpx` (`SNYK-PYTHON-HTTPX-23352778`) | High | Already accepted in repo-root `.snyk`; **mirrored into `backend/.snyk`** so the backend pip scan honors it |
| Container (`ubuntu:24.04`) | — | — | **0 High/Critical** (92 deps, 16 vulns: 0 critical, 0 high, 13 medium, 3 low) |
| Snyk Code (SAST) | 5 × High (1 new path-traversal + 4 long-standing SSL/XSS) | High | **No code change** — all by-design false positives; suppress via Snyk web UI |

Remediable High/Critical across the dependency + container surfaces: **11 → 0**
(4 frontend + 5 pypdf + 1 httpx2 + the accepted-no-fix set).

## The frontend fixes (`frontend/package.json` resolutions)

All four were new Open Highs behind the existing `.snyk` policy (11 pre-existing
ignores still apply). Each remediated with the smallest version bump:

- **`dompurify`** (`>=3.4.17` → `>=3.5.0 <4`, resolves to **3.5.1**). The only
  **runtime** finding — dompurify sanitizes markup in `mermaid` (diagram render)
  and `monaco-editor`, both shipped in the browser bundle. XSS fixed in 3.5.0; a
  within-major bump, API-compatible.
- **`postcss-selector-parser`** (`>=7.1.6` → `>=7.1.8 <8`, → **7.2.1**).
  Build-time only (tailwind / cssnano / postcss-nesting, 10 paths). ReDoS fixed
  in 7.1.8; capped `<8` per the skill's "cap the major" rule.
- **`domutils`** (added `>=4.1.0`, → **4.1.2**). Build-time only
  (`svgo → css-select → domutils`, SVG/CSS optimisation during `nuxt generate`).
  The two Highs (algorithmic complexity + resource allocation) fix only in
  domutils 4.1.0, a major; `css-select@5.2.2` still builds against it — **verified
  by a full `yarn build`** (`✨ Build complete!`, exit 0), which is why the major
  resolution was taken rather than deferred/ignored.

## The backend fixes (`backend/pyproject.toml` + `backend/uv.lock`)

- **`pypdf`** `>=7.0.0,<7.1` → **`>=7.1.1,<7.2`** (the fix 7.1.1 is outside the
  old `<7.1` ceiling, so the cap was widened, not just the floor). Clears all 5
  pypdf Highs. Within-major; `PdfReader`/`PdfWriter` round-trip verified.
- **`httpx2`** (transitive via `mcp>=2.3.0`, which requires `httpx2>=2.10.0`)
  bumped **2.16.0 → 2.18.0** via `uv lock --upgrade-package httpx2` (pulls
  `httpcore2` 2.18.0 too). Clears the httpx2 data-amplification High
  (`-23745904`). `httpx2` is pydantic's next-generation HTTP client, which the
  MCP 2.x SDK adopted in place of `httpx`; the pinned egress transport for it
  (`app/core/egress.py:pinned_async_client_httpx2` / `mcp_http_client`) still
  builds correctly on 2.18.0 (verified).

`uv lock --check` is consistent; only `pypdf`, `httpx2`, `httpcore2` move in the lock.

## The accepted no-fix backend findings (`.snyk` + `backend/.snyk`)

Snyk resolves the OSS policy relative to the directory of the manifest being
tested, so the backend pip scan reads **`backend/.snyk`**, not the repo-root
`.snyk`. All three backend-relevant accepted ignores are written to
`backend/.snyk`, and the two new ones are mirrored into the repo-root `.snyk`
for root-context runs (the existing `httpx` entry lived only at the root — that
gap is why it read "Open" in the backend scan; it is now in both).

### curl-cffi SSRF — `SNYK-PYTHON-CURLCFFI-23775794` (CVE-2026-144579, Critical, CVSS 9.2) — NOT REACHABLE

The CVE is in **curl-cffi's own `allow_redirects='safe'` redirect-following**:
its internal `is_internal_ip()` omits `0.0.0.0` and IPv4-mapped IPv6 (`::ffff:`
prefix), so a malicious server can redirect a `'safe'`-mode request to loopback
or cloud metadata (`169.254.169.254`) and read the response. Affected `[0.15.0,)`
with **no fixed version** — the latest 0.17.0 is still vulnerable, so no upgrade
remediates it.

This backend never uses that path. curl-cffi is used in exactly two shipped
sites — `app/ai/http/safe_client.py` (`pinned_curl_get`) and
`app/ai/tools/implementations/web_fetch.py` (the `web_fetch` agent tool) — and
**both call curl with `allow_redirects=False`**. Redirects are followed
*manually*, hop by hop, with the repo's own egress guard
(`app/core/egress.py`):

1. Each request is pinned to a **pre-validated** address via `CURLOPT_RESOLVE`
   (`curl_pinned_request`), closing DNS-rebinding.
2. The address curl **actually** connected to is re-validated afterwards
   (`check_connected_ip`).
3. Every redirect `Location` host is re-checked under `Policy.PUBLIC` via
   `check_host` before the next hop (`MAX_REDIRECTS = 5`).

The repo's own `ip_violation` / `_embedded_v4` already blocks the exact
addresses the CVE bypasses. Verified empirically against the live module:

```
0.0.0.0                 -> BLOCKED (link-local or cloud metadata address)
::ffff:169.254.169.254  -> BLOCKED (link-local or cloud metadata address)
::ffff:127.0.0.1        -> BLOCKED (non-public address)
::ffff:10.0.0.1         -> BLOCKED (non-public address)
169.254.169.254         -> BLOCKED ; 127.0.0.1 -> BLOCKED
8.8.8.8 -> ALLOWED ; 93.184.216.34 -> ALLOWED
```

So the vulnerable `'safe'`-mode code path is never invoked, and the gap it
relies on is independently closed on every hop. Accepted as not-reachable,
time-boxed (expires 2026-12-21); drop and bump the moment a fixed curl-cffi ships.

### httpx2 Resource Allocation — `SNYK-PYTHON-HTTPX2-23745956` (CVE-2026-142230, High, CVSS 8.2)

`httpx2`'s `LineDecoder` buffers a `(a)iter_lines()` body unbounded, so a
~1000:1 compressed, newline-free response exhausts memory. **Availability-only**
(VC:N/VI:N/VA:H), AC:H/AT:P, **no fixed version** (all versions affected). In
this backend httpx2 is reached only by the MCP SDK's HTTP client talking to an
**admin-configured** MCP server (`app/data_sources/clients/mcp_client.py` via the
pinned httpx2 client/factory in `egress.py`, `Policy.ADMIN`), so the crafted
response would come from a trusted admin-configured upstream, never attacker-
controlled inbound request data — directly analogous to the accepted `httpx`
data-amplification entry. Time-boxed (2026-12-21).

## Snyk Code (SAST) — 5 Highs, all by-design false positives

`snyk code test --severity-threshold=high` → **5** Highs. Four are the
long-standing FPs re-confirmed across prior sweeps (line numbers drifted with
code):

| Finding | Location | Why it is a false positive |
|---|---|---|
| SSL Verification Bypass | `backend/app/ai/llm/decisions.py:304` | `verify = ... if self.verify_ssl else False`, and `verify_ssl` **defaults to `True`**; drops to `False` only on an admin's explicit opt-in for a self-hosted LLM endpoint. |
| XSS | `backend/app/routes/artifact.py:637` | HTML-export endpoint; response carries `Content-Disposition: attachment` + `nosniff` + `no-store`, permission-gated; emitting HTML *is* the feature. |
| XSS | `backend/app/routes/dashboard.py:1183` | published-dashboard HTML export; same attachment/nosniff gating. |
| XSS | `backend/app/routes/report.py:1211` | public-share HTML export; same gating. |

**New this sweep — Path Traversal, `backend/app/routes/broadcast.py:470`** (rule
`python/PT`): "Unsanitized input from an HTTP parameter flows into `FileResponse`
used as a path." Traced in full and found to be a **false positive**:

- The endpoint is `GET /broadcasts/deliveries/{delivery_id}/attachments/{index}`.
  The only HTTP input reaching the path is **`index: int`** — a FastAPI-typed
  integer, so no traversal characters can flow through it — and it is
  bounds-checked (`index < 0 or index >= len(atts)`).
- The path served is `atts[index]["path"]`, read from the delivery's own
  server-stored `attachments` metadata behind `delivery_for_recipient`
  authorization (current user + org). It is not the HTTP input.
- That stored path is built server-side at write time
  (`broadcast_service.py:_write_xlsx`) as `FILES_DIR/<delivery-uuid>/<name>.xlsx`,
  where `<name>` is run through a strict allowlist sanitizer
  (`re.sub(r"[^A-Za-z0-9_\- ]+", "", raw)`, capped to 60 chars) that strips
  `/`, `.`, `\` — so no traversal sequence can be stored either.

Snyk's taint tracker fires because the int `index` influences the path argument,
but it cannot see that `index` is an integer selector into server-controlled
data. No code change (per the repo's "only change code for a real finding"
stance). Like the other four, a genuine Snyk Code ignore must be managed in the
Snyk **web UI** — the entitlement-limited `SNYK_PAT` 403s on that API, so it
cannot be written from the CLI or the `.snyk` file.

## "All loads well" — verification after the fixes

All changes are dependency version bumps + `.snyk` policy — **no application
code changed** — so the proportionate verification (per the established scoping:
a full real-LLM `sandbox-feedback-loop` UI loop is for agent/chat/LLM-flow
changes) is a production frontend build, a backend boot + health baseline, and
targeted exercise of the runtime-relevant changed deps.

| Check | Command / location | Result |
|---|---|---|
| Frontend production build (dompurify/postcss/domutils resolutions bundle; domutils 4.x major) | `cd frontend && yarn build` | ✅ `✨ Build complete!` / `Generated public .output/public` (exit 0) |
| Backend boot (migrations + app startup) with upgraded deps | `alembic upgrade head` + `python main.py` | ✅ `Application startup complete`, version `0.0.646` |
| `GET /health` (liveness) | `backend/main.py:291` | ✅ `200` `{"status":"ok","version":"0.0.646"}` |
| `GET /health/ready` (readiness — DB + scheduler) | `backend/main.py:310` | ✅ `200` `{"status":"ok","checks":{"database":"ok","scheduler":"ok, running"}}` |
| `pypdf` 7.1.1 round-trip | `PdfWriter`→`PdfReader` | ✅ 1 page read back |
| `httpx2` 2.18.0 egress path | `egress.mcp_http_client(Policy.ADMIN)` | ✅ builds an `httpx2.AsyncClient` on the pinned transport |
| Changed-dep imports | `import pypdf, httpx2, httpcore2, curl_cffi, mcp` | ✅ all import (7.1.1 / 2.18.0 / 2.18.0 / 0.15.0 / 2.3.0) |

## Re-scan after the fixes (reproduce → verify)

```bash
export SNYK_TOKEN="$SNYK_PAT"

# Frontend — 0 Open High/Critical (11 ignored by policy)
( cd frontend && snyk test --severity-threshold=high )

# Backend — 0 Open High/Critical (3 ignored by backend/.snyk). Installed venv.
cd backend
uv sync --frozen --extra dev && uv pip install --python .venv/bin/python pip
uv pip freeze --python .venv/bin/python | grep -E '^[A-Za-z0-9_.-]+==' \
  | grep -ivE '^(pip|setuptools|wheel)==' > /tmp/req.txt
snyk test --file=/tmp/req.txt --package-manager=pip --command=.venv/bin/python \
  --skip-unresolved=true --severity-threshold=high --policy-path=.snyk
rm /tmp/req.txt   # do not commit
# NOTE: an out-of-tree --file needs --policy-path=.snyk so backend/.snyk is read.
# A normal SCM/CI scan of the backend manifest reads backend/.snyk automatically.

# Container base image — 0 High/Critical
snyk container test ubuntu:24.04 --file=Dockerfile --severity-threshold=high

# Snyk Code (SAST) — 5 Highs, all by-design false positives (see above)
snyk code test --severity-threshold=high
```

## Action required (outside this repo — Snyk web UI)

The five Snyk **Code** Highs cannot be ignored via `.snyk` (Snyk limitation).
To stop them re-firing each sweep, add an **Ignore** for each in the Snyk web UI
(app.snyk.io → `bagofwords` project → Code issues) with the rationale above — the
four long-standing SSL/XSS FPs **plus the new `broadcast.py:470` path-traversal
FP**. The entitlement-limited `SNYK_PAT` 403s on the web-UI ignore API, so this
must be done interactively.
