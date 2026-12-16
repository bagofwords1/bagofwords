"""Power BI discovery continues an interrupted crawl instead of starting over.

Per-model introspection (COLUMNSTATISTICS / INFO.VIEW) is the slow,
rate-limited part of a tenant crawl. With a unit sink, every model read is
staged as it is read, and a later attempt of the same crawl reads only the
models the earlier one did not finish — with the same catalog as a full crawl.
"""
import pytest

from app.data_sources.clients.progress import IndexingCancelled
from tests.unit.test_powerbi_schema_refresh import Tenant, client


class Sink:
    """The `unit_sink` contract (services/indexing_units.py), held in memory."""

    def __init__(self, staged=None):
        self.units = dict(staged or {})
        self.reused = 0

    def staged(self, key):
        payload = self.units.get(key)
        if payload is not None:
            self.reused += 1
        return payload

    def put(self, key, payload, version=None):
        self.units.setdefault(key, payload)


class CountingTenant(Tenant):
    """Counts model introspections."""

    def __init__(self, models):
        super().__init__(models)
        self.introspected: list[str] = []

    def response(self, method, url, **kwargs):
        query = (kwargs.get("json") or {}).get("queries", [{}])[0].get("query", "")
        if "executeQueries" in url and "COLUMNSTATISTICS" in query:
            self.introspected.append(url.split("/datasets/")[1].split("/")[0])
        return super().response(method, url, **kwargs)


def stop_after(n_models):
    """A progress callback that stops the crawl (as a user's stop does) once
    `n_models` models have finished introspection."""

    def cb(phase, item, done, total):
        if phase == "model_introspection" and item is not None and done >= n_models:
            raise IndexingCancelled()

    return cb


def _catalog(tables):
    return {
        (t.metadata_json["powerbi"]["datasetId"], t.name): tuple(sorted(c.name for c in t.columns))
        for t in tables
    }


MODELS = [
    ("ws-a", "ds-1", ["a1", "a2"]),
    ("ws-a", "ds-2", ["b1"]),
    ("ws-b", "ds-3", ["c1", "c2", "c3"]),
    ("ws-b", "ds-4", ["d1"]),
]


def test_continued_crawl_reads_only_unfinished_models_and_matches_a_full_crawl():
    full = _catalog(client(Tenant(MODELS)).get_schemas())

    # First attempt is stopped after two models were introspected.
    sink = Sink()
    with pytest.raises(IndexingCancelled):
        client(CountingTenant(MODELS)).get_schemas(unit_sink=sink, progress_callback=stop_after(2))
    finished = {key.split(":", 1)[1] for key in sink.units}
    assert 2 <= len(finished) < len(MODELS)

    # The next attempt of the same crawl continues from those units.
    resumed_sink = Sink(sink.units)
    second = CountingTenant(MODELS)
    tables = client(second).get_schemas(unit_sink=resumed_sink)

    assert set(second.introspected).isdisjoint(finished)
    assert set(second.introspected) == {m[1] for m in MODELS} - finished
    assert resumed_sink.reused == len(finished)
    assert _catalog(tables) == full


def test_every_model_read_is_staged_for_a_later_attempt():
    sink = Sink()
    client(Tenant(MODELS)).get_schemas(unit_sink=sink)
    assert {key for key in sink.units} == {f"model:{m[1]}" for m in MODELS}
    assert all(payload["tables"] for payload in sink.units.values())
