"""Map a mangled tool name from the model onto the tool it clearly meant.

Models served through OpenAI-compatible endpoints sometimes emit a tool name
that is not quite one of the offered names: miscased (``Create_Data``), with a
namespace prefix (``functions.create_data``, ``default_api:create_data``),
wrapped in quotes, backticks or stray tags, or carrying chat-template tokens
(``create_data<|channel|>commentary``, ``commentary to=functions.create_data``).
Refusing these as unknown costs a full planner step for a call whose intent is
unambiguous.

``resolve_tool_name`` repairs a name only when exactly one offered tool matches
after removing that noise; it never guesses between several candidates and
never fuzzy-matches a typo. ``closest_tool_names`` gives the near names to
list in the refusal otherwise. Callers pass only the tools the run may call,
so a switched-off tool is never a repair target.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

# Chat-template control tokens: <|channel|>, <|constrain|>, <|"|>, <|tool_call_end|> …
_SPECIAL_TOKEN = re.compile(r"<\|[^|>]{0,40}\|>")
# Markup tags: <tool_call>, </function>, <invoke name=…>
_TAG = re.compile(r"</?[A-Za-z][\w:-]{0,40}[^<>]{0,80}>")
# Namespace prefixes ahead of the real name: functions.x, default_api:x, tools/x
_NAMESPACE = re.compile(r"^(?:[A-Za-z_][\w-]{0,40}[.:/])+")
# A recipient header leaked from the chat template: "commentary to=functions.x".
_RECIPIENT = re.compile(r"\bto=([\w.:/-]+)")
_CALL_SUFFIX = re.compile(r"\s*\([^()]*\)\s*$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SEPARATORS = re.compile(r"[\s\-.]+")
_WRAPPERS = "\"'`*[]{}()<>,;:!? \t\r\n"


def _key(name: str) -> str:
    """Case- and separator-insensitive form used for matching."""
    snake = _CAMEL.sub("_", name)
    snake = _SEPARATORS.sub("_", snake).casefold()
    return re.sub(r"_+", "_", snake).strip("_")


def _variants(raw: str) -> List[str]:
    """Plausible bare names inside ``raw``, most literal first."""
    out: List[str] = []

    def add(value: str) -> None:
        value = value.strip(_WRAPPERS)
        if value and value not in out:
            out.append(value)

    text = str(raw or "")
    add(text)
    for recipient in _RECIPIENT.findall(text):
        add(_NAMESPACE.sub("", recipient))
    # Template tokens split the name from trailing junk; every piece is a candidate.
    pieces = [p for p in _SPECIAL_TOKEN.split(_TAG.sub(" ", text)) if p.strip(_WRAPPERS)]
    for piece in pieces or [text]:
        piece = _CALL_SUFFIX.sub("", piece.strip(_WRAPPERS))
        add(piece)
        add(_NAMESPACE.sub("", piece))
        # "create_data commentary": the first word is the name.
        first = piece.strip(_WRAPPERS).split()
        if first:
            add(first[0])
            add(_NAMESPACE.sub("", first[0]))
    return out


@dataclass
class ToolNameResolution:
    name: Optional[str]                    # the tool to run, or None
    repaired: bool = False                 # True when ``name`` differs from what the model sent
    candidates: List[str] = field(default_factory=list)  # several matched: not guessed


def resolve_tool_name(requested: str, available: Iterable[str]) -> ToolNameResolution:
    """The offered tool ``requested`` unambiguously names, if any."""
    offered = [n for n in dict.fromkeys(available) if n]
    if requested in offered:
        return ToolNameResolution(name=requested)
    by_key: dict = {}
    for name in offered:
        by_key.setdefault(_key(name), set()).add(name)
    matches: set = set()
    for variant in _variants(requested):
        if variant in offered:
            matches.add(variant)
            continue
        matches |= by_key.get(_key(variant), set())
    if len(matches) == 1:
        return ToolNameResolution(name=next(iter(matches)), repaired=True)
    return ToolNameResolution(name=None, candidates=sorted(matches))


def closest_tool_names(requested: str, available: Iterable[str], limit: int = 5) -> List[str]:
    """Offered names nearest to ``requested`` (for a refusal), best first."""
    offered = [n for n in dict.fromkeys(available) if n]
    keys = {}
    for name in offered:
        keys.setdefault(_key(name), name)
    probes = [_key(v) for v in _variants(requested)] or [_key(str(requested))]
    scored: dict = {}
    for probe in probes:
        for match in difflib.get_close_matches(probe, list(keys), n=limit, cutoff=0.6):
            ratio = difflib.SequenceMatcher(None, probe, match).ratio()
            scored[keys[match]] = max(scored.get(keys[match], 0.0), ratio)
    return [n for n, _ in sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))][:limit]
