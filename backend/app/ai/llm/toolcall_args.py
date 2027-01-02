"""Tolerant parsing for streamed tool-call argument JSON.

Providers stream tool-call arguments as raw text fragments that the model is
trusted to emit as valid JSON. Models slip in predictable ways:

- prose wrapped around the object (``functions.write_csv: {...}``, trailing
  backticks);
- Python-style literals (single-quoted strings) instead of JSON;
- unescaped double quotes inside string values — endemic for Hebrew/Arabic
  content, where the ASCII ``"`` appears INSIDE words as an abbreviation mark
  (e.g. ארה"ב, מנכ"ל), so any text-heavy argument is full of them;
- raw control characters (newlines/tabs) inside string values.

Dropping the whole call over one of these wastes an agent round-trip on a
misleading "field required" error. This module runs a conservative salvage
ladder instead; every rung must produce a dict that round-trips ``json.loads``
semantics, and anything ambiguous falls through to the explicit
``_unparsable`` marker so the runner can hand the model accurate feedback.
"""
from __future__ import annotations

import ast
import json
import logging
import re
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Keys of the failure marker returned when every rung fails. The runner keys
# off UNPARSABLE_KEY to produce a JSON-syntax error message instead of a
# missing-field one.
UNPARSABLE_KEY = "_unparsable"
RAW_KEY = "_raw"
ERROR_KEY = "_error"

# A leading wrapper is only stripped when it is short and looks like tool-call
# prose (tool name, colon, markdown fence) — not when it looks like lost data.
_MAX_LEADING_CHARS = 96
_LEADING_ALLOWED_RE = re.compile(r"^[\w\s\"'`.:/\\-]+$")
_MAX_TRAILING_CHARS = 3

_STRUCTURAL_AFTER_CLOSE = {",", "}", "]", ":"}

_CONTROL_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _as_dict(value: Any) -> Optional[Dict[str, Any]]:
    if isinstance(value, dict) and all(isinstance(k, str) for k in value.keys()):
        return value
    return None


def _try_json(text: str) -> Optional[Dict[str, Any]]:
    try:
        return _as_dict(json.loads(text))
    except Exception:
        return None


def _try_python_literal(text: str) -> Optional[Dict[str, Any]]:
    """Parse Python-literal syntax (accepts single-quoted strings).

    ``ast.literal_eval`` evaluates literals only — no names, calls, or
    operators — so this is safe on model output.
    """
    try:
        return _as_dict(ast.literal_eval(text))
    except Exception:
        return None


def _extract_balanced_object(raw: str) -> Optional[str]:
    """Return the first balanced ``{...}`` span, honoring strings and escapes.

    Only accepts the span when whatever surrounds it is small, plausible
    wrapper junk — a large stripped prefix would mean discarding real data.
    """
    start = raw.find("{")
    if start < 0:
        return None

    prefix = raw[:start].strip()
    if prefix and (
        len(prefix) > _MAX_LEADING_CHARS or not _LEADING_ALLOWED_RE.match(prefix)
    ):
        return None

    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                suffix = raw[i + 1 :].strip()
                if len(suffix) > _MAX_TRAILING_CHARS:
                    return None
                return raw[start : i + 1]
    return None


def _looks_like_key_start(text: str, index: int) -> bool:
    """True when ``text[index:]`` begins a ``"key":`` member (short key)."""
    if index >= len(text) or text[index] not in "\"'":
        return False
    quote = text[index]
    end = text.find(quote, index + 1)
    if end < 0 or end - index > 100:
        return False
    rest = text[end + 1 :].lstrip()
    return rest.startswith(":")


def _skip_ws(text: str, index: int) -> int:
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _repair_string_damage(raw: str) -> Optional[str]:
    """Re-serialize ``raw`` fixing in-string damage: bare ``"`` and control chars.

    Walks the text with JSON structure awareness. Inside a string, an
    unescaped ``"`` only closes the string when what follows reads as JSON
    structure (``:`` for a key; ``}``/``]``/end for a value; ``,`` only when
    followed by another ``"key":``). Any other ``"`` is treated as an embedded
    literal quote and escaped — the Hebrew abbreviation case. Raw control
    characters inside strings are escaped as well.

    Returns the repaired text, or None when the input has no string damage
    this pass can address.
    """
    out: list[str] = []
    in_string = False
    escaped = False
    changed = False

    for i, ch in enumerate(raw):
        if not in_string:
            if ch == '"':
                in_string = True
            out.append(ch)
            continue

        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch in _CONTROL_ESCAPES:
            out.append(_CONTROL_ESCAPES[ch])
            changed = True
            continue
        if ch != '"':
            out.append(ch)
            continue

        # Candidate closing quote: close only when what follows is structure.
        nxt = _skip_ws(raw, i + 1)
        follower = raw[nxt] if nxt < len(raw) else ""
        if follower in (":", "}", "]") or nxt >= len(raw):
            in_string = False
            out.append(ch)
        elif follower == "," and _looks_like_key_start(raw, _skip_ws(raw, nxt + 1)):
            in_string = False
            out.append(ch)
        else:
            out.append('\\"')
            changed = True

    return "".join(out) if changed else None


def parse_tool_call_arguments(raw: str, tool_name: str = "") -> Dict[str, Any]:
    """Parse a streamed tool-call argument buffer into a dict.

    Runs the salvage ladder; on total failure returns the ``_unparsable``
    marker dict carrying the raw buffer and the original JSON error, which the
    tool runner turns into accurate model feedback.
    """
    text = (raw or "").strip()
    if not text:
        return {}

    try:
        loaded = json.loads(text)
        as_dict = _as_dict(loaded)
        if as_dict is not None:
            return as_dict
        json_error = f"arguments are valid JSON but not an object (got {type(loaded).__name__})"
    except Exception as e:
        json_error = str(e)

    salvaged, rung = _salvage(text)
    if salvaged is not None:
        logger.warning(
            "tool-call arguments for %r salvaged via %s (raw length %d)",
            tool_name or "<unknown>", rung, len(text),
        )
        return salvaged

    return {UNPARSABLE_KEY: True, RAW_KEY: raw, ERROR_KEY: json_error}


def _salvage(text: str) -> Tuple[Optional[Dict[str, Any]], str]:
    extracted = _extract_balanced_object(text)
    if extracted is not None and extracted != text:
        parsed = _try_json(extracted)
        if parsed is not None:
            return parsed, "wrapper_strip"

    parsed = _try_python_literal(text)
    if parsed is not None:
        return parsed, "python_literal"

    for candidate, rung in ((text, "string_repair"), (extracted, "wrapper_strip+string_repair")):
        if candidate is None:
            continue
        repaired = _repair_string_damage(candidate)
        if repaired is not None:
            parsed = _try_json(repaired)
            if parsed is not None:
                return parsed, rung

    return None, ""


# ---------------------------------------------------------------------------
# Skipped string delimiters (Gemma 4 via vLLM's ``gemma4`` tool parser)
# ---------------------------------------------------------------------------
# Gemma 4 writes tool-call strings between its own <|"|> delimiter tokens
# (``title:<|"|>Sales<|"|>``), which the parser turns into JSON. The model
# sometimes quotes a string with a backtick or plain quotes instead — most
# often right after a long code value — and the parser returns VALID JSON
# with the wrong shape, so the salvage ladder above never sees it:
#
#   closing backtick:  code:<|"|>...</script>`,mode:<|"|>page<|"|>,prompt:...
#                      -> {"code": "...</script>`,mode:", "page<|\"|>,prompt": "..."}
#   plain quotes:      mode:'page'  -> {"mode": "'page'"}
#
# In the first shape the damaged string ends with the swallowed ``,<key>:``
# and the next member's key is ``<that key's value><|"|>,<real next key>``:
# the damage names exactly what was lost. Repairs here only restore fields the
# tool's schema declares, never change a value's content (whitespace included),
# and leave anything that does not match exactly for validation to report.
# Upstream: https://github.com/vllm-project/vllm/issues/51284
STRING_DELIMITER = '<|"|>'
_LEAK_SPLIT = STRING_DELIMITER + ","
# What follows the real end of a damaged string: an optional stray closer (with
# any spacing after it), the separator, the swallowed key and its colon.
_LEAK_TAIL_RE = re.compile(r"(?:(?:`|</code>)\s*)?,+\s*([A-Za-z_]\w*)\s*:\s*$")
_QUOTE_CHARS = ("'", '"', "`")


def _schema_choices(prop: Any) -> Optional[set]:
    """The fixed string values a JSON-schema property allows, else None."""
    if not isinstance(prop, dict):
        return None
    found: set = set()
    if isinstance(prop.get("enum"), list):
        found |= {v for v in prop["enum"] if isinstance(v, str)}
    if isinstance(prop.get("const"), str):
        found.add(prop["const"])
    for key in ("anyOf", "oneOf"):
        for sub in prop.get(key) or []:
            found |= _schema_choices(sub) or set()
    return found or None


def _restore_split_members(arguments: Dict[str, Any], fields: set) -> Tuple[Dict[str, Any], list]:
    out: Dict[str, Any] = {}
    restored: list = []
    # (key whose value swallowed the next member, the swallowed key, the value without the damage)
    pending: Optional[Tuple[str, str, str]] = None
    for key, value in arguments.items():
        if pending is not None and isinstance(key, str) and _LEAK_SPLIT in key:
            owner, lost_key, intact = pending
            lost_value, real_key = key.rsplit(_LEAK_SPLIT, 1)
            if lost_key in out or not real_key.strip():
                return arguments, []
            out[owner] = intact
            out[lost_key] = lost_value
            restored.append(lost_key)
            key = real_key.strip()
        pending = None
        if key in out:
            return arguments, []
        out[key] = value
        if isinstance(value, str):
            match = _LEAK_TAIL_RE.search(value)
            if match and match.group(1) in fields:
                pending = (key, match.group(1), value[: match.start()])
    if not restored or any(STRING_DELIMITER in k for k in out):
        return arguments, []
    return out, restored


# The same damage when the swallowed member's value is long free text (a
# create_artifact ``prompt``) and the model wrote the members before it as
# ``key="value"``. The parser then read the text itself as ``key: value``
# pairs, splitting it at every ``": "`` and ``", "``, until the string's real
# end — a value ending in the delimiter, or a key ``<text><|"|>,<real key>``:
#
#   code:<|"|>...</script>\n```,mode="page",prompt:1. Users: sales team, ...
#   -> {"code": "...</script>\n```,mode=\"page\",prompt:",
#       "1. Users": "sales team", "top genres...\n2. Surface": "...",
#       "...\n6. States": "loading, empty.<|\"|>", "title": "Sales"}      (or)
#       "...\n- Visuals": "slate theme", "corporate layout.<|\"|>,title": "Sales"}
#
# The text is rejoined with the separators the parser consumed (written back
# as ": " and ", "), the inline members are restored, and the fields after it
# are kept. Every restored key must be a field of the tool and no fragment may
# be one, so ordinary arguments never match.
_INLINE_MEMBER = r"""\s*,\s*[A-Za-z_]\w*\s*[:=]\s*(?:"[^"\n]*"|'[^'\n]*'|[\w.\-]+)"""
_SPLIT_TEXT_TAIL_RE = re.compile(
    r"(?:(?:```|`|</code>)\s*)?((?:" + _INLINE_MEMBER + r")*)\s*,+\s*([A-Za-z_]\w*)\s*:\s*$"
)
_INLINE_MEMBER_RE = re.compile(
    r"""\s*,\s*([A-Za-z_]\w*)\s*[:=]\s*(?:"([^"\n]*)"|'([^'\n]*)'|([\w.\-]+))"""
)
_TAIL_WINDOW = 2000


def _restore_split_text(arguments: Dict[str, Any], fields: set) -> Tuple[Dict[str, Any], list]:
    items = list(arguments.items())
    for i, (owner, value) in enumerate(items):
        if not isinstance(value, str) or owner not in fields:
            continue
        offset = max(0, len(value) - _TAIL_WINDOW)
        match = _SPLIT_TEXT_TAIL_RE.search(value, offset)
        if not match:
            continue
        lost_key = match.group(2)
        inline = [
            (m.group(1), next(g for g in m.groups()[1:] if g is not None))
            for m in _INLINE_MEMBER_RE.finditer(match.group(1) or "")
        ]
        restored_keys = [k for k, _ in inline] + [lost_key]
        if any(k not in fields for k in restored_keys) or len(set(restored_keys)) != len(restored_keys):
            continue

        parts: list = []
        remaining: Optional[list] = None
        for j in range(i + 1, len(items)):
            key, frag = items[j]
            if not isinstance(key, str):
                break
            if _LEAK_SPLIT in key:
                text, real_key = key.rsplit(_LEAK_SPLIT, 1)
                parts.append(text)
                remaining = [(real_key.strip(), frag)] + items[j + 1:]
                break
            if key in fields or not isinstance(frag, str):
                break
            if frag.endswith(STRING_DELIMITER):
                parts.append(f"{key}: {frag[: -len(STRING_DELIMITER)]}")
                remaining = items[j + 1:]
                break
            parts.append(f"{key}: {frag}")
        if remaining is None or not parts:
            continue

        out: Dict[str, Any] = dict(items[:i])
        out[owner] = value[: match.start()]
        for key, val in inline + [(lost_key, ", ".join(parts))] + remaining:
            if key in out or not key:
                return arguments, []
            out[key] = val
        if any(STRING_DELIMITER in k for k in out) or any(
            isinstance(v, str) and v.endswith(STRING_DELIMITER) for v in out.values()
        ):
            return arguments, []
        return out, restored_keys
    return arguments, []


def repair_mangled_arguments(
    arguments: Dict[str, Any], input_schema: Optional[Dict[str, Any]]
) -> Tuple[Dict[str, Any], list]:
    """Undo parser damage from a tool-call string quoted without ``<|"|>``.

    ``input_schema`` is the tool's JSON schema. Returns ``(arguments, fields)``:
    ``fields`` names what was restored or unquoted, and is empty — with
    ``arguments`` returned as given — when nothing matched exactly.
    """
    props = (input_schema or {}).get("properties") if isinstance(input_schema, dict) else None
    if not isinstance(arguments, dict) or not isinstance(props, dict) or arguments.get(UNPARSABLE_KEY):
        return arguments, []

    repaired: list = []
    if any(isinstance(k, str) and STRING_DELIMITER in k for k in arguments):
        arguments, restored = _restore_split_members(arguments, set(props))
        repaired += restored
    if not repaired and any(
        isinstance(k, str) and STRING_DELIMITER in k or isinstance(v, str) and v.endswith(STRING_DELIMITER)
        for k, v in arguments.items()
    ):
        arguments, restored = _restore_split_text(arguments, set(props))
        repaired += restored

    unquoted: Dict[str, Any] = {}
    for name, value in arguments.items():
        if not (isinstance(value, str) and len(value) >= 2 and value[0] == value[-1] and value[0] in _QUOTE_CHARS):
            continue
        choices = _schema_choices(props.get(name))
        if choices and value not in choices and value[1:-1] in choices:
            unquoted[name] = value[1:-1]
    if unquoted:
        arguments = {**arguments, **unquoted}
        repaired += list(unquoted)
    return arguments, repaired


# ---------------------------------------------------------------------------
# Near-miss argument shapes, fixed against the tool's schema
# ---------------------------------------------------------------------------
# Models that read a tool schema loosely send values of the right content in a
# shape validation refuses outright. Seen live on Gemma 4, gpt-oss and
# Nemotron, each costing a rejected call and a retry (often the same shape
# again):
#
#   a list as its JSON text      edits: "[{\"find\": ...}]"
#   a list as Python text        visualization_ids: "['3f2a...']"
#   a list as one line or bullets ruled_out: "- a\n- b"   (list of strings)
#   a boolean as text            allow_other: "true"
#   a fixed choice abbreviated   visualization_type: "bar"  (choices: bar_chart, ...)
#
# Each rule fires only where the schema leaves no doubt: the field does not
# accept a string as such, the text parses to exactly the expected container,
# and an abbreviated choice names exactly one allowed value. Anything else is
# left for validation to report.
_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")
# The start of a list of quoted strings. Text like this that did not parse is
# a broken list, not one plain string ("[0-9]+" still is one: a regex term).
_BROKEN_LIST_RE = re.compile(r"""^\s*\[\s*["']""")


def _types(schema: Dict[str, Any]) -> set:
    t = schema.get("type")
    if isinstance(t, str):
        return {t}
    if isinstance(t, list):
        return {x for x in t if isinstance(x, str)}
    return set()


def _free_string(schema: Dict[str, Any]) -> bool:
    """Whether any string at all is a valid value (no fixed choices)."""
    if "string" in _types(schema) and "enum" not in schema and "const" not in schema:
        return True
    return any(
        isinstance(b, dict) and _free_string(b)
        for key in ("anyOf", "oneOf") for b in (schema.get(key) or [])
    )


def _accepts_string(schema: Dict[str, Any]) -> bool:
    if "string" in _types(schema) or "enum" in schema or "const" in schema:
        return True
    return any(
        isinstance(b, dict) and _accepts_string(b)
        for key in ("anyOf", "oneOf") for b in (schema.get(key) or [])
    )


def _parse_container(text: str, kind: type) -> Any:
    stripped = text.strip()
    opener, closer = ("[", "]") if kind is list else ("{", "}")
    if not (stripped.startswith(opener) and stripped.endswith(closer)):
        return None
    for parse in (json.loads, ast.literal_eval):
        try:
            value = parse(stripped)
        except Exception:
            continue
        if isinstance(value, kind):
            return value
    return None


def _string_list(text: str) -> Optional[list]:
    """Plain text as a list of strings; None when it is another shape's text."""
    if _BROKEN_LIST_RE.match(text) or _parse_container(text, dict) is not None:
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) > 1 and all(_BULLET_RE.match(line) for line in lines):
        return [_BULLET_RE.sub("", line, count=1).strip() for line in lines]
    return [text.strip()]


def _norm_choice(value: str) -> str:
    return re.sub(r"[\s\-]+", "_", value.strip().lower())


def _choice_alias(value: str, choices: set) -> Optional[str]:
    """The one allowed choice ``value`` abbreviates or mis-cases, else None."""
    norm = _norm_choice(value)
    if not norm:
        return None
    exact = [c for c in choices if _norm_choice(c) == norm]
    if len(exact) == 1:
        return exact[0]
    prefixed = [c for c in choices if _norm_choice(c).startswith(norm + "_")]
    return prefixed[0] if len(prefixed) == 1 else None


def _coerce(value: Any, schema: Any, path: str, changed: list) -> Any:
    if not isinstance(schema, dict):
        return value
    types = _types(schema)

    if isinstance(value, str):
        choices = _schema_choices(schema)
        if choices and value not in choices and not _free_string(schema):
            alias = _choice_alias(value, choices)
            if alias is not None:
                changed.append(path)
                return alias
            return value
        if _accepts_string(schema):
            return value
        if "array" in types:
            parsed = _parse_container(value, list)
            if parsed is None and _types(schema.get("items") or {}) == {"string"}:
                parsed = _string_list(value)
            if parsed is not None:
                changed.append(path)
                return _coerce(parsed, schema, path, [])
            return value
        if "object" in types:
            parsed = _parse_container(value, dict)
            if parsed is not None:
                changed.append(path)
                return _coerce(parsed, schema, path, [])
            return value
        if types == {"boolean"} and value.strip().lower() in ("true", "false"):
            changed.append(path)
            return value.strip().lower() == "true"
        return value

    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [_coerce(item, schema["items"], f"{path}.{i}", changed) for i, item in enumerate(value)]

    if isinstance(value, dict) and isinstance(schema.get("properties"), dict):
        props = schema["properties"]
        return {k: _coerce(v, props.get(k), f"{path}.{k}" if path else k, changed) for k, v in value.items()}

    return value


def _schema_error_count(arguments: Dict[str, Any], input_schema: Dict[str, Any]) -> Optional[int]:
    """How many ways ``arguments`` break the JSON schema; None when it cannot be checked."""
    try:
        from jsonschema.validators import validator_for

        validator = validator_for(input_schema)(input_schema)
        return sum(1 for _ in validator.iter_errors(arguments))
    except Exception:
        return None


def coerce_arguments_to_schema(
    arguments: Dict[str, Any], input_schema: Optional[Dict[str, Any]]
) -> Tuple[Dict[str, Any], list]:
    """Fix near-miss argument shapes (see above) against the tool's JSON schema.

    Only arguments that fail the schema are touched: valid arguments, from any
    provider, are returned as given. A fix is kept only when it leaves fewer
    schema errors than the arguments had.

    Returns ``(arguments, paths)``: ``paths`` names every value changed
    (``edits``, ``questions.0.allow_other``), and is empty — with
    ``arguments`` returned as given — when nothing needed fixing.
    """
    from app.ai.llm.tool_schema import flatten_tool_schema

    if not isinstance(arguments, dict) or not isinstance(input_schema, dict) or arguments.get(UNPARSABLE_KEY):
        return arguments, []
    errors_before = _schema_error_count(arguments, input_schema)
    if errors_before == 0:
        return arguments, []
    schema = flatten_tool_schema(input_schema)
    changed: list = []
    coerced = _coerce(arguments, schema, "", changed)
    if not changed:
        return arguments, []
    if errors_before is not None:
        errors_after = _schema_error_count(coerced, input_schema)
        if errors_after is not None and errors_after >= errors_before:
            return arguments, []
    return coerced, changed
