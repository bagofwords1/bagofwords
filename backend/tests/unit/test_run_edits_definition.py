"""What makes a /run body an edit of the saved definition.

The route (plain Run vs the editor's save-run, protected viewer run) and the
service's protected-entity guard must agree, and both must follow what the
run actually applies: a field carrying a value. Null fields are skipped and
`slug` is never written by a run, so such bodies are plain Runs.
"""
import pytest

from app.schemas.entity_schema import EntityRunPayload
from app.services.entity_service import run_edits_definition


@pytest.mark.parametrize("body", [
    {}, {"params": {"year": 2020}}, {"force_refresh": True},
    {"title": None}, {"code": None}, {"view": None}, {"status": None}, {"description": None}, {"type": None},
    {"slug": "not-applied-by-run"},
])
def test_bodies_that_apply_nothing_are_not_edits(body):
    assert run_edits_definition(EntityRunPayload(**body)) is False


@pytest.mark.parametrize("body", [
    {"title": "New"}, {"code": "x = 1"}, {"description": ""}, {"status": "published"}, {"type": "model"},
    {"title": None, "code": "x = 1"},
])
def test_a_field_with_a_value_is_an_edit(body):
    assert run_edits_definition(EntityRunPayload(**body)) is True


def test_no_payload_is_not_an_edit():
    assert run_edits_definition(None) is False
