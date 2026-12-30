"""Worker memory reporting: what the log says when a worker grows."""
import asyncio
import logging

import pytest

from app.core import memory_monitor as mm


@pytest.fixture(autouse=True)
def fresh_activity(monkeypatch):
    monkeypatch.setattr(mm, "activity", mm._Activity())


@pytest.mark.parametrize("raw, expected", [
    ("/api/reports/0b1e6c0e-7d7c-4c0e-9d57-2f3a0f6f1a11/completions", "/api/reports/:id/completions"),
    ("/api/files/42", "/api/files/:id"),
    ("/api/v2/health", "/api/v2/health"),
    ("report_0b1e6c0e-7d7c-4c0e-9d57-2f3a0f6f1a11", "report_:id"),
])
def test_ids_collapse_to_one_key(raw, expected):
    assert mm.normalize(raw) == expected


@pytest.mark.parametrize("method, path, expected", [
    ("GET", "/api/files/42", "GET /api/files/:id"),
    ("GET", "/_nuxt/entry.D3adB33f.js", "GET /_nuxt/*"),
    ("GET", "/_nuxt/builds/meta/abc.json", "GET /_nuxt/*"),
    ("GET", "/health", "GET /health"),
    ("GET", "/", "GET /"),
])
def test_only_api_routes_are_named_individually(method, path, expected):
    assert mm.route_key(method, path) == expected


def test_sample_reports_this_process():
    s = mm.sample()
    assert s["rss_mb"] is None or s["rss_mb"] > 0  # None where there is no /proc
    assert s["py_blocks"] > 0 and s["threads"] >= 1


class _Readings:
    """Feeds a GrowthTracker one resident-memory reading per check, five
    minutes apart, and collects the warnings."""

    def __init__(self, monkeypatch, caplog, warn_mb=500.0):
        self.now, self.rss, self.caplog = 0.0, None, caplog
        monkeypatch.setattr(mm, "rss_mb", lambda: self.rss)
        self.tracker = mm.GrowthTracker(warn_mb, clock=lambda: self.now)

    def read(self, rss):
        self.rss = rss
        self.now += 300
        self.caplog.clear()
        with self.caplog.at_level(logging.INFO, logger=mm.logger.name):
            self.tracker.check()
        assert "worker_memory " in self.caplog.records[0].getMessage()
        return [r.getMessage() for r in self.caplog.records if r.levelno == logging.WARNING]


def test_growth_warning_names_what_ran(monkeypatch, caplog):
    readings = _Readings(monkeypatch, caplog)
    assert readings.read(1000.0) == []
    mm.activity.begin("POST /api/reports/:id/completions")   # still streaming
    mm.activity.begin("GET /api/files/:id")
    mm.activity.end("GET /api/files/:id")
    mm.activity.note("job report_:id")
    (warning,) = readings.read(1800.0)
    assert "grew 800 MB (1000 -> 1800 MB) in 5 min" in warning
    started, running = warning.split("still running:")
    assert "GET /api/files/:id x1" in started and "job report_:id x1" in started
    assert "POST /api/reports/:id/completions x1" in running and "/api/files" not in running


@pytest.mark.parametrize("step_mb", [20.0, 100.0, 499.0])
def test_slow_growth_warns_once_per_threshold(monkeypatch, caplog, step_mb):
    """No single interval comes near the threshold; the total does."""
    readings = _Readings(monkeypatch, caplog)
    rss, warned_at = 1000.0, []
    readings.read(rss)
    for _ in range(int(1600 / step_mb)):
        rss += step_mb
        mm.activity.note("GET /api/slow")
        if readings.read(rss):
            warned_at.append(rss)
    assert len(warned_at) == int((rss - 1000.0) // (step_mb * -(-500.0 // step_mb)))
    assert all(b - a >= 500.0 for a, b in zip([1000.0] + warned_at, warned_at))


def test_slow_growth_warning_names_everything_since_the_last_one(monkeypatch, caplog):
    readings = _Readings(monkeypatch, caplog)
    readings.read(1000.0)
    mm.activity.note("POST /api/early")
    assert readings.read(1300.0) == []
    mm.activity.note("POST /api/late")
    (warning,) = readings.read(1600.0)
    assert "POST /api/early x1" in warning and "POST /api/late x1" in warning and "in 10 min" in warning
    # The next warning starts from here: neither the memory nor the names carry over.
    mm.activity.note("POST /api/after")
    assert readings.read(2000.0) == []
    (warning,) = readings.read(2100.0)
    assert "(1600 -> 2100 MB)" in warning and "/api/early" not in warning


def test_growth_is_measured_from_the_lowest_reading(monkeypatch, caplog):
    readings = _Readings(monkeypatch, caplog)
    for rss in (1400.0, 900.0, 1350.0):   # a drop is not growth; 900 -> 1350 is under 500
        assert readings.read(rss) == []
    (warning,) = readings.read(1400.0)
    assert "(900 -> 1400 MB)" in warning


def test_steady_memory_never_warns(monkeypatch, caplog):
    readings = _Readings(monkeypatch, caplog)
    for rss in [1500.0, 1700.0, 1450.0, 1900.0, 1600.0] * 20:
        assert readings.read(rss) == []


def test_no_proc_means_lines_without_warnings(monkeypatch, caplog):
    readings = _Readings(monkeypatch, caplog)
    assert readings.read(None) == [] and readings.read(None) == []


def test_activity_is_per_window_and_bounded():
    for i in range(mm._MAX_ACTIVITY_KEYS * 3):
        mm.activity.note(f"GET /api/odd/{i}x")
    assert len(mm.activity.drain()) == mm._MAX_ACTIVITY_KEYS
    assert not mm.activity.drain()


def test_middleware_tracks_a_request_only_while_it_runs():
    seen = {}

    async def app(scope, receive, send):
        seen["during"] = dict(mm.activity._running)
        raise RuntimeError("handler failed")

    async def go():
        with pytest.raises(RuntimeError):
            await mm.MemoryActivityMiddleware(app)({"type": "http", "method": "GET", "path": "/api/x/7"}, None, None)

    asyncio.run(go())
    assert seen["during"] == {"GET /api/x/:id": 1}
    assert not mm.activity._running


def test_interval_zero_turns_it_off(monkeypatch, caplog):
    monkeypatch.setenv("BOW_MEMORY_LOG_INTERVAL_S", "0")
    with caplog.at_level(logging.INFO, logger=mm.logger.name):
        asyncio.run(mm.run())
    assert not caplog.records
