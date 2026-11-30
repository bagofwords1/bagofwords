"""Profile-granted data tools must survive the registry's mode filter."""

import pytest

from app.ai.registry import ToolRegistry
from app.ai.sub_agent_profiles import PROFILES, allowed_tools


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES.keys())
def test_subagent_catalog_preserves_profile_data_access(profile):
    registry = ToolRegistry()
    granted = allowed_tools(profile)
    catalog = {
        tool["name"]
        for plan_type in ("action", "research")
        for tool in registry.get_catalog_for_plan_type(plan_type, mode="subagent")
    }
    effective = catalog & granted

    assert {"create_data", "write_csv"} <= effective
    assert "create_artifact" not in effective
    assert "delegate" not in effective
