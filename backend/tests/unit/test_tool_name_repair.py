"""A mangled tool name runs as the one tool it clearly means — never a guess.

Open-weight models behind OpenAI-compatible servers sometimes send a tool name
that is miscased, namespaced (``functions.x``), quoted, tagged or followed by
chat-template tokens. Contract: when exactly one offered tool matches once that
noise is removed, that tool is the answer; when several match, or the name is
merely similar (a typo), nothing is picked and the closest names are offered
instead. Only offered names are ever returned.
"""
import pytest

from app.ai.agents.planner.tool_name_repair import closest_tool_names, resolve_tool_name

OFFERED = [
    "create_data", "inspect_data", "describe_tables", "create_artifact", "edit_artifact",
    "read_query", "search_instructions", "create_memory", "mcp__Outlook__flag_email",
]


@pytest.mark.parametrize("sent,meant", [
    ("Create_Data", "create_data"),
    ("CREATE_DATA", "create_data"),
    ("createData", "create_data"),
    ("create-data", "create_data"),
    ("functions.create_data", "create_data"),
    ("default_api:inspect_data", "inspect_data"),
    ("tools/read_query", "read_query"),
    ("  `describe_tables`  ", "describe_tables"),
    ('"create_artifact"', "create_artifact"),
    ("create_artifact()", "create_artifact"),
    ("create_data<|channel|>commentary", "create_data"),
    ("<|start|>assistant<|channel|>commentary to=functions.inspect_data", "inspect_data"),
    ("functions.edit_artifact<|constrain|>json", "edit_artifact"),
    ("<tool_call>search_instructions</tool_call>", "search_instructions"),
    ("mcp__outlook__flag_email", "mcp__Outlook__flag_email"),
])
def test_noise_around_one_offered_name_resolves_to_it(sent, meant):
    result = resolve_tool_name(sent, OFFERED)
    assert result.name == meant
    assert result.repaired is (sent != meant)


def test_an_exact_name_is_returned_unchanged():
    result = resolve_tool_name("create_data", OFFERED)
    assert result.name == "create_data" and result.repaired is False


@pytest.mark.parametrize("sent", ["create_dat", "creat_data", "make_data", "data", "run_sql", ""])
def test_a_typo_or_another_name_is_never_guessed(sent):
    assert resolve_tool_name(sent, OFFERED).name is None


def test_several_matching_tools_are_listed_not_picked():
    offered = ["search_memory", "searchMemory", "read_query"]
    result = resolve_tool_name("SEARCH_MEMORY", offered)
    assert result.name is None
    assert sorted(result.candidates) == ["searchMemory", "search_memory"]


def test_a_tool_that_is_not_offered_is_never_a_target():
    # web_fetch is switched off for this run, so it is not in the offered list.
    assert resolve_tool_name("functions.web_fetch", OFFERED).name is None
    assert "web_fetch" not in closest_tool_names("functions.web_fetch", OFFERED)


def test_closest_names_point_at_the_intended_tool():
    assert closest_tool_names("create_dat", OFFERED)[0] == "create_data"
    assert closest_tool_names("functions.inspect_dta", OFFERED)[0] == "inspect_data"
    assert set(closest_tool_names("describe_table", OFFERED)) <= set(OFFERED)
    assert closest_tool_names("zzz_unrelated", OFFERED) == []
