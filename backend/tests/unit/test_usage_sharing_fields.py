"""Which run-history fields a manager may share."""
import pytest

from app.schemas.bow_source_schema import BowMetric
from app.services.bow_source_service import DEFAULT_COLUMNS, DERIVED, RUN_FIELDS, TOOL_FIELDS
from app.services.usage_sharing import SHAREABLE_FIELDS, is_shareable

TEXT = {"runs": {"prompt", "error", "answer", "judge_reasoning", "instructions_loaded", "feedback_message",
                 "report_title"},
        "tool_calls": {"error", "output_preview", "args_preview", "code", "output"}}


@pytest.mark.parametrize("dataset", ["runs", "tool_calls"])
def test_what_was_asked_or_answered_is_never_shareable(dataset):
    for field in TEXT[dataset]:
        assert not is_shareable(dataset, ["created_at", field], [])
        assert not is_shareable(dataset, [], [BowMetric(op="count_distinct", field=field, name="n")])


@pytest.mark.parametrize("dataset,fields", [("runs", RUN_FIELDS), ("tool_calls", TOOL_FIELDS)])
def test_every_field_is_decided(dataset, fields):
    """A field added to the source has to be put on one side here."""
    every = set(fields) | DERIVED[dataset]
    assert every - SHAREABLE_FIELDS[dataset] == TEXT[dataset]


def test_unknown_datasets_and_default_rows_are_not_shareable():
    assert not is_shareable("something_new", ["created_at"], [])
    assert not is_shareable("runs", DEFAULT_COLUMNS["runs"], [])
    assert is_shareable("runs", ["day", "user_name"], [BowMetric(op="count", name="runs")])
