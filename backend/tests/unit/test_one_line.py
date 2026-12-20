"""app/utils/one_line.py replaces the ``_short`` copies in the Graph mail and
Teams connectors and the ``_snippet`` copies in the Slack and Teams connectors.
These tests pin the behaviour those copies had."""
import pytest

from app.utils.one_line import one_line, snippet


def _legacy_short(text, n=80) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _legacy_snippet(text: str, n: int = 60) -> str:
    one = " ".join((text or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"


TEXTS = [
    None, "", " ", "short", "two  spaces", "line\nbreak\tand tab", "  padded  ",
    "x" * 59, "x" * 60, "x" * 61, "x" * 79, "x" * 80, "x" * 81, "word " * 40,
    "שלום עולם " * 12, "emoji 🙂 " * 15,
]


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize("n", [None, 1, 2, 60, 70, 80, 160])
def test_one_line_matches_the_connector_copies(text, n):
    args = () if n is None else (n,)
    assert one_line(text, *args) == _legacy_short(text, *args)
    assert snippet(text, *args) == _legacy_snippet(text, *args)


def test_whitespace_is_collapsed_and_a_cut_ends_with_an_ellipsis():
    assert one_line("a\n b\t\tc") == "a b c"
    assert one_line("abcdef", 4) == "abc…"
    assert len(one_line("y" * 500)) == 80
    assert len(snippet("y" * 500)) == 60


def test_one_line_accepts_any_value_and_snippet_only_text():
    assert one_line(1234) == "1234"
    assert one_line(0) == ""
    assert one_line(["a", "b"]) == "['a', 'b']"
    with pytest.raises(AttributeError):
        snippet(1234)
