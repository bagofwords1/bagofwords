"""label_entity_refs names the saved query behind `load_entity("<ref>")`
with a trailing comment, and never changes what the code does."""
import ast

import pytest

from app.ai.code_execution.entity_ref_labels import label_entity_refs

ID_A = "40fc01fe-60c1-4543-b4d3-779c4c2d1cc5"
ID_B = "0b6f6a51-2c1e-4c55-9a3e-1d2f6a7b8c9d"
TITLES = {ID_A: "Code Issue And Withdraw", ID_B: "הנפקות לפי סניף"}


def _same_program(a: str, b: str) -> bool:
    return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))


@pytest.mark.parametrize("call", [
    'load_entity("{id}")',
    "load_entity('{id}')",
    'load_entity("{id}", params)',
    'load_entity("{id}", params={{"from": "2026-01-01"}})',
])
def test_a_ref_by_id_gets_the_title_beside_it(call):
    code = f"def generate_df(ds_clients, excel_files, load_entity):\n    df = {call.format(id=ID_A)}\n    return df\n"
    out = label_entity_refs(code, TITLES)
    line = out.splitlines()[1]
    assert line.endswith("# Code Issue And Withdraw")
    assert ID_A in line
    assert _same_program(code, out)


def test_every_ref_is_named_on_its_own_line_and_shared_lines_list_both():
    code = (
        "def generate_df(ds_clients, excel_files, load_entity):\n"
        f"    a = load_entity('{ID_A}')\n"
        f"    b = load_entity('{ID_B}')\n"
        f"    c = load_entity('{ID_A}').merge(load_entity('{ID_B}'))\n"
        "    return a\n"
    )
    lines = label_entity_refs(code, TITLES).splitlines()
    assert lines[1].endswith("# Code Issue And Withdraw")
    assert lines[2].endswith("# הנפקות לפי סניף")
    assert "Code Issue And Withdraw" in lines[3] and "הנפקות לפי סניף" in lines[3]


def test_a_multiline_call_is_named_where_it_closes():
    code = (
        "def generate_df(ds_clients, excel_files, load_entity):\n"
        "    df = load_entity(\n"
        f"        '{ID_A}',\n"
        "        params={'x': 1},\n"
        "    )\n"
        "    return df\n"
    )
    out = label_entity_refs(code, TITLES)
    assert out.splitlines()[4].endswith("# Code Issue And Withdraw")
    assert _same_program(code, out)


@pytest.mark.parametrize("code", [
    # Already readable: loaded by its title.
    "x = load_entity('Code Issue And Withdraw')\n",
    # A line that already has a comment is left as the author wrote it.
    f"x = load_entity('{ID_A}')  # the issuances\n",
    # Not resolved by the caller (no title known): nothing to reveal.
    "x = load_entity('ffffffff-0000-0000-0000-000000000000')\n",
    # A variable, not a literal.
    "ref = 'a'\nx = load_entity(ref)\n",
    # Inside a string, not a call.
    f"s = \"load_entity('{ID_A}')\"\n",
    # Not valid Python: returned as is.
    f"x = load_entity('{ID_A}'\n",
])
def test_left_unchanged(code):
    assert label_entity_refs(code, TITLES) == code


def test_a_line_that_continues_into_a_string_is_not_touched():
    # The call ends on a line whose end is inside a triple-quoted string:
    # appending there would change the string.
    code = f"x = (load_entity('{ID_A}'), '''\nend''')\n"
    out = label_entity_refs(code, TITLES)
    assert out == code


def test_titles_are_flattened_and_capped():
    titles = {ID_A: "line one\nline two\t" + "x" * 200}
    out = label_entity_refs(f"x = load_entity('{ID_A}')\n", titles)
    comment = out.split("# ", 1)[1].rstrip("\n")
    assert "\n" not in comment and "\t" not in comment
    assert comment.startswith("line one line two") and len(comment) <= 80


def test_labelling_twice_changes_nothing_more():
    code = f"x = load_entity('{ID_A}')\n"
    once = label_entity_refs(code, TITLES)
    assert label_entity_refs(once, TITLES) == once


def test_crlf_line_endings_are_kept():
    code = f"x = load_entity('{ID_A}')\r\ny = 1\r\n"
    out = label_entity_refs(code, TITLES)
    assert out == f"x = load_entity('{ID_A}')  # Code Issue And Withdraw\r\ny = 1\r\n"
