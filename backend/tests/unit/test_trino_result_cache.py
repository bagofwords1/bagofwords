"""Result caching on Trino / Starburst connections.

Contract:
- off by default: every call reaches the cluster;
- on: a repeated read is answered without a second cluster query, until the
  TTL runs out;
- entries never cross identities (user, token, role, catalog) and never
  cover writes or clock/random-dependent reads;
- callers cannot corrupt the cached copy;
- the Starburst Enterprise bypass rides as a session property, only when
  asked for, and survives the discovery session properties;
- the Starburst connection form exposes and validates the settings.

The driver boundary (`engine_pool.get_engine`) is faked; nothing here talks
to a cluster.
"""
from __future__ import annotations

import pandas as pd
import pytest
from pydantic import ValidationError

from app.data_sources.clients import _trino_result_cache as cache_mod
from app.data_sources.clients import trino_client as mod
from app.data_sources.clients.trino_client import TrinoClient
from app.schemas.data_sources.configs import StarburstConfig


class _Cluster:
    """Counts the statements that reach the cluster; each answers with a
    fresh row so a cached answer is distinguishable from a live one."""

    def __init__(self):
        self.statements = []

    def cursor(self):
        cluster = self

        class _Cursor:
            description = [("n",)]

            def execute(self, sql, params=None):
                cluster.statements.append(sql)

            def fetchall(self):
                return [[len(cluster.statements)]]

            def close(self):
                pass

        return _Cursor()


class _Conn:
    def __init__(self, cluster):
        self.info = {}
        self.connection = type("Fairy", (), {"dbapi_connection": cluster})()

    def close(self):
        pass


@pytest.fixture
def cluster(monkeypatch):
    c = _Cluster()

    class _Engine:
        def connect(self):
            return _Conn(c)

    monkeypatch.setattr(mod, "get_engine", lambda *a, **k: _Engine())
    # A private cache per test: entries must not leak between tests.
    fresh = cache_mod.ResultCache()
    monkeypatch.setattr(mod, "RESULT_CACHE", fresh)
    return c


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cache_mod.time, "monotonic", lambda: now[0])
    return now


def _client(**overrides) -> TrinoClient:
    base = dict(host="coord.example.com", port=443, catalog="tpch", schema="sf1",
                user="alice", password="pw", protocol="https")
    base.update(overrides)
    return TrinoClient(**base)


SQL = "SELECT count(*) AS n FROM orders"


class TestCachingBehaviour:
    def test_off_by_default_every_call_reaches_the_cluster(self, cluster):
        c = _client()
        c.execute_query(SQL)
        c.execute_query(SQL)
        assert len(cluster.statements) == 2

    def test_repeated_read_is_served_from_cache(self, cluster):
        c = _client(cache_results=True)
        first = c.execute_query(SQL)
        again = c.execute_query("  SELECT count(*) AS n\n   FROM orders ;")
        assert len(cluster.statements) == 1
        pd.testing.assert_frame_equal(first, again)

    def test_a_new_client_for_the_same_identity_shares_the_entry(self, cluster):
        _client(cache_results=True).execute_query(SQL)
        _client(cache_results=True).execute_query(SQL)
        assert len(cluster.statements) == 1

    def test_entry_expires_after_the_ttl(self, cluster, clock):
        c = _client(cache_results=True, cache_ttl_minutes=5)
        c.execute_query(SQL)
        clock[0] += 5 * 60 - 1
        c.execute_query(SQL)
        assert len(cluster.statements) == 1
        clock[0] += 2
        c.execute_query(SQL)
        assert len(cluster.statements) == 2

    @pytest.mark.parametrize("other", [
        dict(user="bob"),
        dict(password="other-pw"),
        dict(role="admin"),
        dict(catalog="hive"),
        dict(timezone="Europe/Berlin"),
        dict(user="", password=None, access_token="tok-b"),
    ])
    def test_entries_never_cross_identities(self, cluster, other):
        _client(cache_results=True).execute_query(SQL)
        _client(cache_results=True, **other).execute_query(SQL)
        assert len(cluster.statements) == 2

    @pytest.mark.parametrize("sql", [
        "INSERT INTO t SELECT 1",
        "CREATE TABLE t AS SELECT 1",
        "CALL system.default.flush_results_cache()",
        "SELECT * FROM orders WHERE d = current_date",
        "SELECT now()",
        "SELECT random()",
        "SELECT uuid()",
        "SELECT current_user",
    ])
    def test_writes_and_volatile_reads_are_never_cached(self, cluster, sql):
        c = _client(cache_results=True)
        c.execute_query(sql)
        c.execute_query(sql)
        assert len(cluster.statements) == 2

    def test_mutating_a_returned_frame_does_not_change_the_cache(self, cluster):
        c = _client(cache_results=True)
        frame = c.execute_query(SQL)
        frame.loc[0, "n"] = -1
        assert c.execute_query(SQL).loc[0, "n"] == 1

    def test_results_above_the_row_cap_are_not_stored(self):
        rc = cache_mod.ResultCache(max_rows=1)
        assert rc.put("k", pd.DataFrame({"n": [1, 2]}), 60) is False
        assert rc.get("k") is None

    def test_oldest_entries_go_first_past_the_entry_cap(self):
        rc = cache_mod.ResultCache(max_entries=2)
        for k in ("a", "b", "c"):
            rc.put(k, pd.DataFrame({"n": [1]}), 60)
        assert rc.get("a") is None and rc.get("b") is not None and rc.get("c") is not None

    def test_a_failed_query_is_not_cached(self, cluster, monkeypatch):
        c = _client(cache_results=True)
        calls = []

        def boom(sql):
            calls.append(sql)
            raise RuntimeError("cluster down")

        monkeypatch.setattr(c, "_run_query", boom)
        for _ in range(2):
            with pytest.raises(RuntimeError):
                c.execute_query(SQL)
        assert len(calls) == 2


class TestServerCacheBypass:
    def test_not_sent_unless_asked_plain_trino_does_not_know_it(self):
        assert "session_properties" not in _client()._connect_args()

    def test_sent_as_a_session_property(self):
        args = _client(skip_server_results_cache=True)._connect_args()
        assert args["session_properties"] == {"skip_results_cache": "true"}

    def test_discovery_keeps_the_bypass_beside_its_own_limit(self):
        args = _client(skip_server_results_cache=True)._discovery_connect_args()
        assert args["session_properties"]["skip_results_cache"] == "true"
        if mod._limit_seconds(mod._DISCOVERY_QUERY_LIMIT):
            assert "query_max_execution_time" in args["session_properties"]


class TestStarburstSettings:
    BASE = dict(host="h", catalog="c")

    def test_defaults_leave_caching_off(self):
        cfg = StarburstConfig(**self.BASE)
        assert cfg.cache_results is False
        assert cfg.cache_ttl_minutes == 15
        assert cfg.skip_server_results_cache is False

    @pytest.mark.parametrize("ttl", [0, 1441])
    def test_ttl_is_bounded(self, ttl):
        with pytest.raises(ValidationError):
            StarburstConfig(**self.BASE, cache_ttl_minutes=ttl)

    def test_client_rejects_an_out_of_range_ttl(self):
        with pytest.raises(ValueError):
            _client(cache_ttl_minutes=0)

    def test_settings_reach_the_client(self):
        from app.data_sources.client_parameters import filter_client_parameters
        cfg = StarburstConfig(**self.BASE, cache_results=True, cache_ttl_minutes=30,
                              skip_server_results_cache=True).model_dump()
        allowed = filter_client_parameters(TrinoClient, cfg)
        c = TrinoClient(**allowed)
        assert (c.cache_results, c.cache_ttl_minutes, c.skip_server_results_cache) == (True, 30, True)
