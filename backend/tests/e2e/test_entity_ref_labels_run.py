"""Generated code that loads a saved query by id comes back from the run with
the saved query's title beside the id, and still runs the same way.

Uses the create_data streaming path with a stub coder (the LLM boundary) and
the real resolver against the database, like tests/e2e/test_loadables.py.
"""
import pytest

from app.dependencies import async_session_maker
from app.ai.code_execution.code_execution import StreamingCodeExecutor
from app.ai.code_execution.loadables import LoadablesResolver
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from tests.e2e.test_loadables import _StubSettings, _load, _run, _seed, _stub_coder

pytestmark = pytest.mark.e2e

TITLE = "Monthly Revenue Model"  # the entity _seed creates


def _generate(ids, code):
    from app.ai.schemas.codegen import CodeGenContext, CodeGenRequest

    async def go():
        async with async_session_maker() as db:
            report = await _load(db, Report, ids["report_id"])
            org = await _load(db, Organization, ids["org_id"])
            user = await _load(db, User, ids["user_id"])
            done = None
            async for ev in StreamingCodeExecutor(organization_settings=_StubSettings(enable=True)) \
                    .generate_and_execute_stream_v2(
                        request=CodeGenRequest(context=CodeGenContext(user_prompt="x", schemas_excerpt=""), retries=2),
                        ds_clients={}, excel_files=[],
                        code_generator_fn=_stub_coder(code),
                        loadable_resolver_fn=LoadablesResolver(db, org, report, user).resolve):
                if ev["type"] == "done":
                    done = ev["payload"]
            return done

    return _run(go())


def _code(ref):
    return (
        "def generate_df(ds_clients, excel_files, load_step, load_entity):\n"
        f"    df = load_entity('{ref}')\n"
        "    return df\n"
    )


def test_a_saved_query_loaded_by_id_is_named_in_the_returned_code():
    ids = _run(_seed())
    by_id = _generate(ids, _code(ids["entity_id"]))
    by_title = _generate(ids, _code(TITLE))

    assert not by_id["errors"], by_id["errors"]
    line = by_id["code"].splitlines()[1]
    assert ids["entity_id"] in line and line.endswith(f"# {TITLE}")
    # Only a comment was added: the run reads exactly what the bare id reads.
    assert by_id["df"].equals(by_title["df"]) and len(by_id["df"]) > 0
    # Loaded by its title, it is already readable and stays as written.
    assert by_title["code"] == _code(TITLE)


def test_an_unresolved_ref_reveals_no_title():
    ids = _run(_seed())
    missing = "ffffffff-0000-4000-8000-000000000000"
    done = _generate(ids, [_code(missing), _code(missing)])
    assert done["errors"]
    assert "#" not in done["code"]
