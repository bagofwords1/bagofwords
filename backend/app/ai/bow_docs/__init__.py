"""BOW's own documentation, searchable by the agent (the ``bow_help`` tool).

``docs.jsonl`` is a snapshot of docs.bow.ai that the Docker build downloads
(``scripts/sync_bow_docs.py``; not committed), so help needs no network and
matches the running release. This module splits its pages into sections and
ranks them with BM25. No DB, no settings: who may use it is decided in
``app.ai.bow_help``.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.ai.context.keyword_match import STOPWORDS
from app.utils.stem import stem

SNAPSHOT = Path(__file__).parent / "docs.jsonl"
BASE_URL = "https://docs.bow.ai/"

_HEADING = re.compile(r"^(#{2,4})\s+(.+?)\s*#*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_WORD = re.compile(r"[a-z0-9]+")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MARKUP = re.compile(r"[*`>#|\\]+|:?-{3,}:?|\[!\w+\]")

# The product's name is on every page: it says nothing about which one is meant.
_STOP = STOPWORDS | {"bow", "please", "there", "into", "using", "use", "does", "about"}

# Lists of links to other pages: they match everything and answer nothing.
_LINK_LISTS = {"related", "next steps", "see also"}
# The page for a question that is only about the product ("what is BOW?").
_OVERVIEW = "introduction"

# How much a query word counts by where it is found.
_TITLE_WEIGHT = 4
_HEADING_WEIGHT = 5
_DESCRIPTION_WEIGHT = 2
_K1 = 1.4
_B = 0.6
# One page may not fill the results with its own sections.
_PER_PAGE = 2


@dataclass(frozen=True)
class Section:
    path: str          # page path, "using-bow/broadcasts"
    title: str         # page title
    description: str
    heading: str       # "" for the text above the first heading
    trail: str         # parent heading, "" at the top level
    anchor: str
    text: str

    @property
    def id(self) -> str:
        return f"{self.path}#{self.anchor}" if self.anchor else self.path

    @property
    def url(self) -> str:
        return BASE_URL + self.id


@dataclass(frozen=True)
class Page:
    path: str
    title: str
    description: str
    sections: Tuple[Section, ...]

    @property
    def url(self) -> str:
        return BASE_URL + self.path


def _token(word: str) -> str:
    # The final e goes too, so schedule, scheduled and scheduling are one word.
    word = stem(word)
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


def _tokens(text: str) -> List[str]:
    return [_token(w) for w in _WORD.findall((text or "").lower()) if len(w) > 1 and w not in _STOP]


def _slug(heading: str) -> str:
    """The anchor docs.bow.ai gives a heading."""
    text = _MARKUP.sub("", _LINK.sub(r"\1", heading)).lower()
    return re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", text).strip())


def _plain(heading: str) -> str:
    return re.sub(r"[*`\\]+", "", _LINK.sub(r"\1", heading)).strip()


def _split(page: dict) -> Page:
    base = {"path": page["path"], "title": _plain(page["title"]), "description": page.get("description") or ""}
    sections: List[Section] = []
    heading = trail = anchor = parent = ""
    lines: List[str] = []
    seen: Counter = Counter()
    fenced = False

    def flush():
        text = "\n".join(lines).strip()
        # A heading with nothing under it is only a parent of the next ones.
        if text:
            sections.append(Section(heading=heading, trail=trail, anchor=anchor, text=text, **base))

    for line in page["body"].splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        match = None if fenced else _HEADING.match(line)
        if not match:
            lines.append(line)
            continue
        flush()
        lines = []
        heading = _plain(match[2])
        level = len(match[1])
        if level == 2:
            parent = heading
        trail = parent if level > 2 else ""
        slug = _slug(match[2])
        seen[slug] += 1
        anchor = slug if seen[slug] == 1 else f"{slug}-{seen[slug]}"
    flush()
    return Page(sections=tuple(sections), **base)


class DocsIndex:
    def __init__(self, pages: List[Page]):
        self.pages: Dict[str, Page] = {p.path: p for p in pages}
        self.sections: List[Section] = [
            s for p in pages for s in p.sections if s.heading.lower() not in _LINK_LISTS]
        self._freq: List[Counter] = []
        self._length: List[int] = []
        document_freq: Counter = Counter()
        for s in self.sections:
            freq = Counter(_tokens(s.text))
            for text, weight in (
                (s.title, _TITLE_WEIGHT), (s.heading, _HEADING_WEIGHT),
                (s.trail, 1), (s.path.replace("/", " "), 1),
                (s.description, _DESCRIPTION_WEIGHT if not s.anchor else 0),
            ):
                if weight:
                    for token in _tokens(text):
                        freq[token] += weight
            self._freq.append(freq)
            self._length.append(sum(freq.values()))
            document_freq.update(freq.keys())
        n = len(self.sections)
        self._average = (sum(self._length) / n) if n else 1.0
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in document_freq.items()}

    def search(self, query: str, limit: int = 5) -> List[Section]:
        """The best sections for ``query``, best first; [] when no word of it
        is in the docs, or the only ones that are say little about it."""
        wanted = list(dict.fromkeys(_tokens(query)))
        if not wanted:
            overview = self.pages.get(_OVERVIEW)
            # Not for a query in another script, which has no words to match.
            about_bow = bool(query) and query.isascii() and bool(_WORD.search(query.lower()))
            return list(overview.sections[:_PER_PAGE]) if overview and about_bow else []
        known = [t for t in wanted if t in self._idf]
        if not known:
            return []
        scored = []
        for i, freq in enumerate(self._freq):
            score = matched = 0.0
            norm = _K1 * (1 - _B + _B * self._length[i] / self._average)
            for token in known:
                f = freq.get(token, 0)
                if f:
                    matched += 1
                    score += self._idf[token] * f * (_K1 + 1) / (f + norm)
            # A section about all of the question beats one that repeats a word.
            if matched and matched / len(wanted) >= 0.34:
                scored.append((score * (0.4 + 0.6 * matched / len(wanted)), -i))
        scored.sort(reverse=True)
        out: List[Section] = []
        per_page: Counter = Counter()
        for _score, negative in scored:
            section = self.sections[-negative]
            if per_page[section.path] < _PER_PAGE:
                per_page[section.path] += 1
                out.append(section)
                if len(out) == limit:
                    break
        return out

    def find(self, ref: str) -> Tuple[Optional[Page], Optional[Section]]:
        """The page, and the section if named, for "path", "path#anchor" or a
        full docs.bow.ai link. An unknown anchor gives the page alone."""
        ref = (ref or "").strip()
        if ref.startswith(BASE_URL):
            ref = ref[len(BASE_URL):]
        path, _, anchor = ref.partition("#")
        path = path.strip("/").removesuffix(".md").removesuffix(".mdx")
        page = self.pages.get(path)
        section = next((s for s in page.sections if s.anchor == anchor), None) if page and anchor else None
        return page, section


def snippet(text: str, query: str, size: int = 220) -> str:
    """The passage of ``text`` that has most of the query, as plain text."""
    plain = re.sub(r"\s+", " ", _MARKUP.sub("", _LINK.sub(r"\1", text))).strip()
    if len(plain) <= size:
        return plain
    wanted = set(_tokens(query))
    words = [(m.start(), _token(m.group())) for m in _WORD.finditer(plain.lower())]
    hits = [(at, w) for at, w in words if w in wanted]
    start = 0
    if hits:
        start = max((at for at, _ in hits), key=lambda at: len({w for o, w in hits if at <= o < at + size}))
        # Back up to the start of the sentence when it is close.
        sentence = max(plain.rfind(". ", 0, start), plain.rfind(": ", 0, start))
        start = sentence + 2 if sentence >= 0 and start - sentence < 80 else max(0, plain.rfind(" ", 0, max(0, start - 30)) + 1)
    cut = plain[start:start + size]
    if start + size < len(plain):
        cut = cut.rsplit(" ", 1)[0] + "…"
    return ("…" if start else "") + cut


def available() -> bool:
    """Whether this install has the docs (a dev checkout may not)."""
    return SNAPSHOT.is_file()


def read_index(path: Path) -> DocsIndex:
    lines = path.read_text(encoding="utf-8").splitlines()
    return DocsIndex([_split(json.loads(line)) for line in lines if line])


@lru_cache(maxsize=1)
def load_index() -> DocsIndex:
    """The shipped docs, parsed once per process (call off the event loop)."""
    return read_index(SNAPSHOT)
