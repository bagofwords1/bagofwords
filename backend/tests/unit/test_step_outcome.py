"""What a finished tool call returned (ok / empty / error), and what a run's
outcome is. Contract: a call whose result says it failed is an error whatever
its status says; a record whose own field reads "failed" is data, not a
failure; zero rows is empty; an unfinished call has no outcome yet."""
import pytest

from app.services.diagnosis.rollup import run_outcome
from app.services.step_outcome import classify, pick_owner, returned_rows


@pytest.mark.parametrize("status", [None, "", "in_progress", "background", "pending", "queued"])
def test_unfinished_calls_have_no_outcome(status):
    assert classify(status, None, {"isError": True}) is None


@pytest.mark.parametrize("status", ["error", "stopped", "interrupted", "sigkill", "ERROR"])
def test_failed_statuses_are_errors_whatever_the_result(status):
    assert classify(status, False, {"rows": [1, 2, 3]}) == "error"


@pytest.mark.parametrize("result", [
    {"preview": {"status": "error", "code": "GATEWAY_TIMEOUT", "message": "timed out"}},
    {"result": {"isError": True, "content": [{"type": "text", "text": "nope"}]}},
    {"content": {"state": "FAILED", "reason": "quota"}},
    {"response": {"body": {"ok": False}}},
    {"data": {"error": {"message": "permission denied", "code": 403}}},
    {"success": False, "errors": ["Binder Error: column x not found"]},
    {"errors": ["syntax error near FROM"]},
    {"is_error": True},
    {"output": {"result_status": "Failure"}},
])
def test_a_success_whose_result_says_it_failed_is_an_error(result):
    assert classify("success", True, result) == "error"


def test_success_false_or_an_error_message_is_an_error():
    assert classify("success", False, {"rows": [1]}) == "error"
    assert classify("completed", True, None, error_message="connection reset") == "error"


@pytest.mark.parametrize("result", [
    {"errors": [], "error": None, "rows": [{"a": 1}]},
    {"error": "   ", "row_count": 4},
    {"records": [{"order_id": "O-7", "status": "failed"}], "row_count": 1},
    # One record shaped like a remote payload, not an envelope: a field of the data.
    {"preview": {"ticket_id": "T-9", "status": "error", "amount": 12.5}},
    {"message": "saved"},
    None,
    "plain text answer",
])
def test_records_and_quiet_results_are_not_errors(result):
    assert classify("success", True, result) == "ok"


@pytest.mark.parametrize("result", [
    {"row_count": 0},
    {"records": []},
    {"data": {"rows": []}},
    {"preview": {"total": 0, "items": []}},
    [],
])
def test_zero_rows_is_empty(result):
    assert classify("success", True, result) == "empty"


def test_rows_are_ok_wherever_the_tool_puts_them():
    assert classify("success", True, {"data": {"rows": [[1], [2]]}}) == "ok"
    assert classify("success", True, {"preview": {"rowCount": 3}}) == "ok"


def test_multi_read_fails_only_when_every_read_failed():
    all_failed = {"results": [{"success": False, "errors": ["a"]}, {"success": False, "error": "b"}]}
    one_worked = {"results": [{"success": True, "rows": [1]}, {"success": False, "error": "b"}]}
    assert classify("success", True, all_failed) == "error"
    assert classify("success", True, one_worked) == "ok"


@pytest.mark.parametrize("owners,attached,expected", [
    (["a"], [], ["a"]),
    (["a", "b"], ["b"], ["b"]),
    (["a", "b"], ["a", "b"], []),
    (["a", "b"], [], []),
    (["a", "b"], ["z"], []),
    ([], ["a"], []),
])
def test_a_failed_call_is_put_on_one_agent_only_when_unambiguous(owners, attached, expected):
    assert pick_owner(owners, attached) == expected


@pytest.mark.parametrize("verdict", ["answered", "partial", "unanswered"])
def test_the_judges_verdict_decides_the_run_when_given(verdict):
    judge = {"response": {"score": 2, "answered": verdict}}
    assert run_outcome("success", judge, 3) == (verdict, "judge")
    assert run_outcome("error", judge, 0) == (verdict, "judge")


@pytest.mark.parametrize("judge", [None, {}, {"response": {"score": 4}}, {"response": {"answered": "maybe"}}, "x"])
def test_without_a_verdict_the_rules_decide(judge):
    # The count is of failed/empty steps that no later step made up for.
    assert run_outcome("success", judge, 0) == ("answered", "rules")
    assert run_outcome("completed", judge, 2) == ("partial", "rules")
    assert run_outcome("error", judge, 0) == ("unanswered", "rules")
    assert run_outcome("stopped", judge, 1) == ("unanswered", "rules")


@pytest.mark.parametrize("status", [None, "", "in_progress"])
def test_a_running_run_has_no_outcome(status):
    assert run_outcome(status, None, 4) == (None, None)


@pytest.mark.parametrize("outcome,result,expected", [
    ("ok", {"row_count": 7}, 7),
    ("ok", {"data": {"rows": [[1], [2]]}}, 2),
    ("empty", {"records": []}, 0),
    ("ok", {"message": "saved"}, None),
    ("error", {"rows": [[1]]}, None),
    (None, {"rows": [[1]]}, None),
])
def test_returned_rows(outcome, result, expected):
    assert returned_rows(outcome, result) == expected


@pytest.mark.parametrize("result,expected", [
    # A tool that ran several reads: rows are the reads' rows, not the reads.
    ({"success": True, "results": [{"success": True, "data": {"rows": []}}, {"success": True, "rows": []}]}, "empty"),
    ({"success": True, "results": [{"success": True, "rows": []}, {"success": True, "rows": [[1]]}]}, "ok"),
    # Records are rows, even when they are dicts.
    ({"records": [{"id": 1}, {"id": 2}]}, "ok"),
])
def test_multi_read_rows_are_summed(result, expected):
    assert classify("success", True, result) == expected


@pytest.mark.parametrize("result", [
    {"rows": [[1], [2]], "errors": ["column x truncated"]},
    {"data": {"rows": [[1]]}, "error": "partial page"},
])
def test_an_error_note_beside_returned_data_is_not_a_failure(result):
    assert classify("success", True, result) == "ok"


@pytest.mark.parametrize("preview,expected", [
    ('{"status": "error", "code": "GATEWAY_TIMEOUT"}', "error"),
    ('  {"isError": true, "content": []}', "error"),
    ('{"status":"failed","message":"' + "x" * 50 + '… [truncated, 9000 total chars]', "error"),
    ('{"records": []}', "empty"),
    ('[]', "empty"),
    ('{"order_id": "O-1", "status": "error"}', "ok"),
    ('{"records": [{"id": 1}]}', "ok"),
    ("Order O-1 is shipped. status: error codes are listed in the manual.", "ok"),
])
def test_a_body_stored_as_text_is_read_like_any_other(preview, expected):
    assert classify("success", True, {"preview": preview}) == expected
