"""Saved code copied to a cloned agent must reach the clone's clients: every
key that names the source is respelled, and nothing else in the code moves."""
import pytest

from app.services.client_keys import rename_client_keys

KEYS = {"Sales": "Sales 2", "Sales:pg": "Sales 2:pg", "Sales:pg::fast": "Sales 2:pg::fast", "מכירות:pg": "עותק:pg"}


def _fn(body, params="ds_clients, excel_files"):
    return f"def generate_df({params}):\n    {body}\n"


@pytest.mark.parametrize("before, after", [
    ('return ds_clients["Sales:pg"].execute_query("SELECT 1")', "return ds_clients['Sales 2:pg'].execute_query(\"SELECT 1\")"),
    ("return ds_clients.get('Sales')", "return ds_clients.get('Sales 2')"),
    ('return ds_clients["Sales:pg::fast"]', "return ds_clients['Sales 2:pg::fast']"),
    ('key = "Sales:pg"; return ds_clients[key]', "key = 'Sales 2:pg'; return ds_clients[key]"),
    ('return 1 if "Sales" in ds_clients else 0', "return 1 if 'Sales 2' in ds_clients else 0"),
    # Hebrew before and inside the key: columns are bytes, not characters.
    ('x = "שלום"; return ds_clients["מכירות:pg"]', "x = \"שלום\"; return ds_clients['עותק:pg']"),
])
def test_a_key_of_the_source_is_respelled(before, after):
    assert rename_client_keys(_fn(before), KEYS) == _fn(after)


@pytest.mark.parametrize("body", [
    'return df["Sales"]',                       # a column
    'return ds_clients["Sales EU:pg"]',         # another agent
    'return ds_clients["Legal:pg"]',
    '# ds_clients["Sales:pg"]\n    return 1',   # a comment
    'return ds_clients["x"].execute_query("SELECT \'Sales:pg\'")',
    'return ds_clients[f"Sales:{name}"]',       # computed
])
def test_anything_else_is_left_as_written(body):
    assert rename_client_keys(_fn(body), KEYS) == _fn(body)


def test_the_dict_under_another_parameter_name():
    assert rename_client_keys(_fn('return clients["Sales"]', "clients, files"), KEYS) == \
        _fn("return clients['Sales 2']", "clients, files")


def test_a_name_with_quotes_stays_one_literal():
    out = rename_client_keys(_fn('return ds_clients["Sales"]'), {"Sales": "a \"b\" 'c' \\"})
    seen = {}
    exec(out, seen)
    assert seen["generate_df"]({"a \"b\" 'c' \\": 7}, None) == 7


@pytest.mark.parametrize("code", ["SELECT 1 FROM t", "", "def broken("])
def test_code_that_is_not_python_is_unchanged(code):
    assert rename_client_keys(code, KEYS) == code


@pytest.mark.parametrize("body, missed", [
    ("return ds_clients['Copy:DB'].execute_query('x')", False),
    ("k = 'Sales'\n    return ds_clients[k].execute_query('x')", True),
    ("return ds_clients[f\"Sales:{'DB'}\"].execute_query('x')", True),
    ("return [c for c in ds_clients.values()][0].execute_query('x')", False),
    ("df = ds_clients['Copy:DB'].execute_query('x')\n    return df[['Sales']]", False),
])
def test_code_that_may_still_look_for_the_old_name_is_told(body, missed):
    from app.services.client_keys import may_miss_clients
    assert may_miss_clients(f"def generate_df(ds_clients, excel_files):\n    {body}\n", ["Sales"]) is missed
