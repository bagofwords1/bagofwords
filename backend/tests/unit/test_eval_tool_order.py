"""Ordering rules: which tool sequences satisfy each mode."""
import pytest

from app.services.test_evaluation_service import tools_in_order


@pytest.mark.parametrize("called,mode,allow_extra,ok", [
    (["a", "b"], "flexible", True, True),
    (["a", "x", "b"], "flexible", True, True),
    (["b", "a"], "flexible", True, False),
    (["a"], "flexible", True, False),
    (["a", "x", "b"], "flexible", False, False),
    (["a", "a", "b"], "flexible", False, True),
    (["x", "a", "b", "x"], "strict", True, True),
    (["a", "x", "b"], "strict", True, False),
    (["a", "b"], "exact", True, True),
    (["a", "b", "x"], "exact", True, False),
    ([], "exact", True, False),
])
def test_the_order_of_two_tools(called, mode, allow_extra, ok):
    assert tools_in_order(called, ["a", "b"], mode=mode, allow_extra=allow_extra) is ok
