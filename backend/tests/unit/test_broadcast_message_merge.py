"""Revising a broadcast's message: parts not passed stay, and a template and
an ai_prompt that can't work together (no {{ai}} slot) don't both survive."""
import pytest

from app.ai.tools.implementations.create_broadcast import merge_message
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
