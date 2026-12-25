"""Teradata connector contract, against a stand-in for the `teradatasql` driver.

The driver is the boundary: `tests/mocks/fake_teradatasql.py` replaces it with
a DuckDB-backed fake that reproduces the real driver's parameter checks, error
text (one line plus a Go stack trace), DBC dictionary views and cancel(). The
client, the shared engine pool, query cancellation, the timeout wrapper and the
schema renderer all run for real.

What the connector promises:
  * discovery shows exactly the tables and views the user can query, every
    column typed (views too), with primary-index / key information
  * one Teradata logon serves many queries (logons are slow and audited)
  * a query the agent gives up on stops on the server, not only in BOW
  * errors reach the user and the agent as one readable line, keeping the
    driver's exception type and the Teradata error code
  * the TLS / encryption settings on the form reach the driver
"""

import base64
import importlib.util
import pathlib
import sys
import time

import pytest

from app.data_sources import engine_pool

FAKE_PATH = pathlib.Path(__file__).resolve().parents[1] / "mocks" / "fake_teradatasql.py"
USER, PASSWORD = "bow_reader", "Reader#2026"


@pytest.fixture
def fake(monkeypatch):
    spec = importlib.util.spec_from_file_location("teradatasql", FAKE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "teradatasql", module)
    monkeypatch.delenv("FAKE_TERADATA_QVCI", raising=False)
    engine_pool.dispose_all()
    yield module
    engine_pool.dispose_all()


def _client(**overrides):
    from app.data_sources.clients.teradata_client import TeradataClient

    kwargs = {"host": "td.example.com", "database": "sales, finance, hr", "user": USER, "password": PASSWORD}
    kwargs.update(overrides)
    return TeradataClient(**kwargs)


def _tables(client):
    return {t.name: t for t in client.get_schemas()}


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


@pytest.mark.parametrize("qvci", ["0", "1"])
def test_view_columns_are_typed_whether_or_not_qvci_is_enabled(fake, monkeypatch, qvci):
    # DBC.ColumnsV reports view columns with a NULL type.
    monkeypatch.setenv("FAKE_TERADATA_QVCI", qvci)
    view = _tables(_client())["sales.v_monthly_revenue"]

    assert view.metadata_json["teradata"]["kind"] == "view"
    dtypes = {c.name: c.dtype for c in view.columns}
    assert dtypes == {"month_start": "DATE", "region": "CHAR(4)", "revenue": "DECIMAL(18,2)"}


def test_connection_test_count_matches_discovery_without_reading_columns(fake):
    client = _client()
    count = client.count_tables()
    requests_for_count = fake.STATS["requests"]

    assert count == len(client.get_schemas())
    assert not any("Columns" in s for s in fake.STATS["statements"][:requests_for_count])


# --------------------------------------------------------------------------
# Sessions, cancellation, timeouts
# --------------------------------------------------------------------------


def test_agent_query_timeout_cancels_the_query_on_the_server(fake):
    from app.ai.code_execution.code_execution import QueryCapturingClientWrapper, QueryTimeoutError

    client = _client()
    timings = []
    wrapper = QueryCapturingClientWrapper(client, [], timings, query_timeout_seconds=1)
    with pytest.raises(QueryTimeoutError):
        wrapper.execute_query("SELECT * FROM sales.slow_scan")

    assert timings[0]["cancellation"] == "cancelled (teradata cancel)"
    deadline = time.monotonic() + 5
    while fake.STATS["active"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert fake.STATS["cancels"] == 1
    assert fake.STATS["active"] == 0


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


@pytest.mark.parametrize("overrides,code", [
    ({"password": "wrong"}, "8017"),
    ({"host": "unreachable.invalid"}, "493"),
    ({"database": "no_such_db"}, "3802"),
])
def test_connection_test_failures_are_one_readable_line(fake, overrides, code):
    result = _client(**overrides).test_connection()

    assert result["success"] is False
    assert f"[Error {code}]" in result["message"]
    assert "\n" not in result["message"]


# --------------------------------------------------------------------------
# Connection settings
# --------------------------------------------------------------------------

def test_tls_and_encryption_settings_reach_the_driver(fake):
    pem = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUD\n-----END CERTIFICATE-----\n"
    client = _client(sslmode="verify-full", ssl_ca=pem, encryptdata=False)
    assert client.test_connection()["success"] is True

    sent = fake.STATS["last_logon"]
    assert sent["sslmode"] == "VERIFY-FULL"
    assert sent["encryptdata"] == "false"
    padded = sent["sslbase64"] + "=" * (-len(sent["sslbase64"]) % 4)
    assert base64.urlsafe_b64decode(padded).decode().strip() == pem.strip()
    assert all(isinstance(v, str) for v in sent.values())


def test_invalid_ssl_mode_is_rejected():
    with pytest.raises(ValueError):
        _client(sslmode="skip-verify")


def test_additional_params_reach_the_driver_as_strings(fake):
    client = _client(additional_params={"cop": False, "Account": "$M_acct", "coplast": "true"})
    assert client.test_connection()["success"] is True

    sent = fake.STATS["last_logon"]
    assert sent["cop"] == "false"
    assert sent["account"] == "$M_acct"
    assert sent["coplast"] == "true"


def test_additional_params_cannot_override_credentials_or_tls(fake):
    extras = {"password": "x", "sslmode": "DISABLE", "logdata": "token=abc", "encryptdata": "false"}
    client = _client(additional_params=extras)

    result = client.test_connection()
    assert result["success"] is False
    for key in extras:
        assert key in result["message"]

    # A connection saved before this check still runs, without them.
    client.execute_query("SELECT 1 AS x")
    sent = fake.STATS["last_logon"]
    assert sent["password"] == "***"  # the fake masks it; the real one was used
    assert sent["sslmode"] == "PREFER"
    assert sent["encryptdata"] == "true"
    assert "logdata" not in sent


def test_editing_a_connection_drops_its_pooled_sessions(fake):
    import json

    from app.services.connection_service import _invalidate_engine_pool

    client = _client()
    client.execute_query("SELECT 1 AS x")
    assert any(k[0] == client.teradata_uri for k in engine_pool._engines)

    class Connection:
        id = "c1"
        type = "teradata"
        config = json.dumps({"host": "td.example.com", "database": "sales, finance, hr"})

        def decrypt_credentials(self):
            return {"user": USER, "password": PASSWORD}

    _invalidate_engine_pool(Connection())
    assert not any(k[0] == client.teradata_uri for k in engine_pool._engines)


# --------------------------------------------------------------------------
# Agent guidance
# --------------------------------------------------------------------------


def test_prompt_says_read_only_and_examples_cannot_be_mistaken_for_real_tables(fake):
    # A real LLM (Haiku) attributed a sample query's `order_status` column to a
    # real sales.orders table, and offered to run a DELETE "after confirmation".
    client = _client()
    text = client.description
    real_tables = [t.name for t in client.get_schemas()]

    assert "read-only" in text.lower()
    for name in real_tables:
        assert name not in text
