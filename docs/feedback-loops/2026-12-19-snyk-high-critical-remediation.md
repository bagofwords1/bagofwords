# Feedback Loop — "Snyk reports open High/Critical open-source vulnerabilities"

The scheduled Snyk scan (SCA) over the backend (`uv`) and frontend (`yarn`)
dependency trees surfaced open High/Critical findings not yet covered by the
`.snyk` policy. This loop validates that each was either remediated by a lock
bump or is a no-fix-available issue whose vulnerable path is unreachable /
availability-only, and that the app still boots and both health probes stay
green after the dependency changes.

## Root cause (validated)

Four open High/Critical findings against the **backend** locked tree (the
frontend tree had **0** open — the only High/Critical there are the
`@nuxt/devtools` dev/build transitives already time-boxed in `.snyk`):

| Severity | Package (locked) | Snyk ID / CVE | Fixed in |
|---|---|---|---|
| CRITICAL | `python3-saml` 1.16.0 | SNYK-PYTHON-PYTHON3SAML-24534788 / CVE-2026-152871 | none (latest is 1.16.0) |
| HIGH | `pdfminer.six` 20251230 | SNYK-PYTHON-PDFMINERSIX-24223825 / CVE-2026-148942 | none (all versions) |
| HIGH | `python-multipart` 0.0.32 | SNYK-PYTHON-PYTHONMULTIPART-24526747 / CVE-2026-154999 | **0.0.36** |
| HIGH | `starlette` 1.3.1 | SNYK-PYTHON-STARLETTE-24583851 / CVE-2026-155725 | **1.11.0** |

- `backend/pyproject.toml:19` pinned `python-multipart>=0.0.32,<0.1` — below the
  0.0.36 fix for the Directory-Traversal in the `File` upload-path class.
- `backend/pyproject.toml:16` pinned `starlette>=1.3.1,<1.4` — below the 1.11.0
  fix for the DoS in `MultiPartParser.parse` (`starlette/formparsers.py`). The
  `<1.4` cap was conservative: `fastapi` 0.163.2 requires only
  `starlette>=0.46.0` and `fastapi-mail` only `<2.0.0`, so 1.11.x is allowed
  without bumping `fastapi`.
- `python3-saml`'s vulnerable function is `OneLogin_Saml2_Utils.validate_metadata_sign()`
  (signed-IdP-metadata verification). It is **never called** in this repo —
  `grep -rn validate_metadata_sign backend/app` returns zero call sites.
  `backend/app/services/saml_service.py:104` trusts operator-configured
  HTTPS/pinned-file metadata + a pinned `entityID` via `IdPMetadataParser.parse`;
  login assertion signatures run through `OneLogin_Saml2_Auth.process_response`
  (`validate_sign`), a different path this CVE does not cover.
- `pdfminer.six`'s infinite loop (`resolve1`/`resolve_all` cycle) is **reachable**
  from PDF ingestion (`backend/app/ai/agents/doc/doc.py:9` → `extract_pages`) but
  is availability-only (one worker hangs on one crafted document; no data
  exposure) and behind auth + org membership. No fixed version exists.

## Loop A — deterministic reproduction (no external services)

Snyk SCA is lockfile-accurate only when it reads the *installed* tree. The
`--package-manager=pip` remote resolver re-resolves transitives and reports
versions that do not match `uv.lock` (e.g. it claimed `starlette@1.7.0` while
the lock pins `1.3.1`), so the environment must be materialised first.

```bash
cd backend
uv sync --frozen --no-install-project --extra dev   # exact locked tree
uv pip install pip                                   # snyk pip plugin shells out to pip
.venv/bin/pip freeze | grep -vE '^-e |@ file://|^bagofwords' > /tmp/frozen.txt
source .venv/bin/activate
SNYK_TOKEN="$SNYK_PAT" snyk test \
  --file=/tmp/frozen.txt --package-manager=pip \
  --severity-threshold=high --policy-path="$PWD/../.snyk"
```

Observed **FAIL** (before the change): `Open : 4 [ 1 CRITICAL  3 HIGH ]` —
`python3-saml`, `pdfminer.six`, `python-multipart`, `starlette`.

## Loop B — live confirmation (optional, real credentials)

Requires the `SNYK_PAT` network secret (env var only; never committed/logged):
`snyk auth "$SNYK_PAT"` then re-run Loop A. The frontend leg is self-contained:
`cd frontend && snyk test --severity-threshold=high --policy-path=../.snyk`
→ `Tested 1243 dependencies … found 0 issues` (12 ignored, the `simple-git`
dev/build transitives).

## The fix

1. `backend/pyproject.toml`: `starlette>=1.3.1,<1.4` → `>=1.11.0,<1.12`;
   `python-multipart>=0.0.32,<0.1` → `>=0.0.36,<0.1`; comments updated with the
   Snyk IDs and the `fastapi`/`fastapi-mail` compatibility rationale.
2. `uv lock` → `starlette 1.3.1→1.11.1`, `python-multipart 0.0.32→0.0.37`
   (`fastapi` unchanged at 0.163.2).
3. `.snyk`: two time-boxed ignores (same 2026-12-21 re-review batch as the
   existing entries) for `SNYK-PYTHON-PYTHON3SAML-24534788` (unreachable
   `validate_metadata_sign`) and `SNYK-PYTHON-PDFMINERSIX-24223825` (reachable
   but availability-only, no fix — a bounded-resolve mitigation is the tracked
   follow-up).

Re-run Loop A output (after the change): `Open : 0 [ 0 CRITICAL  0 HIGH ]`;
`Ignored: 7 [ 4 CRITICAL  3 HIGH ]`. Flip to **PASS**.

## What this proves / regression notes

Boot + health after the dependency bump (fresh sandbox, no `TESTING`, so alembic
and the app share `db/app.db`):

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" \
       BOW_CONFIG_PATH="$PWD/../bow-config.dev.yaml" ENVIRONMENT=development \
       ANTHROPIC_API_KEY="<dummy, never called>" \
       BOW_ENCRYPTION_KEY="$(.venv/bin/python -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')"
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8099 &
curl -s http://127.0.0.1:8099/health            # {"status":"ok", ...}
curl -s http://127.0.0.1:8099/health/ready       # HTTP 200, checks: database=ok, scheduler=ok
```

Targeted suite (the HTTP/multipart/SAML surface most exposed to the starlette
jump) — **101 passed**:

```bash
pytest tests/unit/test_health.py tests/unit/test_saml_config.py \
       tests/e2e/test_saml_auth.py                         # 72 passed
pytest tests/e2e/test_file_upload_hardening.py \
       tests/e2e/rbac/test_file_access.py                  # 29 passed
```

- `starlette` 1.11.1 + `python-multipart` 0.0.37 + `fastapi` 0.163.2 interoperate:
  routing, lifespan, the readiness probe, multipart form parsing and real file
  uploads all behave as before.
- The SAML login path (`process_response` / `validate_sign`) is unchanged and
  green, confirming the `python3-saml` ignore is scoped to the unused
  `validate_metadata_sign` function only.
- Pre-existing `DeprecationWarning`s (`datetime.utcnow`, pydantic `from_orm`)
  are unrelated to this change and reproduce without it.
