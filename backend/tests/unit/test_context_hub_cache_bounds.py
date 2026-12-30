"""The process caches in context_hub stay bounded.

They are keyed on things that never stop changing (the prompt; the data-source
set, build and user), and a worker lives for weeks: an entry that is never
removed is memory the worker never gives back.
"""
import pytest

from app.ai.context import context_hub as hub


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(hub.time, "monotonic", lambda: now[0])
    return now


@pytest.mark.parametrize("max_entries", [1, 7, 256])
def test_distinct_keys_never_exceed_the_cap(clock, max_entries):
    cache = {}
    for i in range(1000):
        hub._cache_put(cache, ("org", f"prompt {i}"), i, ttl_s=120.0, max_entries=max_entries)
        assert len(cache) <= max_entries
    # What survives is what was stored last.
    assert sorted(v for _, v in cache.values()) == list(range(1000 - max_entries, 1000))


def test_entries_past_their_ttl_are_dropped_on_the_next_store(clock):
    cache = {}
    hub._cache_put(cache, "old", "a", ttl_s=120.0, max_entries=100)
    clock[0] += 60
    hub._cache_put(cache, "younger", "b", ttl_s=120.0, max_entries=100)
    clock[0] += 60  # "old" is now exactly at its TTL: no read would serve it
    hub._cache_put(cache, "new", "c", ttl_s=120.0, max_entries=100)
    assert set(cache) == {"younger", "new"}


def test_storing_a_key_again_makes_it_the_newest(clock):
    cache = {}
    for key in ("a", "b", "c"):
        hub._cache_put(cache, key, key, ttl_s=120.0, max_entries=3)
    hub._cache_put(cache, "a", "a2", ttl_s=120.0, max_entries=3)
    hub._cache_put(cache, "d", "d", ttl_s=120.0, max_entries=3)
    assert set(cache) == {"a", "c", "d"}
    assert cache["a"][1] == "a2"


def test_invalidating_one_org_leaves_the_others(clock, monkeypatch):
    schema, instructions = {}, {}
    monkeypatch.setattr(hub, "_SCHEMA_CACHE", schema)
    monkeypatch.setattr(hub, "_INSTRUCTIONS_CACHE", instructions)
    for cache in (schema, instructions):
        hub._cache_put(cache, ("org-1", "x"), 1, ttl_s=120.0, max_entries=10)
        hub._cache_put(cache, ("org-2", "x"), 2, ttl_s=120.0, max_entries=10)
    hub.invalidate_schema_cache("org-1")
    hub.invalidate_instructions_cache("org-1")
    assert list(schema) == [("org-2", "x")]
    assert list(instructions) == [("org-2", "x")]


@pytest.mark.parametrize("raw, expected", [("12", 12), ("", 64), ("nonsense", 64), ("0", 1), ("-5", 1)])
def test_cap_from_environment(monkeypatch, raw, expected):
    monkeypatch.setenv("BOW_TEST_CAP", raw)
    assert hub._cache_cap("BOW_TEST_CAP", 64) == expected
