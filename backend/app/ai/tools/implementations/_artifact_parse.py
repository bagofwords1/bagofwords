"""Check generated page JSX with the iframe's vendored Babel compiler.

Playwright ships a Node executable even on deployments without a browser.
Artifact source is passed as data to Babel and is never executed.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Awaitable, Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

_OPENERS = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = {v: k for k, v in _OPENERS.items()}


def bracket_balance_hint(code: str) -> Optional[str]:
    """Heuristic bracket-balance report for a failed parse.

    String- ('', "", ``, with escapes and ${} template holes) and comment-
    (//, /* */) aware. Does NOT understand JSX text, so a bare bracket in
    visible text can skew the count — acceptable because this only annotates
    an already-failed parse. Returns None when balanced.
    """
    stack: List[Tuple[str, int, int]] = []  # (char, line, col) 1-based
    extra: Optional[Tuple[str, int, int]] = None
    line, col = 1, 0
    state: List[str] = []  # nesting of 'sq'|'dq'|'tpl' (template holes pop back to code)
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        col += 1
        if ch == "\n":
            line += 1
            col = 0
            i += 1
            continue
        mode = state[-1] if state else None
        if mode in ("sq", "dq", "tpl"):
            if ch == "\\":
                i += 2
                col += 1
                continue
            if (mode == "sq" and ch == "'") or (mode == "dq" and ch == '"') or (mode == "tpl" and ch == "`"):
                state.pop()
            elif mode == "tpl" and ch == "$" and i + 1 < n and code[i + 1] == "{":
                state.append("code")  # template hole: brackets count again
                stack.append(("{", line, col + 1))
                i += 2
                col += 1
                continue
            i += 1
            continue
        # code mode (top level or inside a ${} hole)
        if ch == "/" and i + 1 < n and code[i + 1] == "/":
            nl = code.find("\n", i)
            if nl == -1:
                break
            i = nl
            continue
        if ch == "/" and i + 1 < n and code[i + 1] == "*":
            end = code.find("*/", i + 2)
            seg = code[i:end + 2] if end != -1 else code[i:]
            line += seg.count("\n")
            if "\n" in seg:
                col = len(seg) - seg.rfind("\n") - 1
            else:
                col += len(seg) - 1
            i = (end + 2) if end != -1 else n
            continue
        if ch == "'":
            state.append("sq")
        elif ch == '"':
            state.append("dq")
        elif ch == "`":
            state.append("tpl")
        elif ch in _OPENERS:
            stack.append((ch, line, col))
        elif ch in _CLOSERS:
            if stack and stack[-1][0] == _CLOSERS[ch]:
                popped = stack.pop()
                # closing a template-hole brace returns to template mode
                if popped[0] == "{" and state and state[-1] == "code":
                    state.pop()
            elif extra is None:
                extra = (ch, line, col)
        i += 1

    parts = []
    if stack:
        opener, oline, ocol = stack[-1]
        parts.append(
            f"{len(stack)} unclosed '{opener}'-style bracket(s) — the innermost "
            f"'{opener}' was opened at line {oline}, col {ocol} and never closed"
        )
    if extra is not None:
        ch, eline, ecol = extra
        parts.append(f"an extra '{ch}' with no matching opener at line {eline}, col {ecol}")
    if not parts:
        return None
    return "bracket-balance hint (heuristic; JSX text can skew it): " + "; ".join(parts)


class ParseCheckUnavailable(RuntimeError):
    """The server could not verify the candidate source."""


_PARSE_SCRIPT = """
const fs = require('node:fs');
const context = {};
require('node:vm').runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const babel = context.Babel;
const source = fs.readFileSync(0, 'utf8');
try {
    babel.transform(source, { presets: [['react', {runtime: 'classic'}]], sourceType: 'script' });
} catch (error) {
    if (error.code !== 'BABEL_PARSE_ERROR') throw error;
    process.stdout.write(String(error.message).slice(0, 1500));
    process.exitCode = 2;
}
"""


async def parse_check_page_code(code: str, timeout_ms: int = 8000) -> Optional[str]:
    """Return a syntax diagnostic or None on success. Raise on infrastructure failure."""
    from app.services.artifact_libs import _find_libs_dir
    from app.services.jsx_transpile import extract_babel_source

    src = extract_babel_source(code) or code
    libs = _find_libs_dir()
    try:
        from playwright._impl._driver import compute_driver_executable

        if libs is None:
            raise FileNotFoundError("vendored artifact libraries missing")
        node, _ = compute_driver_executable()
        proc = await asyncio.create_subprocess_exec(
            node, "--max-old-space-size=192", "-e", _PARSE_SCRIPT,
            str(Path(libs).resolve() / "babel-standalone.min.js"),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(src.encode()), timeout_ms / 1000)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode == 0:
            return None
        if proc.returncode == 2 and out:
            hint = bracket_balance_hint(src)
            return out.decode(errors="replace") + (f"\n{hint}" if hint else "")
        raise RuntimeError(f"Babel exited {proc.returncode}: {err[:300].decode(errors='replace')}")
    except (ImportError, OSError, RuntimeError) as exc:
        logger.exception("Artifact JSX validation unavailable")
        raise ParseCheckUnavailable("Server could not run the artifact JSX compiler.") from exc


# --- In-word quote repair -------------------------------------------------
#
# Models write abbreviations and contractions with a plain quote mark inside a
# word inside a string or JSX attribute value (title="AB"C", 'don't'). JSX
# attribute values ignore backslash escapes, so the quote ends the value and
# the page does not parse; asked to repair, the model tends to rewrite the
# same text. The fix is deterministic: the parser points at (or just after)
# the offending quote, and swapping that one mark for its typographic form
# keeps the text readable and makes it plain string content.

_MAX_QUOTE_REPAIRS = 5
_ERROR_POS_RE = re.compile(r"\((\d+):(\d+)\)")
_HEBREW_QUOTES = {'"': "\u05f4", "'": "\u05f3"}  # gershayim, geresh
_TYPOGRAPHIC_QUOTES = {'"': "\u201d", "'": "\u2019"}  # right double / single

ParseFn = Callable[[str], Awaitable[Optional[str]]]


def _error_position(error: str) -> Optional[Tuple[int, int]]:
    """(line, column) from a Babel diagnostic: line 1-based, column 0-based."""
    first_line = error.split("\n", 1)[0]
    match = _ERROR_POS_RE.search(first_line)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _utf16_col_to_index(line: str, col: int) -> int:
    """Babel counts columns in UTF-16 code units; map to a Python index."""
    units = 0
    for idx, ch in enumerate(line):
        if units >= col:
            return idx
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(line)


def _is_hebrew(ch: str) -> bool:
    return "\u0590" <= ch <= "\u05ff"


def _quote_candidates(line: str, err_idx: int) -> List[Tuple[int, int, str]]:
    """Plain quotes on the error line at or before the error, best first.

    Returns (start, end, replacement) spans. A quote with a letter on both
    sides (mid-word) ranks above one with a letter on one side; within a rank
    the quote nearest the error comes first. A backslash right before the
    quote is part of the span: JSX attribute values keep it as a literal.
    """
    both: List[Tuple[int, int, str]] = []
    one: List[Tuple[int, int, str]] = []
    for q in range(min(err_idx, len(line) - 1), -1, -1):
        mark = line[q]
        if mark not in ("'", '"'):
            continue
        start = q - 1 if q > 0 and line[q - 1] == "\\" else q
        left = line[start - 1] if start > 0 else ""
        right = line[q + 1] if q + 1 < len(line) else ""
        left_letter, right_letter = left.isalpha(), right.isalpha()
        if not (left_letter or right_letter):
            continue
        table = _HEBREW_QUOTES if (_is_hebrew(left) or _is_hebrew(right)) else _TYPOGRAPHIC_QUOTES
        span = (start, q + 1, table[mark])
        (both if (left_letter and right_letter) else one).append(span)
    return both + one


async def repair_inword_quotes(code: str, parse_fn: ParseFn, error: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Swap stray in-word quotes for typographic ones until ``code`` parses.

    ``parse_fn`` returns a diagnostic carrying a ``(line:col)`` position, or
    None when the source parses. Each attempt replaces one plain quote next
    to a letter on the error line, at or before the reported position, and
    re-parses; a swap that does not move the error forward is undone. Returns
    ``(repaired_code, None)`` only when the result parses — otherwise the
    original code and its original diagnostic, unchanged. Code that already
    parses is returned as is.
    """
    original_error = error if error is not None else await parse_fn(code)
    if original_error is None:
        return code, None

    current, current_error = code, original_error
    tried: set = set()
    repairs: List[Tuple[int, int]] = []
    for _ in range(_MAX_QUOTE_REPAIRS):
        pos = _error_position(current_error)
        if pos is None:
            break
        line_no, col = pos
        lines = current.split("\n")
        if not 1 <= line_no <= len(lines):
            break
        line = lines[line_no - 1]
        line_offset = sum(len(l) + 1 for l in lines[: line_no - 1])
        candidates = [
            c for c in _quote_candidates(line, _utf16_col_to_index(line, col))
            if (line_offset + c[0], current) not in tried
        ]
        if not candidates:
            break
        start, end, replacement = candidates[0]
        tried.add((line_offset + start, current))
        attempt = current[: line_offset + start] + replacement + current[line_offset + end:]
        attempt_error = await parse_fn(attempt)
        if attempt_error is None:
            repairs.append((line_no, start))
            logger.info(
                "artifact quote repair: fixed %d in-word quote(s) at (line, col) %s",
                len(repairs), repairs,
            )
            return attempt, None
        new_pos = _error_position(attempt_error)
        if new_pos is not None and new_pos > pos:
            repairs.append((line_no, start))
            current, current_error = attempt, attempt_error
    if repairs:
        logger.info(
            "artifact quote repair: %d swap(s) at (line, col) %s did not make the code parse; kept original",
            len(repairs), repairs,
        )
    return code, original_error


async def parse_check_with_quote_repair(code: str) -> Tuple[str, Optional[str]]:
    """``parse_check_page_code`` plus in-word quote repair.

    Returns ``(code, diagnostic)``: the input and None when it parses, the
    repaired code and None when a quote swap made it parse, or the input and
    the original diagnostic. A stored ``<script type="text/babel">`` wrapper
    is kept around the repaired source. Raises ParseCheckUnavailable like
    ``parse_check_page_code``.
    """
    from app.services.jsx_transpile import extract_babel_source

    async def _parse(source: str) -> Optional[str]:
        return await parse_check_page_code(source)

    error = await _parse(code)
    if error is None:
        return code, None
    src = extract_babel_source(code) or code
    repaired, repaired_error = await repair_inword_quotes(src, _parse, error=error)
    if repaired_error is not None or repaired == src:
        return code, error
    if src is code:
        return repaired, None
    at = code.find(src)
    return code[:at] + repaired + code[at + len(src):], None
