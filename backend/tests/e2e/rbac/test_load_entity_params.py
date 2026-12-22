"""load_entity on a saved query that declares parameters.

A saved query takes a time window (from_datetime / to_datetime). Its stored
snapshot was produced a week ago. Asked about "the last hour", the agent wrote
code that calls load_entity(<id>) and filters the frame to today's hour:
load_entity served the week-old snapshot, so the filter left 0 rows - while
running the same saved query with the window as values returns today's rows.

Generated code can now pass the values: load_entity("<id>", params={...})
runs the saved code with them (the same no-LLM path describe_entity(params=)
uses) instead of serving the snapshot. A plain load_entity of a query that
declares parameters still serves the snapshot, and says so in the run's
output: when it was produced, and that params= runs it for other values.

Run:
    cd backend && uv run pytest tests/e2e/rbac/test_load_entity_params.py -m e2e -v
"""
import asyncio
import contextlib
import io
import os
import sqlite3
import tempfile
import uuid

import pytest

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.user import User

SAVED_CODE = """
def generate_df(ds_clients, excel_files, params):
    client = ds_clients[sorted(ds_clients)[0]]
    where, bind = [], {}
    if params.get("from_datetime"):
        where.append("issue_time >= :f")
        bind["f"] = params.get("from_datetime")
    if params.get("to_datetime"):
        where.append("issue_time <= :t")
        bind["t"] = str(params.get("to_datetime")) + ":59"
    sql = "SELECT account_id, issue_time, amount FROM codes"
    if where:
        sql += " WHERE " + " AND ".join(where)
    return client.execute_query(sql + " ORDER BY issue_time", params=bind)
"""

PARAMS = [
    {"name": "from_datetime", "type": "string", "source": "input"},
    {"name": "to_datetime", "type": "string", "source": "input"},
]

# What an agent generates for "the last hour": load the saved query, then
# cut it to the hour asked about.
AGENT_CODE_SNAPSHOT = """
def generate_df(ds_clients, excel_files, load_entity):
    import pandas as pd
    codes = load_entity("{ref}")
    codes["issue_time"] = pd.to_datetime(codes["issue_time"])
    lo = pd.Timestamp("2026-12-21 09:54")
    hi = pd.Timestamp("2026-12-21 10:54:59")
    return codes[(codes["issue_time"] >= lo) & (codes["issue_time"] <= hi)]
"""

# The same ask, with the window passed to the saved query.
AGENT_CODE_PARAMS = """
def generate_df(ds_clients, excel_files, load_entity):
    import pandas as pd
    codes = load_entity("{ref}", params={{"from_datetime": "2026-12-21 09:54",
                                          "to_datetime": "2026-12-21 10:54"}})
    codes["issue_time"] = pd.to_datetime(codes["issue_time"])
    return codes
"""

OLD_ROWS = [(111, "2026-12-13 09:10:00", 100), (222, "2026-12-13 15:30:00", 250)]
NEW_ROWS = [(333, "2026-12-21 09:58:00", 400), (444, "2026-12-21 10:20:00", 500),
            (555, "2026-12-21 10:54:30", 600), (666, "2026-12-21 11:05:00", 700)]
IN_WINDOW = [333, 444, 555]


def _hdr(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _insert(path, rows):
    conn = sqlite3.connect(path)
    conn.executemany("INSERT INTO codes VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()


@pytest.fixture
def world(test_client, bootstrap_admin, sqlite_data_source, update_tables_status_delta,
          wait_for_connection_indexing):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE codes (account_id INTEGER, issue_time TEXT, amount INTEGER)")
    conn.commit()
    conn.close()
    _insert(path, OLD_ROWS)
    ds = sqlite_data_source(name=f"dwh_{uuid.uuid4().hex[:4]}", user_token=admin["token"],
                            org_id=org_id, database=path)
    wait_for_connection_indexing(connection_id=ds["connections"][0]["id"],
                                 user_token=admin["token"], org_id=org_id)
    update_tables_status_delta(data_source_id=ds["id"], activate=["codes"],
                               user_token=admin["token"], org_id=org_id)
    # The saved query, its snapshot stored while the source held 13.12 only.
    resp = test_client.post(
        "/api/entities/global",
        json={"type": "model", "title": f"Issued codes {uuid.uuid4().hex[:6]}",
              "slug": f"issued-codes-{uuid.uuid4().hex[:8]}", "code": SAVED_CODE, "data": {},
              "parameters": PARAMS, "status": "published", "data_source_ids": [ds["id"]]},
        headers=_hdr(admin["token"], org_id),
    )
    assert resp.status_code == 200, resp.text
    ent = resp.json()
    run = test_client.post(f"/api/entities/{ent['id']}/run", json={},
                           headers=_hdr(admin["token"], org_id))
    assert run.status_code == 200, run.text
    assert sorted(int(r["account_id"]) for r in run.json()["data"]["rows"]) == [111, 222]
    # A week later: today's codes are in the source, the snapshot is not rerun.
    _insert(path, NEW_ROWS)
    yield {"admin": admin, "org_id": org_id, "ds": ds, "path": path, "entity": ent}
    with contextlib.suppress(OSError):
        os.unlink(path)


def _run_agent_code(w, code):
    """Resolve the code's loadables the way a run does, then call it.

    Returns (frame, errors, stdout)."""
    from app.ai.code_execution.loadables import resolve_loadables_for_code
    from app.ai.code_execution.sandbox.namespace import build_loadable_closures

    async def resolve():
        async with async_session_maker() as db:
            org = await db.get(Organization, w["org_id"])
            user = await db.get(User, w["admin"]["user_id"])
            return await resolve_loadables_for_code(db, org, None, user, code)

    registry = asyncio.run(resolve())
    errors = list(getattr(registry, "errors", None) or [])
    _load_step, load_entity = build_loadable_closures(dict(registry))
    ns: dict = {}
    exec(code, ns)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        df = ns["generate_df"]({}, [], load_entity)
    return df, errors, out.getvalue()


@pytest.mark.e2e
def test_the_snapshot_filtered_to_today_is_empty(world):
    """The case as it was: the snapshot answers 13.12, the filter
    asks for 21.12, nothing is left. Unchanged - but the run now says why."""
    df, _errors, stdout = _run_agent_code(world, AGENT_CODE_SNAPSHOT.format(ref=world["entity"]["id"]))
    assert len(df) == 0
    assert "stored snapshot" in stdout and "params=" in stdout, stdout


@pytest.mark.e2e
def test_load_entity_with_params_runs_the_saved_query_for_those_values(world):
    df, errors, _ = _run_agent_code(world, AGENT_CODE_PARAMS.format(ref=world["entity"]["id"]))
    assert not errors, errors
    assert sorted(int(t) for t in df["account_id"]) == IN_WINDOW


@pytest.mark.e2e
def test_params_by_title_and_two_windows_in_one_run(world):
    title = world["entity"]["title"]
    code = f'''
def generate_df(ds_clients, excel_files, load_entity):
    import pandas as pd
    a = load_entity("{title}", params={{"from_datetime": "2026-12-13 00:00", "to_datetime": "2026-12-13 23:59"}})
    b = load_entity("{title}", params={{"from_datetime": "2026-12-21 09:54", "to_datetime": "2026-12-21 10:54"}})
    a["w"] = "old"; b["w"] = "new"
    return pd.concat([a, b])
'''
    df, errors, _ = _run_agent_code(world, code)
    assert not errors, errors
    assert sorted(int(t) for t in df[df["w"] == "old"]["account_id"]) == [111, 222]
    assert sorted(int(t) for t in df[df["w"] == "new"]["account_id"]) == IN_WINDOW


@pytest.mark.e2e
def test_the_stored_snapshot_is_not_changed_by_a_run_with_values(test_client, world):
    w = world
    _run_agent_code(w, AGENT_CODE_PARAMS.format(ref=w["entity"]["id"]))
    got = test_client.get(f"/api/entities/{w['entity']['id']}", headers=_hdr(w["admin"]["token"], w["org_id"]))
    assert sorted(int(r["account_id"]) for r in got.json()["data"]["rows"]) == [111, 222]


@pytest.mark.e2e
def test_an_undeclared_parameter_is_a_resolution_error(world):
    code = f'''
def generate_df(ds_clients, excel_files, load_entity):
    return load_entity("{world['entity']['id']}", params={{"window": "1h"}})
'''
    from app.ai.code_execution.loadables import resolve_loadables_for_code

    async def resolve():
        async with async_session_maker() as db:
            org = await db.get(Organization, world["org_id"])
            user = await db.get(User, world["admin"]["user_id"])
            return await resolve_loadables_for_code(db, org, None, user, code)

    registry = asyncio.run(resolve())
    assert any("window" in e for e in registry.errors), registry.errors


@pytest.mark.e2e
def test_a_run_with_values_records_the_title_under_the_ref_as_written(world):
    """A ref loaded only with params= still gets its title, so the code can
    name the saved query beside it, as a plain load_entity(ref) does."""
    from app.ai.code_execution.loadables import LoadablesResolver, extract_entity_calls

    ref = world["entity"]["id"]
    plain, calls = extract_entity_calls(AGENT_CODE_PARAMS.format(ref=ref))
    assert not plain and calls

    async def resolve():
        async with async_session_maker() as db:
            org = await db.get(Organization, world["org_id"])
            user = await db.get(User, world["admin"]["user_id"])
            return await LoadablesResolver(db, org, None, user).resolve([], plain, entity_calls=calls)

    resolved = asyncio.run(resolve())
    assert not resolved["errors"], resolved["errors"]
    assert resolved["entity_titles"] == {ref: world["entity"]["title"]}


@pytest.mark.e2e
def test_params_that_are_not_a_literal_fail_clearly(world):
    code = f'''
def generate_df(ds_clients, excel_files, load_entity):
    p = {{"from_datetime": "2026-12-21 09:54"}}
    return load_entity("{world['entity']['id']}", params=p)
'''
    with pytest.raises(KeyError, match="literal"):
        _run_agent_code(world, code)
