"""Per-connection table counts on `GET /data_sources/{id}/full_schema`.

Contract:
  * `selected_count` / `total_tables` describe the whole agent, whatever
    filter is sent (existing behaviour, unchanged).
  * With `connection_filter`, the response also carries `scoped_selected_count`
    and `scoped_total`: the same two numbers for the filtered connections
    only. A view with one line per connection shows these.
  * The scoped pair is not narrowed by `search` or `selected_state`, so a
    search box does not change "N of M".
  * A connection with nothing selected reports 0, not the agent's total.
  * Without a connection filter the scoped pair is absent (null).

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_full_schema_scoped_counts.py -v
"""
from __future__ import annotations

import sqlite3
import uuid

import pytest

from tests.e2e.test_smart_instructions_planner_prompt import env, llm  # noqa: F401 (shared fixtures)

pytestmark = pytest.mark.e2e


def _db(tmp_path, name: str, tables: list[str]) -> str:
    path = tmp_path / f"{name}.sqlite"
    with sqlite3.connect(path) as db:
        for table in tables:
            db.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, label TEXT)")
    return str(path)


def _connection(client, headers, name: str, database: str) -> str:
    r = client.post(
        "/api/connections",
        json={"name": f"{name} {uuid.uuid4().hex[:6]}", "type": "sqlite", "config": {"database": database},
              "credentials": {}, "auth_policy": "system_only"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _schema(client, headers, agent_id: str, **query):
    r = client.get(f"/api/data_sources/{agent_id}/full_schema", params={"page": 1, "page_size": 100, **query},
                   headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def mixed_agent(test_client, env, tmp_path):  # noqa: F811
    """An agent on three connections with 3, 2 and 0 tables selected."""
    headers = env["headers"]
    catalogs = {
        "sales": ["sales_orders", "sales_items", "sales_refunds", "sales_targets"],
        "finance": ["finance_invoices", "finance_ledger", "finance_budget"],
        "empty": ["empty_one", "empty_two"],
    }
    selected = {"sales": catalogs["sales"][:3], "finance": catalogs["finance"][:2], "empty": []}
    connections = {key: _connection(test_client, headers, key, _db(tmp_path, key, tables))
                   for key, tables in catalogs.items()}
    r = test_client.post("/api/data_sources", headers=headers,
                         json={"name": f"Mixed {uuid.uuid4().hex[:6]}", "connection_ids": list(connections.values())})
    assert r.status_code == 200, r.text
    agent_id = r.json()["id"]
    # Start from nothing selected, whatever creation auto-selected.
    r = test_client.post(f"/api/data_sources/{agent_id}/bulk_update_tables", headers=headers,
                         json={"action": "deactivate"})
    assert r.status_code == 200, r.text
    r = test_client.put(f"/api/data_sources/{agent_id}/update_tables_status", headers=headers,
                        json={"activate": [t for names in selected.values() for t in names], "deactivate": []})
    assert r.status_code == 200, r.text
    return {"id": agent_id, "connections": connections, "catalogs": catalogs, "selected": selected}


def test_each_connection_reports_its_own_counts(test_client, env, mixed_agent):  # noqa: F811
    headers = env["headers"]
    all_selected = sum(len(v) for v in mixed_agent["selected"].values())
    all_tables = sum(len(v) for v in mixed_agent["catalogs"].values())

    for key, connection_id in mixed_agent["connections"].items():
        body = _schema(test_client, headers, mixed_agent["id"], connection_filter=connection_id)
        assert body["scoped_selected_count"] == len(mixed_agent["selected"][key]), key
        assert body["scoped_total"] == len(mixed_agent["catalogs"][key]), key
        # The agent-wide pair stays agent-wide.
        assert body["selected_count"] == all_selected
        assert body["total_tables"] == all_tables

    # The per-connection numbers add up to the agent's.
    scoped = [_schema(test_client, headers, mixed_agent["id"], connection_filter=c)
              for c in mixed_agent["connections"].values()]
    assert sum(b["scoped_selected_count"] for b in scoped) == all_selected
    assert sum(b["scoped_total"] for b in scoped) == all_tables


def test_scoped_counts_ignore_search_and_selection_filters(test_client, env, mixed_agent):  # noqa: F811
    headers = env["headers"]
    connection_id = mixed_agent["connections"]["sales"]
    expected = (len(mixed_agent["selected"]["sales"]), len(mixed_agent["catalogs"]["sales"]))

    for narrowing in ({"search": "refunds"}, {"selected_state": "unselected"}, {"search": "no_such_table"}):
        body = _schema(test_client, headers, mixed_agent["id"], connection_filter=connection_id, **narrowing)
        assert (body["scoped_selected_count"], body["scoped_total"]) == expected, narrowing
        # ...while the page itself is narrowed.
        assert body["total"] < expected[1], narrowing


def test_no_connection_filter_means_no_scoped_counts(test_client, env, mixed_agent):  # noqa: F811
    body = _schema(test_client, env["headers"], mixed_agent["id"])
    assert body["scoped_selected_count"] is None
    assert body["scoped_total"] is None
