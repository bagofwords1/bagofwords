"""A create_data run reports which saved queries its code read, and how fresh
their rows are, so the result card and the trace can name them.

Drives the create_data streaming path (StreamingCodeExecutor.generate_and_
execute_stream_v2) with a stub coder in place of the LLM and the real resolver,
on the saved query of tests/e2e/rbac/test_load_entity_params.py: a snapshot
stored while the source held 13.12 only, declaring a time window parameter.
"""
import asyncio
import time
from datetime import datetime, timezone

import pytest

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.user import User
from tests.e2e.rbac.test_load_entity_params import IN_WINDOW, world  # noqa: F401 (fixture)

pytestmark = pytest.mark.e2e

WINDOW = {"from_datetime": "2026-12-21 09:54", "to_datetime": "2026-12-21 10:54"}


def _run(w, code):
    """The `done` payload of a create_data run whose coder writes ``code``."""
    from app.ai.code_execution.code_execution import StreamingCodeExecutor
    from app.ai.code_execution.loadables import LoadablesResolver
    from app.ai.schemas.codegen import CodeGenContext, CodeGenRequest

    async def coder(**_):
        return code

    async def go():
        async with async_session_maker() as db:
            org = await db.get(Organization, w["org_id"])
            user = await db.get(User, w["admin"]["user_id"])
            resolver = LoadablesResolver(db, org, None, user)
            done = None
            async for ev in StreamingCodeExecutor().generate_and_execute_stream_v2(
                request=CodeGenRequest(context=CodeGenContext(user_prompt="x", schemas_excerpt=""), retries=1),
                ds_clients={}, excel_files=[], code_generator_fn=coder,
                loadable_resolver_fn=resolver.resolve,
            ):
                if ev["type"] == "done":
                    done = ev["payload"]
            return done

    return asyncio.run(go())


def _code(*calls):
    body = "\n".join(f"    f{i} = {c}" for i, c in enumerate(calls))
    names = ", ".join(f"f{i}" for i in range(len(calls)))
    return (
        "def generate_df(ds_clients, excel_files, load_entity):\n"
        "    import pandas as pd\n"
        f"{body}\n"
        f"    return pd.concat([{names}])\n"
    )


def test_a_snapshot_read_names_the_saved_query_and_its_age(world):
    ent = world["entity"]
    done = _run(world, _code(f'load_entity("{ent["id"]}")'))
    assert not done["errors"], done["errors"]
    [sq] = done["saved_queries"]
    assert (sq["id"], sq["title"], sq["mode"]) == (ent["id"], ent["title"], "snapshot")
    assert sq["params"] is None and sq["rows"] == 2
    # When the stored rows were made: the saved query was run moments ago.
    when = datetime.fromisoformat(sq["refreshed_at"])
    assert when.tzinfo is not None
    assert abs((datetime.now(timezone.utc) - when).total_seconds()) < 600


def test_a_run_with_values_names_the_values_and_when_it_ran(world):
    ent = world["entity"]
    done = _run(world, _code(f'load_entity("{ent["title"]}", params={WINDOW!r})'))
    assert not done["errors"], done["errors"]
    [sq] = done["saved_queries"]
    assert (sq["id"], sq["mode"], sq["params"]) == (ent["id"], "run", WINDOW)
    assert sq["rows"] == len(IN_WINDOW)
    first = datetime.fromisoformat(sq["refreshed_at"])
    assert first.tzinfo is not None
    assert abs((datetime.now(timezone.utc) - first).total_seconds()) < 600

    # The same values again are served from the cached run: the age is that
    # run's, not the moment of this read.
    time.sleep(1.5)
    again = _run(world, _code(f'load_entity("{ent["title"]}", params={WINDOW!r})'))
    [sq2] = again["saved_queries"]
    assert abs((datetime.fromisoformat(sq2["refreshed_at"]) - first).total_seconds()) < 1


def test_each_way_a_saved_query_is_read_is_listed_once(world):
    ent = world["entity"]
    done = _run(world, _code(
        f'load_entity("{ent["id"]}")',
        f'load_entity("{ent["id"]}")',  # the same read again: listed once
        f'load_entity("{ent["id"]}", params={WINDOW!r})',
    ))
    assert not done["errors"], done["errors"]
    assert sorted(sq["mode"] for sq in done["saved_queries"]) == ["run", "snapshot"]


def test_code_that_reads_no_saved_query_lists_none(world):
    code = "def generate_df(ds_clients, excel_files):\n    import pandas as pd\n    return pd.DataFrame({'a': [1]})\n"
    done = _run(world, code)
    assert not done["errors"], done["errors"]
    assert done["saved_queries"] == []
