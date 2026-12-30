"""Do the process caches in context_hub stay bounded? (worker memory growth)

Runs ContextHub.prime_static() the way every agent turn does and reports how
many entries the two process caches hold and how much live Python memory the
process has. No LLM call is made; it only reads the app database.

    cd backend && source ../tools/agent/devbox_env.sh
    PYTHONPATH=. python ../tools/agent/worker_memory_cache_loop.py prompts 2000
    PYTHONPATH=. python ../tools/agent/worker_memory_cache_loop.py sources 300

prompts N   one new prompt per turn (the instructions cache key holds the prompt)
sources N   one turn per data-source subset, N at most (the schema cache key
            holds the set); seed sources first: seed_org.py --sqlite-sources 9
"""
import asyncio
import gc
import itertools
import logging
import sys
import tracemalloc

from sqlalchemy import select
from sqlalchemy.orm import selectinload


async def main(mode: str, n: int) -> None:
    import main as _app  # noqa: F401  registers every model
    from app.ai.context import context_hub as ch
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.organization import Organization
    from app.models.user import User

    logging.disable(logging.INFO)
    async with async_session_maker() as db:
        org = (await db.execute(select(Organization))).scalars().first()
        user = (await db.execute(select(User))).scalars().first()
        sources = (await db.execute(
            select(DataSource).options(selectinload(DataSource.connections))
            .where(DataSource.organization_id == org.id)
        )).scalars().all()
        if mode == "prompts":
            turns = [(sources, f"what were sales in region {i}?") for i in range(n)]
        else:
            subsets = (list(c) for r in range(1, len(sources) + 1)
                       for c in itertools.combinations(sources, r))
            turns = [(s, "what were sales last month?") for s in itertools.islice(subsets, n)]
        print(f"mode={mode} data_sources={len(sources)} turns={len(turns)}")
        marks = {0, len(turns) // 4, len(turns) // 2, (3 * len(turns)) // 4, len(turns) - 1}
        tracemalloc.start()
        first = None
        for i, (dss, prompt) in enumerate(turns):
            hub = ch.ContextHub(db=db, organization=org, report=None, data_sources=dss, user=user)
            await hub.prime_static(query=prompt)
            del hub
            if i in marks:
                gc.collect()
                live = tracemalloc.get_traced_memory()[0] / 1e6
                first = live if first is None else first
                print(f"turn {i + 1:5d}: schema_entries={len(ch._SCHEMA_CACHE):4d} "
                      f"instructions_entries={len(ch._INSTRUCTIONS_CACHE):5d} "
                      f"live_python={live:8.1f} MB (+{live - first:.1f})")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], int(sys.argv[2])))
