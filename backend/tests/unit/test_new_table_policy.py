"""Which table names an agent's rule for new tables takes."""
import time

import pytest

from app.services.new_table_policy import NameMatcher, clean_patterns


@pytest.mark.parametrize("include,exclude,name,taken", [
    ([], [], "anything.at_all", True),                        # no include = every table
    (["analytics.*"], [], "analytics.orders", True),
    (["analytics.*"], [], "analytics_old.orders", False),     # the dot is a dot
    (["ANALYTICS.*"], [], "analytics.Orders", True),          # case is ignored
    (["orders"], [], "orders_archive", False),                # no star = the whole name
    (["*orders*"], [], "raw.orders_2024", True),
    (["a*b*c"], [], "a-x-b-y-c", True),
    (["a*b*c"], [], "a-c-b", False),
    (["ab*ba"], [], "aba", False),                            # ends may not overlap
    (["raw.*", "fct_*"], [], "fct_sales", True),              # any include is enough
    (["analytics.*"], ["*_tmp"], "analytics.x_tmp", False),   # exclude wins
    ([], ["*_tmp"], "x_tmp", False),
    (["t[1]?"], [], "t[1]?", True),                           # only * is special
    (["t[1]?"], [], "t1x", False),
    (["*"], [], "x", True),
])
def test_matching(include, exclude, name, taken):
    assert NameMatcher(include, exclude).matches(name) is taken


def test_patterns_are_trimmed_and_unique():
    assert clean_patterns([" a.* ", "", None, "A.*", "b"]) == ["a.*", "b"]


def test_a_pattern_full_of_stars_stays_fast():
    matcher = NameMatcher(["*a" * 90 + "*b"])
    started = time.perf_counter()
    assert not any(matcher.matches("a" * 200) for _ in range(200))
    assert time.perf_counter() - started < 5
