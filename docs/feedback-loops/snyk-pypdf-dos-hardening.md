# Feedback Loop — Snyk scan: pypdf unbounded-allocation DoS (no upstream fix)

Scheduled Snyk security pass (routine "Snyk schedule"). Scanned all four
surfaces per `.agents/skills/security-scan/SKILL.md`, triaged the findings, and
remediated the one genuine, unignored High/Critical.

## Scan results (before)

| Surface | Scan | Unique High/Critical | Notes |
|---|---|---|---|
| Frontend npm (`frontend/yarn.lock`) | `snyk test` | **0** | 57 unique vulns, all medium/low |
| Backend pip (`backend/uv.lock`) | `snyk test --package-manager=pip` | **1 genuine** | see below |
| Container (`ubuntu:24.04` / Dockerfile) | `snyk container test` | **0** | "most secure version of the selected base image"; runtime stage already `apt-get upgrade -y` |
| Snyk Code (SAST) | `snyk code test` | 6, **all false-positive / by-design** | see triage |

Backend High/Critical breakdown (8 raw):
- **4 already ignored** in the curated `.snyk` with documented, non-expired,
  time-boxed justifications — curl-cffi SSRF, python3-saml signature, httpx data
  amplification, pdfminer.six infinite loop. All still correctly suppressed.
- **3 phantom** — `orjson` 3.13.0 (2 Critical, 1 High). `orjson` is **not** a
  project dependency (the repo replaced it with pydantic-core; it is absent from
  `uv.lock`). It only appeared because Snyk's pip resolver demands a
  marker-gated metadata dependency (`orjson`, declared by e.g. langsmith on
  non-PyPy) be installed; it was added to the scratch venv solely to let the
  resolver run, and is excluded from triage. Not shipped, not remediated.
- **1 genuine, unignored** — `pypdf` → see below.

## The genuine finding

`SNYK-PYTHON-PYPDF-24636147` — **Allocation of Resources Without Limits or
Throttling** (CWE-770), **High, CVSS 3.1 8.7** (AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H),
disclosed 2026-12-20. A crafted PDF forces `pypdf` to allocate memory/CPU
without bound the moment it parses the file → API-worker DoS.

**No upstream fix exists.** Snyk reports `semver.vulnerable: ['[0,]']`,
`fixedIn: []`, `isUpgradable: false`, `isPatchable: false`. PyPI confirms
**7.4.2 is the latest release** (pinned `pypdf>=7.4.1,<7.5`, lock 7.4.2), so no
version bump remediates it.

**Reachable** (unlike the pdfminer entry, which is dead code): `PdfReader` runs
on untrusted uploads via `generate_file_preview` and the artifact/data-source
paths.

## Fix — defence-in-depth input bounding + time-boxed ignore

No dependency bump is possible, so remediation bounds untrusted input at every
`pypdf` entry point, consistent with the repo's existing hardening:

- `backend/app/services/artifact_pdf.py` (full read/extract) **already** parses
  pypdf in a short-lived subprocess under `RLIMIT_AS` 512 MB / `RLIMIT_CPU` 8 s,
  a 10 MB stdin cap, an encrypted/>50-page reject, and a 12 s wall-clock kill.
- `backend/app/services/file_preview.py` `_preview_pdf` (the in-process preview
  path) **had no bound** — it called `PdfReader(path)` directly. Added
  `MAX_PDF_PREVIEW_BYTES = 10 * 1024 * 1024` and an `os.path.getsize` check that
  returns a graceful "PDF too large to preview" result before `PdfReader`
  touches an oversized file (mirrors the existing `MAX_JSON_STRUCTURE_BYTES`
  pattern and the artifact_pdf 10 MB cap). Large PDFs can still be read through
  the sandboxed `extract_pdf` path.
- Recorded `SNYK-PYTHON-PYPDF-24636147` as a **time-boxed ignore** (expires
  2027-03-21, the Dec disclosure cohort) in both `backend/.snyk` (read by the
  pip scan) and the repo-root `.snyk`, documenting that no fix exists and that
  the residual risk is bounded. Drop and bump the moment a fixed pypdf ships.

Snyk Code triage (all 6 confirmed false-positive / by-design, no code change;
genuine Code ignores are managed in the Snyk web UI per the repo's `.snyk` note):
- `branding.py:72` path traversal — `organization_logo_path` validates the id
  against a regex, enforces `key == os.path.basename(key)`, and realpath-confines
  to `uploads/branding`. The HTTP param never reaches the filesystem path.
- `broadcast.py:494` path traversal — guarded by `ensure_within(..., [FILES_DIR])`
  with `UnsafePathError` handling immediately above ("Defence in depth" comment).
- `decisions.py:361` SSL bypass — `verify=False` only on the admin-opt-in
  `verify_ssl=False` flag (defaults to True; for self-hosted LLM endpoints).
- `artifact.py:638`, `dashboard.py:1154`, `report.py:1219` XSS — HTML **export**
  endpoints returning a download (`Content-Disposition: attachment`, `nosniff`,
  `no-store`). Emitting an HTML artifact of user-authored content is the
  feature; it is not injected into a trusted app-origin page.

## Verification

```bash
# ruff gate (CI `lint` workflow)
cd backend && uvx ruff check --config ruff-gate.toml app/services/file_preview.py
#   -> All checks passed!

# re-scan backend with repo policy applied
snyk test --file=requirements.txt --package-manager=pip --policy-path=.snyk
#   -> 0 unignored High/Critical (pypdf now suppressed; 11 ignores applied)

# functional test of the new guard (import main loads full app graph)
#   oversized file  -> {"error": "PDF too large to preview", ...}   PASS
#   small valid PDF -> {"type": "pdf", "pages": 1, "preview_pages": 1}  PASS

# stack loads well + health endpoint
BOW_DATABASE_URL='sqlite:///db/app.db' uv run alembic upgrade head
BOW_DATABASE_URL=... BOW_ENCRYPTION_KEY=... BOW_CHROMIUM_EXECUTABLE=... uv run python main.py
curl http://localhost:8000/health
#   -> 200 {"status":"ok","version":"0.0.661",...}   "Application startup complete"
```

## Files changed

- `backend/app/services/file_preview.py` — `MAX_PDF_PREVIEW_BYTES` + size guard
  in `_preview_pdf`.
- `backend/.snyk`, `.snyk` — time-boxed `SNYK-PYTHON-PYPDF-24636147` ignore.
- `docs/feedback-loops/snyk-pypdf-dos-hardening.md` — this report.
