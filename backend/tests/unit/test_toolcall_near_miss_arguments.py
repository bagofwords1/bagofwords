"""Near-miss tool arguments are fixed against the schema; wrong ones still fail.

Rejected calls mined from planner requests of Gemma 4, gpt-oss and Nemotron
runs: ``visualization_type: "bar"``, ``edit_artifact.edits`` sent as the JSON
text of the list, ``ruled_out``/``caveats`` sent as a bullet string, clarify
questions keyed ``question`` with ``allow_other: "true"``, finish_subtask
findings keyed ``evidence_id`` and evidence keyed ``type``. Each cost a
validation error and a retry, often with the same shape again.

Contract: a value whose meaning the schema leaves no doubt about validates
against the tool's real input model after ``coerce_arguments_to_schema`` (and
the model's own aliases); a value that is genuinely wrong — an unknown choice,
an ambiguous abbreviation, text that is not the expected container — is left
as sent and still fails validation. Arguments that already satisfy the schema
are never rewritten, whatever provider sent them and whatever they look like.
"""
import pytest
from pydantic import ValidationError

from app.ai.llm.toolcall_args import UNPARSABLE_KEY, coerce_arguments_to_schema
from app.ai.tools.schemas.clarify import ClarifyInput
from app.ai.tools.schemas.create_data import CreateDataInput
from app.ai.tools.schemas.edit_artifact import EditArtifactInput
from app.ai.tools.schemas.search_agents import SearchAgentsInput
from app.ai.tools.schemas.sub_agents import FinishSubtaskInput

DS = "26a3717c-f545-4160-b831-80fe76d57b0f"
VIZ = ["68ef9e59-f924-457f-a6b1-c2ec6f61362f", "0a013fc0-2063-4e12-b3e2-b46e7c6ea186"]


def _validate(model, args):
    fixed, _ = coerce_arguments_to_schema(args, model.model_json_schema())
    return model(**fixed)


def _create_data(**extra):
    return {"title": "Revenue by country", "interpreted_prompt": "Sum Invoice.Total by country.",
            "tables_by_source": [{"data_source_id": DS, "tables": ["Invoice"]}], **extra}


@pytest.mark.parametrize("sent, meant", [
    ("bar", "bar_chart"), ("line", "line_chart"), ("Pie", "pie_chart"), ("scatter", "scatter_plot"),
    ("Bar Chart", "bar_chart"), ("metric-card", "metric_card"), ("TABLE", "table"),
])
def test_abbreviated_or_miscased_choice_names_its_one_value(sent, meant):
    assert _validate(CreateDataInput, _create_data(visualization_type=sent)).visualization_type == meant


@pytest.mark.parametrize("sent", ["chart", "bars", "histogram", "", "bar_chart_x"])
def test_choice_that_names_no_single_value_still_fails(sent):
    args = _create_data(visualization_type=sent)
    fixed, paths = coerce_arguments_to_schema(args, CreateDataInput.model_json_schema())
    assert fixed == args and paths == []
    with pytest.raises(ValidationError):
        CreateDataInput(**fixed)


@pytest.mark.parametrize("edits_text", [
    '[{"find": "setTheme(\'slate\');", "replace": "setTheme(\'ink\');"}]',
    "  [{'find': 'a', 'replace': 'b'}, {'find': 'c', 'replace': ''}]  ",
])
def test_list_sent_as_its_text_becomes_the_list(edits_text):
    args = {"artifact_id": "97e12c66", "edits": edits_text, "visualization_ids": str(VIZ)}
    parsed = _validate(EditArtifactInput, args)
    assert parsed.edits and all(op.find for op in parsed.edits)
    assert parsed.visualization_ids == VIZ


@pytest.mark.parametrize("edits_text", ['[{"find": "a", "replace": "b"', "find a, replace with b", "{}"])
def test_text_that_is_not_the_list_still_fails(edits_text):
    args = {"artifact_id": "97e12c66", "edits": edits_text}
    fixed, paths = coerce_arguments_to_schema(args, EditArtifactInput.model_json_schema())
    assert fixed == args and paths == []
    with pytest.raises(ValidationError):
        EditArtifactInput(**fixed)


def test_string_lists_sent_as_bullets_or_one_line_become_lists():
    args = {
        "outcome": "refuted", "confidence": 0.95,
        "summary": "The payment-provider incident hypothesis does not explain the drop.",
        "ruled_out": "- Adyen and Stripe: zero incidents.\n- PayFlow apac/emea: zero incidents.\n",
        "caveats": "Data covers only BillingCountry='USA' invoices, 2024 and 2025.",
    }
    parsed = _validate(FinishSubtaskInput, args)
    assert parsed.ruled_out == ["Adyen and Stripe: zero incidents.", "PayFlow apac/emea: zero incidents."]
    assert parsed.caveats == ["Data covers only BillingCountry='USA' invoices, 2024 and 2025."]


@pytest.mark.parametrize("sent, meant", [
    ('["Sales orders", "refunds"]', ["Sales orders", "refunds"]),
    ("Marketing campaigns", ["Marketing campaigns"]),
    ("[0-9]+_id", ["[0-9]+_id"]),
])
def test_string_list_takes_its_text_or_one_plain_string(sent, meant):
    assert _validate(SearchAgentsInput, {"query": sent}).query == meant


@pytest.mark.parametrize("sent", [
    '{"terms": "refunds"}',   # another container
    '["Sales orders", "ref',  # a cut-off list
    '["Sales orders", 7]',    # a list with an item of the wrong type
    7,
])
def test_wrong_shape_for_a_string_list_still_fails(sent):
    with pytest.raises(ValidationError):
        _validate(SearchAgentsInput, {"query": sent})


def test_finish_subtask_records_with_guessed_keys_validate():
    # Real shape from a Gemma 4 sub-agent (ids shortened).
    args = {
        "outcome": "supported", "confidence": 0.9,
        "summary": "The order drop correlates with the checkout-service v5.2.0 deploy on 2026-09-14.",
        "findings": [{"claim": "Deploy on 09-14 precedes the decline.", "evidence_id": "bce88cc1",
                      "magnitude": "~840 -> 722 orders/day"}],
        "evidence": [{"id": "bce88cc1", "type": "visualization"}, {"id": "e927d9cf", "kind": "note"}],
    }
    parsed = _validate(FinishSubtaskInput, args)
    assert parsed.findings[0].evidence_ref == "bce88cc1"
    assert [(e.kind, e.id) for e in parsed.evidence] == [("viz", "bce88cc1"), ("note", "e927d9cf")]


def test_finding_without_a_claim_still_fails():
    args = {"outcome": "refuted", "confidence": 1,
            "summary": "Payment provider incidents did not cause the drops.",
            "findings": [{"evidence_id": "0cd57f2b", "magnitude": "1 incident"}]}
    with pytest.raises(ValidationError):
        _validate(FinishSubtaskInput, args)


def test_clarify_question_keyed_question_with_text_boolean_validates():
    # Real shape from Gemma 4 on "how many active customers do we have?".
    args = {"questions": [{"allow_other": "true", "question": 'Which definition of "active customer"?',
                           "options": ["Purchased in the last 30 days", "Any invoice on record"]}]}
    q = _validate(ClarifyInput, args).questions[0]
    assert q.text == 'Which definition of "active customer"?' and q.allow_other is True and len(q.options) == 2


@pytest.mark.parametrize("sent", ["yes", "maybe", "1"])
def test_boolean_text_other_than_true_false_is_not_rewritten(sent):
    args = {"questions": [{"text": "Which?", "allow_other": sent}]}
    fixed, paths = coerce_arguments_to_schema(args, ClarifyInput.model_json_schema())
    assert fixed == args and paths == []


def test_valid_arguments_are_returned_untouched():
    args = _create_data(visualization_type="bar_chart")
    fixed, paths = coerce_arguments_to_schema(args, CreateDataInput.model_json_schema())
    assert fixed is args and paths == []


# Schemas the near-miss rules only partly read: a fixed choice OR any value a
# pattern allows (common in MCP tool schemas), a list OR a bullet-style text.
OPEN_SCHEMAS = {
    "type": "object",
    "properties": {
        "chart": {"anyOf": [{"enum": ["bar_chart", "line_chart"]}, {"pattern": "^[a-z]+$"}]},
        "steps": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"pattern": "^- "}]},
        "notes": {"type": "string"},
    },
}


@pytest.mark.parametrize("args", [
    {"chart": "bar", "notes": "- revenue by month\n- top 10 genres"},
    {"chart": "line_chart", "steps": ["- load\n- chart"], "notes": "[1, 2]"},
    {"chart": "pie", "steps": "- load\n- chart"},
])
def test_arguments_that_satisfy_the_schema_are_never_rewritten(args):
    fixed, paths = coerce_arguments_to_schema(args, OPEN_SCHEMAS)
    assert fixed is args and paths == []


def test_free_text_fields_are_never_parsed():
    # A string field keeps text that looks like a list or a choice.
    args = _create_data(title="[Q1, Q2]", interpreted_prompt="bar")
    fixed, _ = coerce_arguments_to_schema(args, CreateDataInput.model_json_schema())
    assert fixed["title"] == "[Q1, Q2]" and fixed["interpreted_prompt"] == "bar"


def test_unparsable_marker_and_missing_schema_pass_through():
    marker = {UNPARSABLE_KEY: True, "_raw": "{", "_error": "x"}
    assert coerce_arguments_to_schema(marker, CreateDataInput.model_json_schema()) == (marker, [])
    assert coerce_arguments_to_schema({"edits": "[]"}, None) == ({"edits": "[]"}, [])
