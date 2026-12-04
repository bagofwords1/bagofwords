"""compute_schema_diff: the structured before/after diff a schema-change
notification carries.

The contract is "an admin can tell exactly what changed": which tables were
added or removed, and, for a table that stayed, which columns were added or
removed and which changed type. The lists are bounded so a huge catalog can't
bloat the notification row, and ``truncated`` says when that happened.
"""
import pytest

from app.services.schema_diff import compute_schema_diff, MAX_TABLES, MAX_COLUMNS


def cols(*pairs):
    return [{"name": n, "dtype": t} for n, t in pairs]


def test_no_change_is_empty():
    pre = {"orders": cols(("id", "int"), ("total", "numeric"))}
    # Column order is not a change.
    post = {"orders": cols(("total", "numeric"), ("id", "int"))}
    diff = compute_schema_diff(pre, post)
    assert diff["total"] == 0
    assert diff["added_tables"] == [] and diff["removed_tables"] == [] and diff["changed"] == []
    assert diff["truncated"] is False


@pytest.mark.parametrize("added,removed", [(["refunds"], []), ([], ["legacy"]), (["a", "b"], ["c"])])
def test_added_and_removed_tables(added, removed):
    pre = {"keep": cols(("id", "int")), **{t: cols(("id", "int")) for t in removed}}
    post = {"keep": cols(("id", "int")), **{t: cols(("id", "int")) for t in added}}
    diff = compute_schema_diff(pre, post)
    assert diff["added_tables"] == sorted(added)
    assert diff["removed_tables"] == sorted(removed)
    assert diff["changed"] == []
    assert diff["total"] == len(added) + len(removed)


def test_column_added_removed_and_type_change_on_a_kept_table():
    pre = {"orders": cols(("id", "int"), ("coupon", "text"), ("region", "varchar"))}
    post = {"orders": cols(("id", "int"), ("discount", "numeric"), ("region", "text"))}
    diff = compute_schema_diff(pre, post)
    assert diff["total"] == 1
    [ch] = diff["changed"]
    assert ch["table"] == "orders"
    assert ch["added_cols"] == [{"name": "discount", "type": "numeric"}]
    assert ch["removed_cols"] == ["coupon"]
    assert ch["type_changes"] == [{"col": "region", "from": "varchar", "to": "text"}]


def test_accepts_column_shapes_seen_in_the_catalog():
    # Columns may come as dicts keyed "dtype" or "type", or as bare names.
    pre = {"t": [{"name": "a", "type": "int"}, "b"]}
    post = {"t": [{"name": "a", "dtype": "bigint"}, "b", "c"]}
    [ch] = compute_schema_diff(pre, post)["changed"]
    assert ch["type_changes"] == [{"col": "a", "from": "int", "to": "bigint"}]
    assert [c["name"] for c in ch["added_cols"]] == ["c"]


def test_tolerates_missing_column_lists():
    diff = compute_schema_diff({"t": None}, {"t": cols(("id", "int"))})
    assert diff["total"] == 1
    assert diff["changed"][0]["added_cols"] == [{"name": "id", "type": "int"}]


def test_large_diffs_are_bounded_and_flagged():
    n = MAX_TABLES + 7
    pre = {"wide": cols(*[(f"c{i}", "int") for i in range(MAX_COLUMNS + 5)])}
    post = {f"t{i:03d}": cols(("id", "int")) for i in range(n)}
    post["wide"] = []
    diff = compute_schema_diff(pre, post)
    # The real count survives truncation — the UI says "and N more".
    assert diff["total"] == n + 1
    assert len(diff["added_tables"]) == MAX_TABLES
    assert len(diff["changed"][0]["removed_cols"]) == MAX_COLUMNS
    assert diff["truncated"] is True


def test_new_inactive_tables_are_reported_separately():
    pre = {"orders": cols(("id", "int"))}
    post = {"orders": cols(("id", "int"), ("x", "int"))}
    diff = compute_schema_diff(pre, post, new_inactive_tables=["audit_b", "audit_a"])
    assert diff["new_inactive_tables"] == ["audit_a", "audit_b"]
    # Not counted as an agent-visible change.
    assert diff["total"] == 1


# Rename hints: a removed table or column that most likely came back under a
# new name. Shown beside what broke, never acted on, so only clear cases count.

def test_a_table_back_under_a_new_name_is_a_likely_rename():
    pre = {"customers": cols(("id", "int"), ("name", "text"), ("country", "text"))}
    post = {"clients": cols(("id", "int"), ("name", "text"), ("country", "text"))}
    assert compute_schema_diff(pre, post)["renamed_tables"] == [{"from": "customers", "to": "clients"}]


def test_a_renamed_table_that_came_back_inactive_is_found_by_its_columns():
    pre = {"customers": cols(("id", "int"), ("name", "text"), ("country", "text"))}
    diff = compute_schema_diff(pre, {}, new_inactive_tables=["clients"],
                               new_inactive_columns={"clients": cols(("id", "int"), ("name", "text"),
                                                                     ("country", "text"))})
    assert diff["renamed_tables"] == [{"from": "customers", "to": "clients"}]


@pytest.mark.parametrize("post", [
    {"products": cols(("sku", "text"), ("price", "numeric"))},  # nothing in common
    {"a": cols(("id", "int"), ("name", "text")), "b": cols(("id", "int"), ("name", "text"))},  # a tie
])
def test_no_rename_guess_without_one_clear_candidate(post):
    pre = {"customers": cols(("id", "int"), ("name", "text"))}
    assert compute_schema_diff(pre, post)["renamed_tables"] == []


def test_one_column_gone_and_one_new_of_the_same_type_is_a_likely_rename():
    pre = {"orders": cols(("id", "int"), ("amount", "real"))}
    (change,) = compute_schema_diff(pre, {"orders": cols(("id", "int"), ("amount_usd", "real"))})["changed"]
    assert change["renamed_cols"] == [{"from": "amount", "to": "amount_usd"}]


@pytest.mark.parametrize("post", [
    cols(("id", "int"), ("amount_usd", "text")),  # the type differs
    cols(("id", "int"), ("a", "real"), ("b", "real")),  # two candidates
])
def test_no_column_rename_guess_unless_clear_cut(post):
    (change,) = compute_schema_diff({"orders": cols(("id", "int"), ("amount", "real"))}, {"orders": post})["changed"]
    assert "renamed_cols" not in change


def test_an_uncapped_diff_keeps_every_removed_column_and_table():
    """What is matched against the dashboards: a dashboard reading the 31st
    removed column, or the 51st removed table, must still be found."""
    pre = {"wide": cols(*[(f"c{i}", "int") for i in range(MAX_COLUMNS + 5)]),
           **{f"t{i}": cols(("id", "int")) for i in range(MAX_TABLES + 5)}}
    post = {"wide": cols(("c0", "int"))}
    full = compute_schema_diff(pre, post, capped=False)
    assert len(full["changed"][0]["removed_cols"]) == MAX_COLUMNS + 4
    assert len(full["removed_tables"]) == MAX_TABLES + 5
    assert full["truncated"] is False
    shown = compute_schema_diff(pre, post)
    assert len(shown["changed"][0]["removed_cols"]) == MAX_COLUMNS and shown["truncated"] is True
