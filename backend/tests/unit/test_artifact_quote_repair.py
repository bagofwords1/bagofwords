"""In-word quote repair for artifact page code.

Models write abbreviations and contractions with a plain quote inside a word
in a string or JSX attribute value. JSX attribute values ignore backslash
escapes, so the page does not parse. ``repair_inword_quotes`` swaps that one
quote for its typographic form, guided by the parser's error position, and
keeps the result only when it parses.

The fixtures under ``fixtures/artifact_quotes/`` are excerpts of real model
output that failed the parse gate (Hebrew), plus English and valid controls.
"""
import re
from pathlib import Path
from typing import List, Optional

import pytest

from app.ai.tools.implementations._artifact_parse import (
    ParseCheckUnavailable,
    parse_check_page_code,
    parse_check_with_quote_repair,
    repair_inword_quotes,
)

FIXTURES = Path(__file__).parent / "fixtures" / "artifact_quotes"
GERESH, GERSHAYIM = "׳", "״"
RIGHT_SINGLE = "’"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# A stand-in parser: it rejects a quote with a letter on both sides and points
# one character past it, the way Babel points at the token after the string
# the stray quote ended.
_MIDWORD = re.compile(r"(?<=\w)\\?['\"](?=\w)")


class _FakeParser:
    def __init__(self, always_fail: bool = False):
        self.calls: List[str] = []
        self.always_fail = always_fail

    async def __call__(self, code: str) -> Optional[str]:
        self.calls.append(code)
        for line_no, line in enumerate(code.split("\n"), 1):
            match = _MIDWORD.search(line)
            if match:
                return f"unknown: Unexpected token ({line_no}:{match.end()})"
        if self.always_fail:
            return "unknown: Unexpected token (1:0)"
        return None


class TestRepairWithFakeParser:
    @pytest.mark.asyncio
    async def test_code_that_parses_is_returned_untouched(self):
        parser = _FakeParser()
        code = "const a = 'plain';\n"
        assert await repair_inword_quotes(code, parser) == (code, None)
        assert len(parser.calls) == 1

    @pytest.mark.asyncio
    async def test_one_quote_per_line_is_swapped_until_it_parses(self):
        parser = _FakeParser()
        code = "x = 'ab'cd';\ny = 'ef'gh';\n"
        repaired, error = await repair_inword_quotes(code, parser)
        assert error is None
        assert repaired == f"x = 'ab{RIGHT_SINGLE}cd';\ny = 'ef{RIGHT_SINGLE}gh';\n"

    @pytest.mark.asyncio
    async def test_hebrew_neighbours_get_hebrew_marks(self):
        parser = _FakeParser()
        repaired, error = await repair_inword_quotes('t = "סה"כ";\nu = \'ז\'אנר\';\n', parser)
        assert error is None
        assert f"סה{GERSHAYIM}כ" in repaired and f"ז{GERESH}אנר" in repaired

    @pytest.mark.asyncio
    async def test_a_preceding_backslash_is_replaced_with_the_quote(self):
        parser = _FakeParser()
        repaired, error = await repair_inword_quotes('t = "סה\\"כ";\n', parser)
        assert error is None
        assert repaired == f't = "סה{GERSHAYIM}כ";\n'

    @pytest.mark.asyncio
    async def test_failure_returns_original_code_and_error_within_attempt_bound(self):
        parser = _FakeParser(always_fail=True)
        code = "a = 'b'c'd'e'f'g'h'i'j'k'l';\n"
        original_error = await _FakeParser(always_fail=True)(code)
        repaired, error = await repair_inword_quotes(code, parser)
        assert repaired == code
        assert error == original_error
        assert len(parser.calls) <= 1 + 5

    @pytest.mark.asyncio
    async def test_error_without_position_is_left_alone(self):
        async def no_position(_code: str) -> Optional[str]:
            return "unknown: something broke"

        code = "a = 'b'c';\n"
        assert await repair_inword_quotes(code, no_position) == (code, "unknown: something broke")


@pytest.fixture
async def babel():
    try:
        await parse_check_page_code("const ok = <div />;")
    except ParseCheckUnavailable:
        pytest.skip("artifact JSX compiler (Node + vendored Babel) not available")


@pytest.mark.usefixtures("babel")
class TestRepairWithBabel:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("name, expected", [
        ("he_attr_escaped_gershayim.jsx", [f'title="סה{GERSHAYIM}כ הכנסות"']),
        ("he_attr_bare_gershayim.jsx", [f'title="סה{GERSHAYIM}כ הכנסות"', f'title="סה{GERSHAYIM}כ לקוחות"']),
        ("he_single_quoted_geresh.jsx", [f"'ז{GERESH}אנר'", f"'הערות וכו{GERESH}'"]),
        ("en_single_quoted_contraction.jsx", [f"'Don{RIGHT_SINGLE}t miss", f"'What{RIGHT_SINGLE}s new'"]),
    ])
    async def test_real_failures_are_repaired(self, name, expected):
        code = _fixture(name)
        assert await parse_check_page_code(code) is not None, "fixture must fail to parse as written"
        repaired, error = await parse_check_with_quote_repair(code)
        assert error is None
        assert await parse_check_page_code(repaired) is None
        for text in expected:
            assert text in repaired
        # Only quote marks changed: same text once they are normalized away.
        strip = lambda s: re.sub(r"[\\'\"׳״’”]", "", s)
        assert strip(repaired) == strip(code)

    @pytest.mark.asyncio
    async def test_valid_code_comes_back_byte_identical(self):
        code = _fixture("valid_mixed_quotes.jsx")
        assert await parse_check_with_quote_repair(code) == (code, None)

    @pytest.mark.asyncio
    async def test_unrepairable_code_returns_original_error(self):
        code = _fixture("unrepairable.jsx")
        original_error = await parse_check_page_code(code)
        assert original_error is not None
        assert await parse_check_with_quote_repair(code) == (code, original_error)

    @pytest.mark.asyncio
    async def test_stored_wrapper_is_kept_around_repaired_source(self):
        inner = _fixture("he_attr_escaped_gershayim.jsx")
        wrapped = f'<script type="text/babel">\n{inner}</script>'
        repaired, error = await parse_check_with_quote_repair(wrapped)
        assert error is None
        assert repaired.startswith('<script type="text/babel">\n') and repaired.endswith("</script>")
        assert f"סה{GERSHAYIM}כ" in repaired
