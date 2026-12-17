#!/usr/bin/env python3
"""Prompt rate limit — cost of the check on a large database.

Measures the real limiter (app.services.rate_limit_service.consume, the code
every prompt runs) in-process against a real database, before and after
seeding millions of rows, and prints the query plan of the count.

    cd backend && TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db \
      .venv/bin/python ../tools/agent/prompt_rate_limit_perf.py \
        --db-url postgresql://postgres@localhost:5433/bow_live \
        --template-completion-id <an existing completions.id> \
        --completions 3000000 --events 2000000

What is measured (each = one transaction, as a request does it: check + commit):
  * off       — limits not configured: the settings lookup only.
  * accept    — a user with history just under every limit (worst case for
                the count: limit-1 rows in the widest window).
  * refuse    — the same user at the limit (adds the retry-after lookup).
Seeding: ``--completions`` copies of a template completion row (so the
completions table really is that big) and ``--events`` rate-limit events for
20,000 other users spread over the last two days (an unpruned table, every
row inside or near the windows).
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "backend"))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from app.services import rate_limit_service as rls  # noqa: E402
from app.services.rate_limit_service import RateLimitExceeded, consume  # noqa: E402

LIMITS = {"minute": 60, "hour": 600, "day": 2000}


def _async_url(url: str) -> str:
    if url.startswith("sqlite:///"):
        return url.replace("sqlite:///", "sqlite+aiosqlite:///")
    return url.replace("postgresql://", "postgresql+asyncpg://")


def _pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def _summary(label, samples_ms):
    return {
        "case": label, "n": len(samples_ms),
        "p50_ms": round(statistics.median(samples_ms), 3),
        "p95_ms": round(_pct(samples_ms, 95), 3),
        "p99_ms": round(_pct(samples_ms, 99), 3),
        "max_ms": round(max(samples_ms), 3),
    }


async def _count(Session, table):
    async with Session() as db:
        return int((await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())


async def _prefill(Session, org_id, subject, n, now):
    """n events for subject, spread inside the widest window (newest > 1 min
    ago so the minute window stays free)."""
    async with Session() as db:
        await db.execute(text(
            "INSERT INTO rate_limit_events (scope, organization_id, subject_id, occurred_at) VALUES "
            "(:s, :o, :u, :t)"),
            [{"s": "prompt", "o": org_id, "u": subject, "t": now - timedelta(seconds=120 + i * 30)} for i in range(n)])
        await db.commit()


async def measure(Session, calls: int, tag: str):
    org_id = str(uuid.uuid4())
    results = []

    # off: what a prompt pays when no limit is configured.
    settings = SimpleNamespace(get_config=lambda key, default=None: SimpleNamespace(value=0))
    org = SimpleNamespace(id=org_id, settings=settings)  # settings joined, as on a real Organization
    user = SimpleNamespace(id=str(uuid.uuid4()))
    samples = []
    async with Session() as db:
        for _ in range(calls):
            t = time.perf_counter()
            await rls.check_prompt_rate_limit(db, org, user)
            samples.append((time.perf_counter() - t) * 1000)
    results.append(_summary(f"{tag}: off (no limit set)", samples))

    now = datetime.utcnow()

    async def accept_case(label, prefill, n_subjects):
        subjects = [str(uuid.uuid4()) for _ in range(n_subjects)]
        for s in subjects:
            if prefill:
                await _prefill(Session, org_id, s, prefill, now)
        check, commit = [], []
        for i in range(calls):
            s = subjects[i % len(subjects)]
            async with Session() as db:
                await db.execute(text("SELECT 1"))  # connection checked out, as in a request
                t = time.perf_counter()
                await consume(db, scope="prompt", organization_id=org_id, subject_id=s,
                              limits={**LIMITS, "day": prefill + 1 + (i // len(subjects))})
                t1 = time.perf_counter()
                await db.commit()
                t2 = time.perf_counter()
                check.append((t1 - t) * 1000)
                commit.append((t2 - t1) * 1000)
        results.append(_summary(f"{tag}: accept, {label} — check", check))
        results.append(_summary(f"{tag}: accept, {label} — commit", commit))
        return subjects

    await accept_case("typical user (5 rows in window)", 5, 50)
    prefill = LIMITS["day"] - 1
    subjects = await accept_case(f"worst case ({prefill}+ rows in window)", prefill, 50)

    # refuse: at the limit (no write; adds the retry-after lookup).
    samples, refused = [], 0
    for i in range(calls):
        s = subjects[i % len(subjects)]
        async with Session() as db:
            await db.execute(text("SELECT 1"))
            t = time.perf_counter()
            try:
                await consume(db, scope="prompt", organization_id=org_id, subject_id=s, limits=LIMITS)
                await db.commit()
            except RateLimitExceeded:
                refused += 1
                await db.rollback()
            samples.append((time.perf_counter() - t) * 1000)
    assert refused == calls, f"expected every call refused, got {refused}/{calls}"
    results.append(_summary(f"{tag}: refuse (at the day limit)", samples))
    return results, org_id, subjects[0]


async def seed(Session, dialect, template_id, n_completions, n_events):
    async with Session() as db:
        if n_completions and template_id:
            cols = [r[0] for r in (await db.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name='completions' ORDER BY ordinal_position"
                if dialect == "postgresql" else "SELECT name FROM pragma_table_info('completions')"))).all()]
            others = [c for c in cols if c != "id"]
            col_list = ", ".join(others)
            new_id = "gen_random_uuid()::text" if dialect == "postgresql" else "lower(hex(randomblob(16)))"
            batch = 500_000
            done = 0
            while done < n_completions:
                k = min(batch, n_completions - done)
                if dialect == "postgresql":
                    series = f"generate_series(1, {k}) AS g(x)"
                    # Spread copies over the last 90 days, like a long-lived org.
                    sel = ", ".join(
                        f"c.{col} - ((x + {done}) % 7776000) * interval '1 second'"
                        if col in ("created_at", "updated_at") else f"c.{col}" for col in others)
                    stmt = (f"INSERT INTO completions (id, {col_list}) "
                            f"SELECT {new_id}, {sel} FROM completions c, {series} WHERE c.id = :tid")
                else:
                    stmt = (f"WITH RECURSIVE g(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM g WHERE x < {k}) "
                            f"INSERT INTO completions (id, {col_list}) "
                            f"SELECT {new_id}, {col_list} FROM completions c, g WHERE c.id = :tid")
                await db.execute(text(stmt), {"tid": template_id})
                await db.commit()
                done += k
                print(f"  completions +{done:,}", flush=True)
        if n_events:
            org = str(uuid.uuid4())
            if dialect == "postgresql":
                await db.execute(text(
                    "INSERT INTO rate_limit_events (scope, organization_id, subject_id, occurred_at) "
                    "SELECT 'prompt', :o, 'u' || (x % 20000), now() at time zone 'utc' - (x % 172800) * interval '1 second' "
                    "FROM generate_series(1, :n) AS g(x)"), {"o": org, "n": n_events})
            else:
                await db.execute(text(
                    "WITH RECURSIVE g(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM g WHERE x < :n) "
                    "INSERT INTO rate_limit_events (scope, organization_id, subject_id, occurred_at) "
                    "SELECT 'prompt', :o, 'u' || (x % 20000), datetime('now', '-' || (x % 172800) || ' seconds') FROM g"),
                    {"o": org, "n": n_events})
            await db.commit()
            print(f"  rate_limit_events +{n_events:,}", flush=True)
        if dialect == "postgresql":
            await db.execute(text("ANALYZE completions"))
            await db.execute(text("ANALYZE rate_limit_events"))
            await db.commit()


async def explain(Session, dialect, org_id, subject):
    now = datetime.utcnow()
    sql = ("SELECT sum(CASE WHEN occurred_at > :m THEN 1 ELSE 0 END), "
           "sum(CASE WHEN occurred_at > :h THEN 1 ELSE 0 END), "
           "sum(CASE WHEN occurred_at > :d THEN 1 ELSE 0 END) FROM rate_limit_events "
           "WHERE scope = 'prompt' AND organization_id = :o AND subject_id = :u AND occurred_at > :d")
    params = {"m": now - timedelta(minutes=1), "h": now - timedelta(hours=1), "d": now - timedelta(days=1),
              "o": org_id, "u": subject}
    prefix = "EXPLAIN (ANALYZE, BUFFERS) " if dialect == "postgresql" else "EXPLAIN QUERY PLAN "
    async with Session() as db:
        rows = (await db.execute(text(prefix + sql), params)).all()
    return "\n".join(" | ".join(str(c) for c in r) for r in rows)


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db-url", required=True)
    p.add_argument("--template-completion-id")
    p.add_argument("--completions", type=int, default=0)
    p.add_argument("--events", type=int, default=0)
    p.add_argument("--calls", type=int, default=500)
    p.add_argument("--skip-baseline", action="store_true")
    p.add_argument("--out")
    a = p.parse_args()

    engine = create_async_engine(_async_url(a.db_url), pool_size=5)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    dialect = engine.dialect.name
    report = {"dialect": dialect, "limits": LIMITS, "runs": []}

    async def snapshot(tag):
        c = await _count(Session, "completions")
        e = await _count(Session, "rate_limit_events")
        print(f"\n[{tag}] completions={c:,} rate_limit_events={e:,}", flush=True)
        rows, org_id, subject = await measure(Session, a.calls, tag)
        for r in rows:
            print(f"  {r['case']:<62} p50 {r['p50_ms']:>7} ms  p95 {r['p95_ms']:>7} ms  p99 {r['p99_ms']:>7} ms")
        plan = await explain(Session, dialect, org_id, subject)
        report["runs"].append({"tag": tag, "completions": c, "rate_limit_events": e, "results": rows, "plan": plan})
        return plan

    if not a.skip_baseline:
        await snapshot("before")
    if a.completions or a.events:
        print(f"\nseeding {a.completions:,} completions and {a.events:,} events ...", flush=True)
        t = time.time()
        await seed(Session, dialect, a.template_completion_id, a.completions, a.events)
        print(f"  seeded in {time.time() - t:.0f}s", flush=True)
    plan = await snapshot("after")
    print("\ncount query plan (after):\n" + plan)
    if a.out:
        with open(a.out, "w") as f:
            json.dump(report, f, indent=2, default=str)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
