"""Citation markers in an answer: ``{{cite:<visualization id>}}``.

The planner marks a finding with the result it came from by appending
``{{cite:<id>}}`` right after the sentence, where ``<id>`` is a visualization
id from an earlier ``create_data`` result, or a saved query materialized by
``describe_entity`` (the first 8 characters are enough).

The marker is stored in the answer as written. What a reader sees depends on
where the answer is shown:

* the web report and the shared link turn it into a numbered chip that
  previews and opens the cited result (``frontend/composables/useCitations.ts``
  mirrors the grammar here);
* a chat channel has no chip to render, so ``footnote_citations`` rewrites the
  markers to ``[1]``, ``[2]`` … and appends one line per source;
* anywhere else the text leaves the product as plain text, ``strip_citations``
  removes them;
* the completions API returns the text as written, with the sources its
  markers name listed beside it (``resolve_citations``: the ``citations``
  field and the ``completion.citations`` stream event), so a caller can
  render them its own way. A request with ``prompt.citations = false`` gets
  no markers at all: the planner is not asked to write them.

A marker that names nothing in the report is dropped, never shown: a made-up
citation must not read as a source.

A file the agent read (``read_file``) is a source too: ``{{cite:<file id>}}``,
optionally with the page the finding is on, ``{{cite:<file id> page="23"}}``.
A chat footnote names the file and the cited pages (``[2] report.pdf, p. 23``).

``{{show:<visualization id>}}`` is the sibling marker for a figure: on a line
of its own, it places the result itself (its chart or table) in the answer on
the web report (``frontend/components/markdown/ChatFigure.vue``). Every other
surface has no figure to draw, so it is removed there, together with the line
it stood on; the sentence around it already carries the finding.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy import select

# Shortest id prefix accepted: the first UUID group.
MIN_ID_CHARS = 8

# The marker, with the horizontal whitespace before it: removing a marker must
# not leave "revenue grew ." behind.
# Optional attributes (``page="23"``) are part of the marker.
_ATTRS = r"((?:\s+[a-z]+\s*=\s*(?:\"[^\"{}]*\"|[0-9A-Za-z-]+))*)"
CITATION_RE = re.compile(r"[ \t]*\{\{\s*cite\s*:\s*([0-9A-Za-z-]{1,64})" + _ATTRS + r"\s*\}\}")
_PAGE_ATTR_RE = re.compile(r"\bpage\s*=\s*\"?\s*(\d{1,5})\s*\"?")
_CODE_FENCE_RE = re.compile(r"(```.*?```)", re.DOTALL)
# A figure marker and the blank line it leaves when removed.
# Also absorbs the wrapping a model sometimes adds: `{{show:…}}`, ({{show:…}}).
# Optional attributes (``highlight="USA"``) are part of the marker.
FIGURE_RE = re.compile(
    r"[ \t]*(?:\(\s*)?`?\{\{\s*show\s*:\s*([0-9A-Za-z-]{1,64})(?:\s+[a-z]+\s*=\s*(?:\"[^\"{}]*\"|[0-9A-Za-z-]+))*\s*\}\}`?(?:\s*\))?[ \t]*"
)
# Citations and figures in one pass, so they share one numbering in reading order.
_ANY_MARKER_RE = re.compile(f"{CITATION_RE.pattern}|{FIGURE_RE.pattern}")
_EMPTY_LINES_RE = re.compile(r"\n{3,}")


def _strip_figures(prose: str) -> str:
    """Remove figure markers, tidying only where each one stood: a marker named
    mid-sentence must not leave "the chart is above ." behind, and a marker on
    a line of its own must not leave an empty paragraph."""
    if "show" not in prose:
        return prose
    out = FIGURE_RE.sub("\x00", prose)
    out = re.sub(r"[ \t]*\x00[ \t]*(?=[.,;:!?])", "", out)
    out = re.sub(r"(?m)^[ \t]*\x00[ \t]*$", "", out)
    out = out.replace("\x00", " ")
    return _EMPTY_LINES_RE.sub("\n\n", out)


def _key(raw: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (raw or "").lower())


def _outside_code(text: str, convert) -> str:
    """Apply ``convert`` to prose only: a fenced block is quoted, not cited."""
    parts = _CODE_FENCE_RE.split(text)
    return "".join(p if i % 2 else convert(p) for i, p in enumerate(parts))


def cited_ids(text: Optional[str]) -> List[str]:
    """Ids as written in ``text``'s markers, in order, without repeats."""
    seen: Dict[str, None] = {}
    for part_index, part in enumerate(_CODE_FENCE_RE.split(text or "")):
        if part_index % 2:
            continue
        for match in _ANY_MARKER_RE.finditer(part):
            seen.setdefault(match.group(1) or match.group(3), None)
    return list(seen)


def strip_citations(text: Optional[str]) -> Optional[str]:
    """``text`` with every citation and figure marker removed."""
    if not text or "{{" not in text:
        return text
    return _outside_code(text, lambda prose: _strip_figures(CITATION_RE.sub("", prose)))


def match_citation(raw: str, candidates: Iterable[str]) -> Optional[str]:
    """The one candidate id ``raw`` names — in full or by its leading
    characters — or None when it names none, or more than one."""
    key = _key(raw)
    if len(key) < MIN_ID_CHARS:
        return None
    hits = [c for c in dict.fromkeys(str(c) for c in candidates if c) if _key(c).startswith(key)]
    return hits[0] if len(hits) == 1 else None


# Footnote label for a source without a title, per locale.
_FALLBACK_LABELS = {"en": "Result", "es": "Resultado", "he": "תוצאה"}


def fallback_source_label(text: Optional[str], org_locale: Optional[str] = None) -> str:
    """The untitled-source label in the answer's language: its script decides
    (Hebrew answers get Hebrew), otherwise the org locale, then English."""
    from app.services.teams_status_strings import status_locale

    return _FALLBACK_LABELS.get(status_locale(strip_citations(text), org_locale)) or _FALLBACK_LABELS["en"]


# Page abbreviation in a footnote, per locale (``report.pdf, p. 23``).
_PAGE_LABELS = {"en": "p.", "es": "p.", "he": "עמ'"}


def cited_page(attrs: Optional[str]) -> Optional[int]:
    """The page a marker's attributes name (``page="23"``), or None."""
    match = _PAGE_ATTR_RE.search(attrs or "")
    if not match:
        return None
    page = int(match.group(1))
    return page if page >= 1 else None


def footnote_citations(
    text: Optional[str],
    sources: Dict[str, str],
    fallback_label: str = "Result",
    file_ids: Optional[Iterable[str]] = None,
    page_label: str = "p.",
    aliases: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """Rewrite markers for a surface that renders plain text.

    ``sources`` maps a visualization id (or a file id) to its title. Each cited
    source gets a number in order of first mention; its markers become ``[n]``
    and one ``[n] Title`` line per source is appended. Markers that match no
    source are removed. Without any valid citation the text is returned bare.

    A source in ``file_ids`` is a file the agent read: its footnote also names
    the pages its citations point at (``[2] report.pdf, p. 3, 23``).
    ``aliases`` maps another id of a source to the id it is listed under (a
    file read is reachable by several ids, and is still one footnote).

    A figure (``{{show:…}}``) has nothing to draw here, so it becomes a
    citation of the paragraph it belongs to — the one it was named in, or the
    paragraph before it when it stood on its own line — and its source joins
    the footnotes like any other.
    """
    if not text or "{{" not in text:
        return text
    numbers: Dict[str, int] = {}
    files = {str(f) for f in (file_ids or ())}
    alias_of = {str(k): str(v) for k, v in (aliases or {}).items() if str(k) != str(v)}
    pages: Dict[str, List[int]] = {}

    def number_for(raw: str, attrs: Optional[str] = None) -> Optional[int]:
        key = _key(raw)
        if len(key) < MIN_ID_CHARS:
            return None
        # Several ids of one file still name one source.
        hits = {
            alias_of.get(c, c)
            for c in list(sources.keys()) + list(alias_of.keys())
            if _key(c).startswith(key)
        }
        source_id = hits.pop() if len(hits) == 1 else None
        if not source_id or source_id not in sources:
            return None
        page = cited_page(attrs) if source_id in files else None
        if page and page not in pages.setdefault(source_id, []):
            pages[source_id].append(page)
        return numbers.setdefault(source_id, len(numbers) + 1)

    def replace(match: "re.Match[str]") -> str:
        if match.group(1) is not None:
            n = number_for(match.group(1), match.group(2))
            return f" [{n}]" if n else ""
        n = number_for(match.group(3))
        return f"\x00{n}\x00" if n else "\x00\x00"

    def convert(prose: str) -> str:
        marked = _ANY_MARKER_RE.sub(replace, prose)
        if "\x00" not in marked:
            return marked
        out: list = []
        for para in re.split(r"\n{2,}", marked):
            refs = [r for r in re.findall(r"\x00(\d*)\x00", para) if r]
            body = re.sub(r"[ \t]*\x00\d*\x00[ \t]*(?=[.,;:!?])", "", para)
            body = re.sub(r"[ \t]*\x00\d*\x00[ \t]*", " ", body).strip()
            if body:
                out.append(body + "".join(f" [{r}]" for r in refs if f"[{r}]" not in body))
            elif out:
                # A figure on its own line cites the paragraph before it.
                out[-1] += "".join(f" [{r}]" for r in refs if f"[{r}]" not in out[-1])
        # Keep the whitespace that joins this prose to a code fence around it.
        lead = marked[: len(marked) - len(marked.lstrip())]
        trail = marked[len(marked.rstrip()):]
        return lead + "\n\n".join(out) + trail

    body = _outside_code(text, convert)
    if not numbers:
        return body
    # Several pages of one file cited in a row read as one reference.
    body = re.sub(r"( \[(\d+)\])(?: \[\2\])+", r"\1", body)

    def label(source_id: str) -> str:
        title = (sources.get(source_id) or "").strip() or fallback_label
        cited = sorted(pages.get(source_id) or [])
        return f"{title}, {page_label} {', '.join(str(p) for p in cited)}" if cited else title

    lines = [f"[{number}] {label(source_id)}" for source_id, number in numbers.items()]
    return body.rstrip() + "\n\n" + "\n".join(lines)


async def report_citation_sources(db, report_id: Optional[str], text: Optional[str]) -> Dict[str, str]:
    """The ``{visualization id: title}`` a text's markers can resolve against:
    the visualizations of this report only, so a citation never reaches into
    another report. Empty (and no query) when the text cites nothing."""
    if not report_id or not cited_ids(text):
        return {}
    from app.models.visualization import Visualization

    rows = (await db.execute(
        select(Visualization.id, Visualization.title).where(Visualization.report_id == str(report_id))
    )).all()
    return {str(row[0]): (row[1] or "") for row in rows}


# Agent tools whose result is a file the answer can cite (frontend mirror:
# isFileReadCall in useCitations.ts): a file the agent read, whose cited pages
# count, and the files a sandbox run saved, which nothing read — a page cited
# on one of those is not trusted until a read of the same file joins it. A
# browser screenshot is a picture, so it has no pages either.
FILE_READ_TOOLS = ("read_file",)
SANDBOX_RUN_TOOLS = ("run_in_sandbox",)
SCREENSHOT_TOOLS = ("browser_vision",)
_ID_RE = re.compile(r"^[0-9A-Za-z-]{8,64}$")


def file_read_ids(arguments: Optional[dict], result: Optional[dict]) -> List[str]:
    """The ids a citation of one ``read_file`` call may use: the id the agent
    read, the session copy it was given, and the file the viewer opens."""
    arguments = arguments if isinstance(arguments, dict) else {}
    result = result if isinstance(result, dict) else {}
    preview = result.get("preview") if isinstance(result.get("preview"), dict) else {}
    out: List[str] = []
    for value in (arguments.get("file_id"), result.get("session_file_id"), preview.get("file_id")):
        value = str(value or "")
        if _ID_RE.match(value) and value not in out:
            out.append(value)
    return out


def sandbox_artifacts(result: Optional[dict]) -> List[Tuple[str, str]]:
    """``(file id, name)`` of each file a sandbox run saved."""
    artifacts = result.get("artifacts") if isinstance(result, dict) else None
    out: List[Tuple[str, str]] = []
    for a in artifacts if isinstance(artifacts, list) else []:
        file_id = str((a or {}).get("file_id") or "") if isinstance(a, dict) else ""
        if _ID_RE.match(file_id):
            out.append((file_id, str(a.get("name") or "").rsplit("/", 1)[-1]))
    return out


def screenshot_file(result: Optional[dict]) -> Optional[Tuple[str, str]]:
    """``(file id, name)`` of a browser screenshot, named after the page it
    shows (its title, else its host), or None when nothing was captured."""
    result = result if isinstance(result, dict) else {}
    file_id = str(result.get("screenshot_file_id") or "")
    if not _ID_RE.match(file_id):
        return None
    name = str(result.get("title") or "").strip()
    if not name:
        try:
            name = urlsplit(str(result.get("url") or "")).hostname or ""
        except ValueError:
            name = ""
    return file_id, name


async def report_file_sources(db, report_id: Optional[str]) -> Dict[str, Dict[str, str]]:
    """``{"aliases": {id: canonical id}, "names": {canonical id: file name},
    "read": {canonical id: canonical id}}`` for every file the agent read, a
    sandbox run saved or a browser screenshot captured in this report (``read``
    holds the ones that were read):
    each read is reachable by any id a citation may use (see file_read_ids),
    and all of them lead to one id per file, so one file is one footnote."""
    if not report_id:
        return {}
    from app.models.agent_execution import AgentExecution
    from app.models.tool_execution import ToolExecution

    rows = (await db.execute(
        select(ToolExecution.tool_name, ToolExecution.arguments_json, ToolExecution.result_json)
        .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
        .where(
            AgentExecution.report_id == str(report_id),
            ToolExecution.tool_name.in_(FILE_READ_TOOLS + SANDBOX_RUN_TOOLS + SCREENSHOT_TOOLS),
            ToolExecution.status == "success",
        )
    )).all()
    aliases: Dict[str, str] = {}
    names: Dict[str, str] = {}
    read: set = set()
    for tool_name, arguments, result in rows:
        if tool_name in SANDBOX_RUN_TOOLS + SCREENSHOT_TOOLS:
            shot = screenshot_file(result) if tool_name in SCREENSHOT_TOOLS else None
            for file_id, name in ([shot] if shot else sandbox_artifacts(result)):
                canonical = aliases.setdefault(file_id, file_id)
                if name and not names.get(canonical):
                    names[canonical] = name
            continue
        ids = file_read_ids(arguments, result)
        if not ids:
            continue
        canonical = next((aliases[i] for i in ids if i in aliases), ids[0])
        for file_id in ids:
            aliases.setdefault(file_id, canonical)
        read.add(canonical)
        name = str(result.get("file_name") or "") if isinstance(result, dict) else ""
        if name and not names.get(canonical):
            names[canonical] = name
    # Only a file something read has pages a citation can name.
    return {"aliases": aliases, "names": names, "read": {k: k for k in read}}


def resolve_citations(
    texts: Iterable[Optional[str]],
    sources: Dict[str, str],
    file_ids: Optional[Iterable[str]] = None,
    aliases: Optional[Dict[str, str]] = None,
    read_file_ids: Optional[Iterable[str]] = None,
) -> List[dict]:
    """The sources one message's markers name, as structured data for an API
    caller: one entry per source, numbered in order of first mention across
    ``texts`` (the message's blocks, in order) — the numbers the web report
    shows on its chips.

    ``sources`` maps a visualization id or a file id to its title; ``file_ids``
    are the ones that are files; ``aliases`` maps another id of a file to the
    id it is listed under; ``read_file_ids`` are the files the agent read,
    the only ones whose cited pages are kept (see report_file_sources).

    Each entry: ``number``, ``type`` ("visualization" | "file"), ``id`` (the
    full id), ``title``, ``marker_ids`` (each id as written in a marker that
    names this source, so a caller can find its markers in the text),
    ``pages`` (pages cited on a file, ascending) and ``shown`` (a
    ``{{show:…}}`` figure of it is in the text). A marker that names nothing,
    or more than one source, is left out, as everywhere else.
    """
    files = {str(f) for f in (file_ids or ())}
    read = {str(f) for f in (read_file_ids or ())}
    alias_of = {str(k): str(v) for k, v in (aliases or {}).items() if str(k) != str(v)}
    candidates = list(sources.keys()) + list(alias_of.keys())
    entries: Dict[str, dict] = {}

    def resolve(raw: str) -> Optional[str]:
        key = _key(raw)
        if len(key) < MIN_ID_CHARS:
            return None
        hits = {alias_of.get(c, c) for c in candidates if _key(c).startswith(key)}
        source_id = hits.pop() if len(hits) == 1 else None
        return source_id if source_id in sources else None

    for text in texts:
        if not text or "{{" not in text:
            continue
        for part_index, part in enumerate(_CODE_FENCE_RE.split(text)):
            if part_index % 2:
                continue
            for match in _ANY_MARKER_RE.finditer(part):
                is_figure = match.group(1) is None
                raw = match.group(3) if is_figure else match.group(1)
                source_id = resolve(raw)
                if not source_id:
                    continue
                entry = entries.get(source_id)
                if entry is None:
                    is_file = source_id in files
                    entry = entries[source_id] = {
                        "number": len(entries) + 1,
                        "type": "file" if is_file else "visualization",
                        "id": source_id,
                        "title": (sources.get(source_id) or "").strip() or None,
                        "marker_ids": [],
                        "pages": [],
                        "shown": False,
                    }
                if raw not in entry["marker_ids"]:
                    entry["marker_ids"].append(raw)
                if is_figure:
                    entry["shown"] = True
                if source_id in read:
                    page = cited_page(match.group(0))
                    if page and page not in entry["pages"]:
                        entry["pages"].append(page)
    for entry in entries.values():
        entry["pages"].sort()
    return list(entries.values())


async def report_citation_index(db, report_id: Optional[str]) -> Dict[str, object]:
    """Everything resolve_citations needs for one report, in two queries:
    ``{"sources", "file_ids", "aliases", "read_file_ids"}``. Visualizations
    and files of this report only, so a citation never reaches another."""
    if not report_id:
        return {"sources": {}, "file_ids": [], "aliases": {}, "read_file_ids": []}
    from app.models.visualization import Visualization

    rows = (await db.execute(
        select(Visualization.id, Visualization.title).where(Visualization.report_id == str(report_id))
    )).all()
    sources: Dict[str, str] = {str(row[0]): (row[1] or "") for row in rows}
    files = await report_file_sources(db, report_id)
    names = (files or {}).get("names") or {}
    # A file is listed under its canonical id, which every alias leads to.
    file_ids = set((files or {}).get("aliases", {}).values()) | set(names)
    for file_id in file_ids:
        sources.setdefault(file_id, names.get(file_id) or "")
    return {
        "sources": sources,
        "file_ids": sorted(file_ids),
        "aliases": (files or {}).get("aliases") or {},
        "read_file_ids": sorted(((files or {}).get("read") or {}).keys()),
    }


async def _report_org_locale(db, report_id: Optional[str]) -> Optional[str]:
    """The report's org locale, or None."""
    if not report_id:
        return None
    from app.dependencies import _locale_from_org
    from app.models.organization import Organization
    from app.models.report import Report

    org = (await db.execute(
        select(Organization).join(Report, Report.organization_id == Organization.id)
        .where(Report.id == str(report_id))
    )).scalar_one_or_none()
    return _locale_from_org(org) if org is not None else None


async def channel_text(db, report_id: Optional[str], text: Optional[str]) -> Optional[str]:
    """An answer as a chat channel should receive it: citations as footnotes.

    The lookup runs in its own session, never the caller's: a failed query
    must not leave the caller's session in a failed transaction for the rest
    of its send loop. ``db`` is kept for the call signature. Never raises —
    a lookup failure falls back to the text without markers.
    """
    if not text or "{{" not in text or not cited_ids(text):
        return strip_citations(text)
    sources: Dict[str, str] = {}
    files: Dict[str, Dict[str, str]] = {}
    org_locale: Optional[str] = None
    try:
        from app.dependencies import async_session_maker

        async with async_session_maker() as own_db:
            sources = await report_citation_sources(own_db, report_id, text)
            try:
                files = await report_file_sources(own_db, report_id)
            except Exception:
                files = {}
            try:
                org_locale = await _report_org_locale(own_db, report_id)
            except Exception:
                org_locale = None
    except Exception:
        sources = {}
    names = (files or {}).get("names") or {}
    merged = dict(sources)
    for file_id, name in names.items():
        merged.setdefault(file_id, name)
    from app.services.teams_status_strings import status_locale

    locale = status_locale(strip_citations(text), org_locale)
    return footnote_citations(
        text, merged,
        fallback_label=fallback_source_label(text, org_locale),
        file_ids=((files or {}).get("read") or {}).keys(),
        page_label=_PAGE_LABELS.get(locale) or _PAGE_LABELS["en"],
        aliases=(files or {}).get("aliases") or {},
    )
