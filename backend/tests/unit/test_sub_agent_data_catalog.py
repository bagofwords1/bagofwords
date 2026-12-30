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


# Granted by the profiles but not offered yet: each needs its own review of how it
# behaves in a child narrowed with delegate's agent_ids / folders.
_NOT_OFFERED = {"read_query", "run_query", "read_report", "search_reports", "search_agents"}


@pytest.mark.parametrize("profile", PROFILES.values(), ids=PROFILES.keys())
def test_every_granted_tool_reaches_the_subagent_catalog(profile):
    """A tool named in a profile must also list "subagent" in its allowed_modes;
    otherwise the grant silently does nothing."""
    registry = ToolRegistry()
    dropped = {
        name for name in allowed_tools(profile)
        if (meta := registry.get_metadata(name)) is not None
        and meta.allowed_modes is not None and "subagent" not in meta.allowed_modes
    }
    assert dropped == _NOT_OFFERED


@pytest.mark.parametrize("mode, expected", [
    ("subagent", "chat"), ("chat", "chat"), (None, "chat"),
    ("training", "training"), ("knowledge", "knowledge"),
])
def test_subagent_reads_the_chat_mode_instructions(mode, expected):
    from app.ai.tools.implementations.read_instruction import instruction_mode
    assert instruction_mode({"mode": mode}) == expected
