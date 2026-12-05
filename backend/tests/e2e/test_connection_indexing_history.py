"""A connection's indexing run history: what started each run, who asked for
it, how it ended, and its log — for the people who manage the connection.

Before this, only the latest run of a connection could be read. Once a
reindex was pressed, the failed run it replaced — and its log, the one piece
of evidence an admin could send — was out of reach.

The contract pinned here:
  - every run of a connection is listed, newest first, with its trigger and
    the person behind it; the list carries no logs, one run read alone does;
  - only connection managers can read the history;
  - a run of another connection is not found through this one;
  - a run that could not read part of the catalog says which part and why,
    in its log and its numbers, and the tables indexed for that part earlier
    are still there.
"""
import time
import uuid
from pathlib import Path

import pytest

from app.ai.prompt_formatters import Table, TableColumn
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import discovery_progress

CONNECTION_TEST_DB_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite"
).resolve()

RUNS = "/api/connections/{id}/indexing/runs"


@pytest.fixture
def workspace(test_client, create_user, login_user, whoami, create_connection):
    """An admin, their organization, and a connection whose first indexing
    run (started by creating it) has finished."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    def connect(name):
        connection = create_connection(
            name=name, type="sqlite", config={"database": str(CONNECTION_TEST_DB_PATH)},
            credentials={}, user_token=token, org_id=org_id,
        )
        _settled(test_client, connection["id"], headers)
        return connection["id"]

    return {
        "admin": me, "headers": headers, "org_id": org_id, "token": token,
        "connect": connect, "connection_id": connect(f"History {uuid.uuid4().hex[:6]}"),
    }


def _settled(test_client, connection_id, headers, timeout_s=20.0):
    """The connection's latest run, once it has ended."""
    deadline = time.perf_counter() + timeout_s
    last = None
    while time.perf_counter() < deadline:
        r = test_client.get(f"/api/connections/{connection_id}/indexing?scope=org", headers=headers)
        if r.status_code == 200:
            last = r.json()
            if last["status"] in ("completed", "failed", "cancelled"):
                return last
        time.sleep(0.05)
    pytest.fail(f"indexing did not end within {timeout_s}s; last={last!r}")


def _reindex(test_client, connection_id, headers, **params):
    r = test_client.post(f"/api/connections/{connection_id}/reindex", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return _settled(test_client, connection_id, headers)


def _member_headers(test_client, workspace, create_user, login_user):
    """A regular member of the organization, who does not manage the connection."""
    email = f"member_{uuid.uuid4().hex[:10]}@test.com"
    r = test_client.post(
        f"/api/organizations/{workspace['org_id']}/members",
        json={"organization_id": workspace["org_id"], "email": email, "role": "member"},
        headers=workspace["headers"],
    )
    assert r.status_code == 200, r.text
    create_user(email=email, password="Test1234!")
    return {
        "Authorization": f"Bearer {login_user(email, 'Test1234!')}",
        "X-Organization-Id": str(workspace["org_id"]),
    }


@pytest.mark.e2e
def test_every_run_is_listed_newest_first_with_what_started_it(test_client, workspace):
    conn_id, headers = workspace["connection_id"], workspace["headers"]
    _reindex(test_client, conn_id, headers)
    _reindex(test_client, conn_id, headers, force="true")

    r = test_client.get(RUNS.format(id=conn_id), headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    runs = body["runs"]
    assert body["total"] == len(runs) == 3

    # Newest first; the run that created the catalog is the oldest.
    assert [run["trigger"] for run in runs] == ["manual", "manual", "created"]
    assert [run["created_at"] for run in runs] == sorted((run["created_at"] for run in runs), reverse=True)
    for run in runs:
        assert run["status"] == "completed" and run["scope"] == "org"
        # The person behind it, by name — not an id the admin has to look up.
        assert run["triggered_by"]["id"] == workspace["admin"]["id"]
        assert run["triggered_by"]["name"]
        assert run["item_count"] >= 1 and run["item_noun_plural"]
        assert run["duration_s"] is not None and run["duration_s"] >= 0
        assert run["created_at"].endswith("Z") and run["finished_at"].endswith("Z")


@pytest.mark.e2e
def test_the_list_carries_no_logs_and_one_run_read_alone_has_its_log(test_client, workspace):
    conn_id, headers = workspace["connection_id"], workspace["headers"]
    runs = test_client.get(RUNS.format(id=conn_id), headers=headers).json()["runs"]
    assert all(run["events"] is None and run["stats"] is None for run in runs)

    r = test_client.get(f"{RUNS.format(id=conn_id)}/{runs[0]['id']}", headers=headers)
    assert r.status_code == 200, r.text
    run = r.json()
    messages = [e["message"] for e in run["events"]]
    # The log covers the run from the moment it was queued to how it ended.
    assert messages[0].startswith("Queued")
    assert any(m.startswith("Indexing started") for m in messages)
    assert messages[-1].startswith("Completed")
    assert run["stats"]["table_count"] == run["item_count"]


@pytest.mark.e2e
def test_the_list_pages_and_filters_by_status(test_client, workspace):
    conn_id, headers = workspace["connection_id"], workspace["headers"]
    _reindex(test_client, conn_id, headers)
    _reindex(test_client, conn_id, headers)
    everything = test_client.get(RUNS.format(id=conn_id), headers=headers).json()["runs"]

    first = test_client.get(RUNS.format(id=conn_id), params={"limit": 2}, headers=headers).json()
    rest = test_client.get(RUNS.format(id=conn_id), params={"limit": 2, "offset": 2}, headers=headers).json()
    assert first["total"] == rest["total"] == 3
    assert [r["id"] for r in first["runs"] + rest["runs"]] == [r["id"] for r in everything]

    failed = test_client.get(RUNS.format(id=conn_id), params={"status": "failed"}, headers=headers).json()
    assert failed["runs"] == [] and failed["total"] == 0
    bad = test_client.get(RUNS.format(id=conn_id), params={"status": "nonsense"}, headers=headers)
    assert bad.status_code == 422, bad.text


@pytest.mark.e2e
def test_only_connection_managers_can_read_the_history(
    test_client, workspace, create_user, login_user,
):
    conn_id = workspace["connection_id"]
    run_id = test_client.get(RUNS.format(id=conn_id), headers=workspace["headers"]).json()["runs"][0]["id"]
    member = _member_headers(test_client, workspace, create_user, login_user)

    assert test_client.get(RUNS.format(id=conn_id), headers=member).status_code == 403
    assert test_client.get(f"{RUNS.format(id=conn_id)}/{run_id}", headers=member).status_code == 403
    # ...and nobody at all without signing in.
    assert test_client.get(RUNS.format(id=conn_id)).status_code == 401
    # The manager still can.
    assert test_client.get(f"{RUNS.format(id=conn_id)}/{run_id}", headers=workspace["headers"]).status_code == 200


@pytest.mark.e2e
def test_a_run_is_found_only_through_its_own_connection(test_client, workspace):
    conn_id, headers = workspace["connection_id"], workspace["headers"]
    other_id = workspace["connect"](f"Other {uuid.uuid4().hex[:6]}")
    other_run = test_client.get(RUNS.format(id=other_id), headers=headers).json()["runs"][0]["id"]

    assert test_client.get(f"{RUNS.format(id=conn_id)}/{other_run}", headers=headers).status_code == 404
    assert test_client.get(f"{RUNS.format(id=conn_id)}/{uuid.uuid4()}", headers=headers).status_code == 404
    mine = {run["id"] for run in test_client.get(RUNS.format(id=conn_id), headers=headers).json()["runs"]}
    assert other_run not in mine


class _PartlyReadableSource(DataSourceClient):
    """A source read schema by schema, one of which can stop answering."""

    unindexed_table_prefix_separator = "."

    def __init__(self, schemas, broken=None, reason=""):
        self.schemas, self.broken, self.reason = schemas, broken, reason

    @property
    def description(self):
        return "A source read schema by schema"

    def connect(self):  # pragma: no cover - not used by discovery
        raise NotImplementedError

    def test_connection(self):
        return {"success": True}

    def execute_query(self, **kwargs):  # pragma: no cover
        raise NotImplementedError

    def get_schema(self, table_name):  # pragma: no cover
        raise NotImplementedError

    def prompt_schema(self):  # pragma: no cover
        return ""

    @discovery_progress
    def get_schemas(self, progress_callback=None, event_sink=None):
        tables = []
        for schema, names in self.schemas.items():
            if schema == self.broken:
                if event_sink is not None:
                    event_sink("warning", f"Skipped {schema}: {self.reason}. Tables indexed for it earlier are kept.")
                continue
            tables.extend(
                Table(name=f"{schema}.{name}", columns=[TableColumn(name="id", dtype="bigint")],
                      pks=None, fks=None, metadata_json={"schema": schema})
                for name in names
            )
        return tables

    def unindexed_table_prefixes(self):
        return [self.broken] if self.broken else []

    def index_stats(self):
        if not self.broken:
            return {}
        return {"unreadable_datasets": [{"name": self.broken, "reason": self.reason}]}


@pytest.mark.e2e
def test_a_run_that_skips_part_of_the_catalog_says_which_and_why_and_keeps_its_tables(
    test_client, workspace, monkeypatch,
):
    from app.services.connection_service import ConnectionService

    conn_id, headers = workspace["connection_id"], workspace["headers"]
    schemas = {"sales": ["orders", "customers"], "finance": ["ledger"], "ops": ["tickets"]}
    secret = f"Pw-{uuid.uuid4().hex}"
    source = {"client": _PartlyReadableSource(schemas)}

    async def construct(self, *args, **kwargs):
        # Read with the connection's own credentials: the result decides what
        # the shared catalog holds, including what is removed from it.
        self.last_credential_identity = "system"
        return source["client"]

    monkeypatch.setattr(ConnectionService, "construct_client", construct)

    def table_names():
        r = test_client.get(f"/api/connections/{conn_id}/tables", headers=headers)
        assert r.status_code == 200, r.text
        return {t["name"] for t in r.json()}

    # Everything is readable: the catalog is the whole source.
    assert _reindex(test_client, conn_id, headers, force="true")["status"] == "completed"
    everything = {f"{s}.{t}" for s, names in schemas.items() for t in names}
    assert table_names() == everything

    # `finance` stops answering, and `ops` gains a table.
    reason = f"metastore timed out (password={secret})"
    grown = {**schemas, "ops": ["tickets", "pages"]}
    source["client"] = _PartlyReadableSource(grown, broken="finance", reason=reason)
    final = _reindex(test_client, conn_id, headers, force="true")

    # The run completes: one unreadable schema is not a failed catalog.
    assert final["status"] == "completed", final
    # The rest moved on, and what was indexed for `finance` is still there.
    assert table_names() == everything | {"ops.pages"}

    listed = test_client.get(RUNS.format(id=conn_id), headers=headers).json()["runs"][0]
    assert listed["id"] == final["id"] and listed["skipped_count"] == 1
    run = test_client.get(f"{RUNS.format(id=conn_id)}/{final['id']}", headers=headers).json()
    warnings = [e["message"] for e in run["events"] if e["level"] in ("warn", "warning")]
    # Which part, and why — in the log and in the numbers.
    assert any("finance" in m and "metastore timed out" in m for m in warnings), run["events"]
    (entry,) = run["stats"]["unreadable_datasets"]
    assert entry["name"] == "finance" and "metastore timed out" in entry["reason"]
    # The reason came from the source; a credential in it never reaches the log.
    assert secret not in str(run["events"])

    # The schema answers again: its tables are read fresh, nothing is left skipped.
    source["client"] = _PartlyReadableSource({**grown, "finance": ["ledger", "budget"]})
    healed = _reindex(test_client, conn_id, headers, force="true")
    assert table_names() == everything | {"ops.pages", "finance.budget"}
    healed_run = test_client.get(RUNS.format(id=conn_id), headers=headers).json()["runs"][0]
    assert healed_run["id"] == healed["id"] and healed_run["skipped_count"] == 0
