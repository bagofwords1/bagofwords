"""Name the saved query behind each `load_entity("<id>")` in generated code.

The agent picks a saved query by its id far more often than by its title: the
id is what `<entities>` lists first, and it survives a rename where a title
does not. Left bare, the code reads `load_entity("40fc01fe-…")` everywhere it
is shown (the chat's code tab, the query editor, the trace) and nobody can
tell which saved query it is.

`label_entity_refs` keeps the id and appends the title as a trailing comment:

    codes = load_entity("40fc01fe-…")  # Code Issue And Withdraw

Only comments are added, and only where that is certainly safe (the line ends
in a real newline token and has no comment yet). The result must parse to the
same AST as the input, or the input is returned unchanged.
"""

from __future__ import annotations

import ast
import io
import tokenize
from typing import Dict, Mapping

_FN = "load_entity"
_MAX_LABEL = 80


def _clean(title: str) -> str:
    text = " ".join(str(title or "").split())
    return text if len(text) <= _MAX_LABEL else text[: _MAX_LABEL - 1] + "…"


def label_entity_refs(code: str, titles: Mapping[str, str]) -> str:
    """Return ``code`` with ``# <title>`` after each line that loads a saved
    query by a ref other than its title. ``titles`` maps the ref as written in
    the code to the saved query's title (only refs the caller resolved, so a
    title is never revealed to someone without access to it)."""
    if not code or not titles or _FN not in code:
        return code
    try:
        tree = ast.parse(code)
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (SyntaxError, tokenize.TokenError, IndentationError):
        return code

    # Lines a comment may be appended to: they end in a NEWLINE/NL token
    # (not inside a string or after a backslash) and carry no comment yet.
    line_ends = {t.start[0] for t in tokens if t.type in (tokenize.NEWLINE, tokenize.NL)}
    commented = {t.start[0] for t in tokens if t.type == tokenize.COMMENT}

    labels: Dict[int, list] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == _FN):
            continue
        if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
            continue
        ref = node.args[0].value
        title = _clean(titles.get(ref, ""))
        if not title or title.casefold() == ref.strip().casefold():
            continue  # already readable as written
        line = node.end_lineno
        if line in line_ends and line not in commented and title not in labels.setdefault(line, []):
            labels[line].append(title)

    if not any(labels.values()):
        return code
    lines = code.splitlines(keepends=True)
    for line, names in labels.items():
        if not names:
            continue
        raw = lines[line - 1]
        body = raw.rstrip("\r\n")
        lines[line - 1] = f"{body}  # {', '.join(names)}{raw[len(body):]}"
    labelled = "".join(lines)
    try:
        if ast.dump(ast.parse(labelled)) != ast.dump(tree):
            return code
    except SyntaxError:
        return code
    return labelled
