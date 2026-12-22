"""create_broadcast step references (app/ai/tools/implementations/_broadcast_steps.py).

Customer trace: create_data returned step f05a21bf-…, the model passed a
made-up d3f36366-… as recipients_step_id three times and got a bare
"Step … not found" each time.
"""
from datetime import datetime

import pytest

from app.ai.tools.implementations._broadcast_steps import (
    ReportTable, StepRefError, describe_tables, resolve_all, resolve_ref,
)

REPORT = ReportTable(
    step_id="aaaa1111-0000-0000-0000-000000000001", title="דוח פוטנציאל מפוספס לפי לקוח",
    query_id="qqqq1111-0000-0000-0000-000000000001",
    visualization_ids=["vvvv1111-0000-0000-0000-000000000001"],
    columns=["סוכן", "מספר לקוח", "פוטנציאל מפוספס"], row_count=4720,
    created_at=datetime(2026, 12, 22, 10, 50),
)
RECIPIENTS = ReportTable(
    step_id="f05a21bf-a3ac-4a10-9f81-bc03d2b6350b", title="נמעני Broadcast",
    query_id="4e24603e-1679-42ff-9ed4-19088323c7eb",
    visualization_ids=["7049caef-dea0-470e-9137-fac01f2f1cc4"],
    other_step_ids=["0ld57ep0-0000-0000-0000-000000000000"],
    columns=["Email", "סוכן", "rows_count"], row_count=87,
    created_at=datetime(2026, 12, 22, 11, 22),
)
TABLES = [REPORT, RECIPIENTS]


def _resolve(**kw):
    base = dict(recipients_step_id=None, key_column="Email", personal=True, detail_step_ids=[], shared_step_ids=[])
    base.update(kw)
    return resolve_all(TABLES, **base)


def test_omitted_recipients_uses_newest_table_with_key_column():
    rec, _, _, notes = _resolve()
    assert rec == RECIPIENTS.step_id
    assert notes


def test_newest_table_without_key_column_is_skipped():
    newer = ReportTable(step_id="bbbb", title="later chart", columns=["x"], created_at=datetime(2026, 12, 23))
    rec, *_ = resolve_all([*TABLES, newer], recipients_step_id=None, key_column="email", personal=True,
                          detail_step_ids=[], shared_step_ids=[])
    assert rec == RECIPIENTS.step_id


@pytest.mark.parametrize("ref", [
    RECIPIENTS.step_id,
    RECIPIENTS.step_id.upper(),
    RECIPIENTS.query_id,
    RECIPIENTS.visualization_ids[0],
    "7049caef",            # the 8-char id the model sees in citations
    "{f05a21bf}",
])
def test_ids_of_the_table_resolve_to_its_step(ref):
    assert resolve_ref(ref, TABLES) == RECIPIENTS.step_id


def test_an_earlier_version_of_the_step_is_kept():
    assert resolve_ref(RECIPIENTS.other_step_ids[0], TABLES) == RECIPIENTS.other_step_ids[0]


def test_ambiguous_or_short_prefix_does_not_resolve():
    assert resolve_ref("f05a2", TABLES) is None          # under MIN_PREFIX
    twin = ReportTable(step_id="f05a21bf-ffff", title="twin")
    assert resolve_ref("f05a21bf", [*TABLES, twin]) is None


def test_made_up_id_fails_with_the_tables_listed():
    with pytest.raises(StepRefError) as e:
        _resolve(recipients_step_id="d3f36366-07ca-421d-b685-97db11624bf0")
    msg = str(e.value)
    assert "d3f36366" in msg
    assert RECIPIENTS.step_id in msg and REPORT.step_id in msg
    assert "87 rows" in msg
    assert msg.index(RECIPIENTS.step_id) < msg.index(REPORT.step_id)   # newest first
    assert "[no 'Email' column]" in msg


def test_bad_detail_step_fails_too():
    with pytest.raises(StepRefError):
        _resolve(detail_step_ids=["nope-nope-nope"])


def test_detail_and_shared_refs_resolve():
    rec, details, shared, _ = _resolve(detail_step_ids=[REPORT.visualization_ids[0]], shared_step_ids=["qqqq1111"])
    assert details == [REPORT.step_id] and shared == [REPORT.step_id]


def test_same_message_broadcast_needs_no_step():
    rec, *_ = _resolve(personal=False)
    assert rec is None


def test_no_table_with_key_column():
    with pytest.raises(StepRefError, match="No table in this conversation has a 'phone' column"):
        _resolve(key_column="phone")


def test_describe_with_no_tables():
    assert "run create_data first" in describe_tables([])
