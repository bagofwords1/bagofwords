"""What a notification says about a dashboard across schema changes.

The two reports of one schema change (its removals, then the background type
check) are merged into one entry. A later change replaces what an earlier one
said: the owner fixed and republished in between, and the Fix request must
not list a problem that is already gone.
"""
from app.services.dashboard_dependencies import _merge


def _entry(change, problem, status="will_fail"):
    return {"id": "d1", "title": "Sales", "change_id": change, "status": status,
            "problems": [problem], "added": {}, "added_tables": [], "can_fix": True}


AMOUNT = {"kind": "column_removed", "table": "orders", "column": "amount", "query": "q"}
CUSTOMERS = {"kind": "table_removed", "table": "customers", "column": None, "query": "q2"}
RETYPED = {"kind": "result_changed", "query": "q3", "issues": [], "retyped": []}


def test_a_later_change_replaces_what_an_earlier_one_said():
    (merged,) = _merge([_entry("c1", AMOUNT)], [_entry("c2", CUSTOMERS)])
    assert merged["problems"] == [CUSTOMERS]
    assert merged["change_id"] == "c2"


def test_an_entry_from_before_change_ids_is_replaced_too():
    old = _entry(None, AMOUNT)
    del old["change_id"]
    (merged,) = _merge([old], [_entry("c2", CUSTOMERS)])
    assert merged["problems"] == [CUSTOMERS]


def test_both_reports_of_one_change_carry_its_detection_time():
    first = {**_entry("c1", AMOUNT), "detected_at": "2026-12-03T10:00:00+00:00"}
    second = {**_entry("c1", RETYPED, status="changed"), "detected_at": "2026-12-03T10:00:00+00:00"}
    (merged,) = _merge([first], [second])
    assert merged["detected_at"] == "2026-12-03T10:00:00+00:00"
    assert merged["problems"] == [AMOUNT, RETYPED]
