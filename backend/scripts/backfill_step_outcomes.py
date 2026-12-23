"""Fill the monitoring outcome of recent tool calls (and their runs) by hand.

    cd backend
    BOW_DATABASE_URL=... uv run python scripts/backfill_step_outcomes.py [--days 30] [--org ORG_ID] [--batch 500]

New calls get their outcome as they finish, and the server fills the last 30 days by itself
on start (diagnosis/sweep.py); run this only for another window or one organization. It classifies the finished calls
of the last ``--days`` days that have none (outcome_source = 'backfill'), then
re-rolls up their runs. The trace's success/failure mark ignores backfilled
outcomes: only calls classified as they finished change it. Safe to re-run.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def _main(args) -> None:
    import main  # noqa: F401 — registers every SQLAlchemy mapper
    from app.dependencies import async_session_maker
    from app.services.step_outcome import backfill_recent

    async with async_session_maker() as db:
        done = await backfill_recent(db, days=args.days, batch_size=args.batch, organization_id=args.org)
    print(f"classified {done['calls']} calls in {done['runs']} runs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--org", default=None)
    parser.add_argument("--batch", type=int, default=500)
    asyncio.run(_main(parser.parse_args()))
