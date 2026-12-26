"""BOW_PLANNER=v2 no longer selects a planner; it must not be ignored silently.

The v2 planner was removed. A process that still sets the variable gets one
warning when the planner package loads, and PlannerV3 either way.
"""
import importlib
import logging

import pytest

import app.ai.agents.planner as planner_pkg


def _reload(monkeypatch, caplog, value):
    if value is None:
        monkeypatch.delenv("BOW_PLANNER", raising=False)
    else:
        monkeypatch.setenv("BOW_PLANNER", value)
    with caplog.at_level(logging.WARNING, logger=planner_pkg.__name__):
        importlib.reload(planner_pkg)
    return [r for r in caplog.records if "BOW_PLANNER" in r.getMessage()]


@pytest.mark.parametrize("value", ["v2", "V2", " 2 "])
def test_asking_for_the_removed_planner_warns_once_and_still_gives_v3(monkeypatch, caplog, value):
    warnings = _reload(monkeypatch, caplog, value)
    assert len(warnings) == 1
    assert warnings[0].levelno == logging.WARNING
    assert planner_pkg.PlannerV3.__name__ == "PlannerV3"


@pytest.mark.parametrize("value", [None, "", "v3", "3"])
def test_the_default_and_v3_do_not_warn(monkeypatch, caplog, value):
    assert _reload(monkeypatch, caplog, value) == []
