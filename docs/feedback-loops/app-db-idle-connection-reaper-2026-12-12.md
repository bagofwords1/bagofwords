# Sandbox Feedback Loop — idle app-database connections fill PostgreSQL

Investigated from a self-hosted Docker Compose report: the bundled PostgreSQL
showed 96, then 100, backends from the app container, every one `idle`, while
nobody was using the product. 100 is stock `max_connections`, so the next
connect — the app's own, `psql`, a backup — is refused with
`FATAL: sorry, too many clients already`.

## Root cause

Not a leak of work: nothing was `idle in transaction`. The pools simply never
give connections back.

| Per uvicorn worker | Kept idle | Ceiling |
|---|---|---|
| Async engine (`backend/app/settings/database.py`) | 20 | 40 |
| Sync engine for `SessionLocal` (`backend/app/dependencies.py`) | 5 | 15 |
| Sync engine for the APScheduler job store (`backend/app/core/scheduler.py`) | 5 | 15 |

`start.sh` runs up to 4 workers, so the idle floor after one burst is up to
120 and the ceiling 280, against 100 slots. A SQLAlchemy `QueuePool` has no
idle reaper: `pool_recycle` replaces a connection at checkout, it never closes
one that is sitting unused. The server-side fix (`idle_session_timeout`) is
PostgreSQL 14+ and an unknown startup parameter fails every connect, so it has
to stay opt-in — which left Compose installs with nothing.

## Fix

- `backend/app/core/db_idle_reaper.py`: a per-worker task closes pooled
  connections that were returned to the pool more than
  `BOW_DB_POOL_IDLE_TTL_S` seconds ago (default 300, `0` = off). Client-side,
  so it works on any PostgreSQL version. A checked-out connection is never in
  the idle queue, so running queries and open transactions are untouched.
- `SessionLocal` and the scheduler job store share one sync engine (same
  geometry as before, one pool instead of two).
- Compose files start the bundled PostgreSQL with `max_connections=300`
  (`POSTGRES_MAX_CONNECTIONS` to change it), matching the Helm chart, because
  the *burst* ceiling is still above 100.

Pool sizes and every existing setting (`BOW_DB_POOL_SIZE`,
`BOW_DB_MAX_OVERFLOW`, `BOW_DB_IDLE_SESSION_TIMEOUT_MS`) are unchanged.

## Environment

Real PostgreSQL 16 sized like the report (`max_connections=100`), the backend
started the way `start.sh` does on an 8-core host (4 workers). No LLM and no
browser are involved: the surface under test is the HTTP API and the database.

```bash
PGBIN=/usr/lib/postgresql/16/bin; PGDATA=/var/lib/postgresql/bowpg
su postgres -c "$PGBIN/initdb -D $PGDATA -U bow --auth=trust"
su postgres -c "$PGBIN/pg_ctl -D $PGDATA -l $PGDATA/log.txt -w start \
  -o '-p 5544 -c max_connections=100 -c listen_addresses=127.0.0.1'"
psql -h 127.0.0.1 -p 5544 -U bow postgres -c "create database bagofwords"

cd backend
export BOW_DATABASE_URL=postgresql://bow@127.0.0.1:5544/bagofwords
export BOW_ENCRYPTION_KEY=<fernet>
uv run alembic upgrade head
uv run uvicorn main:app --port 8000 --workers 4
uv run python ../tools/agent/seed_org.py        # admin + org through the API
```

Keep `PGDATA` out of a session scratch directory: its permissions were reset
mid-run here and PostgreSQL panicked on `pg_control`.

## Loop

1. **Burst**: 3000 authenticated GETs, 300 at a time, over
   `/api/organizations`, `/api/reports`, `/api/data_sources`,
   `/api/users/whoami` (httpx, one client).
2. **Observe**: `select count(*) from pg_stat_activity where
   datname='bagofwords'` right after, then while the app is left alone.
3. **Re-use**: a second, smaller burst (400 requests, 20 at a time) after
   reaping must return 200 for every request.

## Results

| Run | Right after the burst | Left alone | Follow-up burst |
|---|---|---|---|
| Before the fix | 82 | 86 after 75s — never drains | — |
| Fix, default (300s) | 78–82 | 82 at 240s → 33 at 330s → 22 at 400s | 400/400 OK |
| Fix, `BOW_DB_POOL_IDLE_TTL_S=20` | 75 | 8–11 after 30s | 3 × 400/400 OK |
| Fix, `BOW_DB_POOL_IDLE_TTL_S=0` | 76 | 78 after 60s (old behaviour, reaper not started) | — |
| Fix, 20s + `BOW_DB_IDLE_SESSION_TIMEOUT_MS=5000` + pool 5/5 | 24 | 8 after 40s | 400/400 OK, no reaper errors |

Each worker logs its own passes, e.g.
`db_idle_reaper.closed_idle connections=17 ttl_s=300`.

The 3000-request burst itself still overran the 100-slot server in every run
(about 1100 responses were 500 with `too many clients already`, before and
after). That is the burst ceiling, which this change does not lower; the
Compose `max_connections=300` is what covers it, and it was **not** exercised
here because there is no Docker daemon in the sandbox.

## Tests

- `backend/tests/unit/test_db_idle_reaper.py` — real SQLAlchemy pools over
  SQLite files: idle connections closed, recent ones kept, a checked-out one
  never closed, capacity and ceiling intact after repeated reaping, NullPool
  ignored, async engine, TTL parsing and the off switch.
- `uv run pytest tests/unit/test_db_idle_reaper.py tests/unit/test_db_pool_config.py`

## Not verified

- The Compose files against a running Docker daemon.
- IAM-authenticated databases (RDS/Cloud SQL token auth); the reaper only
  closes connections, new ones go through the unchanged connect hooks.
- Behaviour behind PgBouncer.
