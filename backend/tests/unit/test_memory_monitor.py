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


def test_sample_reports_this_process():
    s = mm.sample()
    assert s["rss_mb"] > 0 and s["py_blocks"] > 0 and s["threads"] >= 1


def test_growth_warning_names_what_ran(monkeypatch, caplog):
    monkeypatch.setattr(mm, "rss_mb", lambda: 1800.0)
    mm.activity.begin("POST /api/reports/:id/completions")   # still streaming
    mm.activity.begin("GET /api/files/:id")
    mm.activity.end("GET /api/files/:id")
    mm.activity.note("job report_:id")
    with caplog.at_level(logging.INFO, logger=mm.logger.name):
        assert mm.check(previous_rss=1000.0, warn_mb=500.0, debug=False) == 1800.0
    warning = next(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "grew 800 MB" in warning
    started, running = warning.split("still running:")
    assert "GET /api/files/:id x1" in started and "job report_:id x1" in started
    assert "POST /api/reports/:id/completions x1" in running and "/api/files" not in running


@pytest.mark.parametrize("previous", [None, 1400.0, 2500.0])
def test_no_warning_without_sharp_growth(monkeypatch, caplog, previous):
    monkeypatch.setattr(mm, "rss_mb", lambda: 1800.0)
    with caplog.at_level(logging.INFO, logger=mm.logger.name):
        mm.check(previous_rss=previous, warn_mb=500.0, debug=False)
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "worker_memory" in caplog.records[0].getMessage()


def test_activity_is_per_window_and_bounded():
    for i in range(mm._MAX_ACTIVITY_KEYS * 3):
        mm.activity.note(f"GET /odd/{i}x")
    assert len(mm.activity._started) == mm._MAX_ACTIVITY_KEYS
    assert mm.activity.drain()["started"]
    assert mm.activity.drain() == {"started": [], "running": []}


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
