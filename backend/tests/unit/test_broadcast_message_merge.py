"""Revising a broadcast's message: parts not passed stay, and a template and
an ai_prompt that can't work together (no {{ai}} slot) don't both survive."""
import pytest

from app.ai.tools.implementations.create_broadcast import merge_message, message_problem
from app.ai.tools.schemas.broadcast import CreateBroadcastInput

FIXED = {"subject": "S", "template": "Hi {{name}}", "ai_prompt": None}
MIXED = {"subject": "S", "template": "Hi {{name}} {{ai}}", "ai_prompt": "be short"}


@pytest.mark.parametrize("current, passed, expected", [
    (MIXED, {}, MIXED),
    (MIXED, {"ai_prompt": "be warm"}, {**MIXED, "ai_prompt": "be warm"}),
    (MIXED, {"template": "Hello {{ai}}"}, {**MIXED, "template": "Hello {{ai}}"}),
    (MIXED, {"template": "Hello"}, {**MIXED, "template": "Hello", "ai_prompt": None}),
    (FIXED, {"ai_prompt": "be warm"}, {**FIXED, "template": "", "ai_prompt": "be warm"}),
    (MIXED, {"template": ""}, {**MIXED, "template": ""}),
])
def test_a_revision_changes_only_the_parts_it_passes(current, passed, expected):
    assert merge_message(current, CreateBroadcastInput(title="T", broadcast_id="b", **passed)) == expected


@pytest.mark.parametrize("message, columns, named", [
    ({"template": "Hi {{name}}, {{Quota}}"}, ["quota"], []),
    ({"template": "שלום {{יעד}}"}, ["יעד"], []),
    ({"template": "Hi {{first_name}}"}, [], []),
    ({"template": "New: {{ai}}", "ai_prompt": "list them"}, ["quota"], []),
    ({"template": "", "ai_prompt": "write it"}, ["quota"], []),
    ({"template": "{{rows}} {{quota}}"}, ["quota"], ["{{rows}}"]),
    ({"template": "Hi", "subject": "{{חסר}}"}, ["quota"], ["{{חסר}}"]),
    ({"template": "Hi {{quota}}"}, [], ["{{quota}}"]),
    ({"template": "Hi", "ai_prompt": "list them"}, ["quota"], ["{{ai}}"]),
    ({"template": "{{rows}}", "ai_prompt": "list them"}, ["quota"], ["{{rows}}", "no {{ai}}"]),
    ({"template": "{{anything}}"}, None, []),
])
def test_a_message_that_would_not_come_out_as_written_is_named(message, columns, named):
    problem = message_problem(message, columns)
    assert bool(problem) == bool(named)
    assert all(n in problem for n in named)
