"""read_file agent tool — read a file from a file-based data source."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, AsyncIterator, Dict, Optional, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEndEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.file_tools import ReadDocumentInput, ReadFileInput, ReadFileOutput
from app.data_sources.clients.base import Capability

from app.data_sources.clients._bi_file_text import is_bi_ext
from app.data_sources.clients._cad_file import STEP_EXTS, is_cad_ext
from app.data_sources.clients._document_text import (
    DOC_EXTS,
    doc_text_is_usable,
    doc_text_looks_garbled,
)
from app.data_sources.clients._email_text import (
    EMAIL_EXTS,
    absolutize_attachment_ids,
    split_attachment_id,
)
from app.data_sources.clients._file_source_common import DocumentText, GlobScopeError, payload_name

from . import _file_cache
from ._read_budget import end_at_line, fit_read
from ._file_tool_common import (
    EmailAttachmentClient,
    SessionFileClient,
    allow_llm_see_data,
    attach_drive_file_to_session,
    attached_file_connections,
    audit_file_access_denied,
    describe_file_connections,
    is_picture_name,
    persist_source_document,
    read_source_bytes,
    render_file_images,
    render_file_payload,
    render_pdf_pages_images,
    resolve_file_client,
    resolve_session_file,
)

logger = logging.getLogger(__name__)

# Session file ids are uuid4 (File.id). Connector ids never are: Graph items are
# opaque base32 tokens ('01LZCX…'), network_dir/S3 ids are paths. The shape is
# what lets a failed session lookup tell "stale/foreign attachment" (report it)
# apart from "the model pasted a list_files id" (route it to the connection).
_SESSION_FILE_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def _looks_like_session_file_id(file_id: str) -> bool:
    return bool(_SESSION_FILE_ID_RE.match(str(file_id or "").strip()))


# The planner consumes the OBSERVATION, not the tool output — so the content a
# read is supposed to deliver to the model must be rendered into
# observation.details (bounded), or the model sees only a summary line and
# rationally concludes the read returned nothing (then re-reads in a loop).
# Past observations are compacted to "N chars" by ObservationContextBuilder,
# so only the latest read pays this context cost in full.
# How much of a read is shown is _read_budget.fit_read; a table's inline rows
# keep a small cap, because they are for inspection (analysis goes through
# create_data with the session file).
_TABULAR_DETAILS_MAX_CHARS = 8000

# Default page for a windowed read when the model omits `length`. The same
# figure as DEFAULT_WINDOW_BYTES in network_dir_client / s3_client (1 MiB), so
# the fallback's character windows default like the native byte windows do.
# Defined here rather than imported: those modules pull in the whole connector
# stack, and the tool must not depend on one connector to page another.
_WINDOW_DEFAULT_LENGTH = 1024 * 1024

# Largest CAD file fetched a second time just to show its picture. Assemblies
# run well past the document preview cap, and only the picture is kept.
_CAD_SOURCE_MAX_BYTES = 100 * 1024 * 1024


def _is_native_window(obj: Any) -> bool:
    """True when a client answered an offset/length read with its own window
    dict (network_dir / S3 `_read_window`); every other payload is the whole
    file, because the client ignored the window kwargs."""
    return isinstance(obj, dict) and "content" in obj


def _window_text_of(payload: Any) -> str | None:
    """The text a NON-windowed read of this payload would show the model, so
    character windows page exactly what a whole read renders: extracted text
    for documents, CSV for a DataFrame, a JSON dump for a dict/list, the string
    itself for text. None for a binary with no text layer (a scanned PDF, a
    picture) — there is nothing to page."""
    if isinstance(payload, dict) and payload.get("__note_page__"):
        payload = payload.get("text") or ""
    if isinstance(payload, (bytes, bytearray)):
        return None
    # Unbounded caps: windowing IS the bound. render_file_payload is the single
    # place that decides how each payload type reads, so the slice can never
    # disagree with a whole-file read of the same file.
    rendered = render_file_payload(
        name="", payload=payload, max_rows=1 << 62, max_chars=1 << 62,
    )
    if rendered.get("content_type") == "tabular":
        return rendered.get("csv") or ""
    text = rendered.get("text")
    return text if isinstance(text, str) else ""


def _char_window(text: str, offset: int, length: int | None) -> dict[str, Any]:
    """Slice `text[offset:offset+length]` in CHARACTERS and return the same
    dict shape as the native byte windows (`_read_window`), plus `unit`.

    Exactly the slice, no newline snapping: `next_cursor` is always
    `offset + length`, so a model that fires fixed-stride windows in parallel
    (offset 4000, 12000, 20000 with length 8000 — observed in the feedback
    loop) reads the text contiguously. The native byte windows snap back to
    the last newline, and with parallel fixed-stride reads that left the
    tail of every window unread. A split line costs the model nothing; a
    silent gap costs it the content. An offset at or past the end is an
    empty window at EOF, not an error.
    """
    window = int(length) if length else _WINDOW_DEFAULT_LENGTH
    total = len(text)
    offset = max(0, int(offset))
    content = text[offset:offset + window]
    end = offset + len(content)
    eof = end >= total
    return {
        "content": content,
        "encoding": "text",
        "offset": offset,
        "length": len(content),
        "next_cursor": None if eof else end,
        "total_size": total,
        "eof": eof,
        "unit": "chars",
    }


def _display_path(file_id: str, session_client=None) -> str:
    """Human-readable location for the expanded UI: the upload filename for
    session files, the source-relative path for path-addressed connectors
    (network_dir/S3 ids ARE paths). '' for opaque provider ids (Graph)."""
    if session_client is not None:
        return getattr(session_client, "display_name", "") or ""
    fid = str(file_id or "")
    leaf = fid.rsplit("/", 1)[-1]
    if "/" in fid or "." in leaf:
        return fid
    return ""


def _doc_ext(name: str) -> str:
    """Lowercase extension of a path-or-name string ('' when none)."""
    leaf = str(name or "").rsplit("/", 1)[-1]
    return leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""


def _name_from_path_id(file_id: str) -> str:
    """Basename of a path-shaped file id ('logs/app/web.log' → 'web.log');
    '' for opaque provider ids (no slash and no dot in the leaf)."""
    fid = str(file_id or "")
    leaf = fid.rsplit("/", 1)[-1]
    if ("/" in fid or "." in leaf) and leaf:
        return leaf
    return ""


def _materialized_name(file_id: str, ext: str) -> str:
    """Display name for a connector file materialized to local disk.

    This used to be f"{file_id}.{ext}", which for a path-addressed connector
    (network_dir, S3 — their ids ARE paths) produced "sales.csv.csv". That was
    invisible while connector files were orphaned; now that they are
    report-linked the name reaches the model's file context, and the model
    reads it back as a file id: "read_file failed: File not found:
    sales.csv.csv". Use the source's own leaf name, adding the extension only
    when it is genuinely missing (opaque provider ids have none).
    """
    leaf = str(file_id or "").rsplit("/", 1)[-1] or f"file.{ext}"
    return leaf if leaf.lower().endswith(f".{ext}") else f"{leaf}.{ext}"


def _sheet_keys(file_id: str, sheet: Optional[str]) -> "tuple[str, str]":
    """(cache/session ref, display-name id) for a read of one workbook sheet.

    A workbook is one file but several reads: sheet 2 must not be served the
    cached render of sheet 1, nor overwrite sheet 1's session file (rows are
    keyed by connection + source ref). The default read (no `sheet`) keeps the
    bare file id, so existing cache entries and session files stay valid.
    """
    if not sheet or not str(sheet).strip():
        return file_id, file_id
    label = str(sheet).strip().replace("/", "_").replace("\\", "_")
    return f"{file_id}#sheet={sheet}", f"{file_id} - {label}"


def _parse_page_range(value: str) -> "Optional[tuple]":
    """'3' → (3, 3); '10-15' → (10, 15). None for anything malformed."""
    try:
        raw = str(value).strip()
        if "-" in raw:
            a, b = raw.split("-", 1)
            first, last = int(a.strip()), int(b.strip())
        else:
            first = last = int(raw)
        if first < 1 or last < first:
            return None
        return (first, last)
    except (ValueError, TypeError):
        return None


# Sheet names listed in one observation line. Workbooks with hundreds of tabs
# exist; the full list is still in the output's `sheets`.
_MAX_SHEETS_LISTED = 50


def _sheets_summary(sheet: Optional[str], sheets: Optional[list]) -> str:
    """One line telling the model which sheet it got and which others exist —
    the observation is all it reads, so the list must be here, not only in
    the output."""
    if not sheets:
        return ""
    total = len(sheets)
    pos = f"{sheets.index(sheet) + 1} of {total}" if sheet in sheets else f"of {total}"
    if total == 1:
        return f'sheet "{sheet}" (the workbook\'s only sheet)'
    shown = ", ".join(f'"{n}"' for n in sheets[:_MAX_SHEETS_LISTED])
    if total > _MAX_SHEETS_LISTED:
        shown += f", … (+{total - _MAX_SHEETS_LISTED} more in `sheets`)"
    return (
        f'sheet "{sheet}" ({pos}); workbook sheets: {shown} — '
        f'read another with the same file_id plus sheet="<name>"'
    )


def _grep_hint(file_id: str | None, connection_id: str | None) -> str:
    """How to look things up in a file too long to read whole: grep it."""
    target = f'file_ids=["{file_id}"]' if file_id else "file_ids=[<this file>]"
    if connection_id:
        target += f', connection_id="{connection_id}"'
    return (
        f"to FIND specific entries (names, keys, definitions) grep instead of paging: "
        f"grep_files({target}, pattern=\"keyword1|keyword2\", ignore_case=true, after=3)"
    )


def _next_offset(output: Dict[str, Any], shown: str, byte_windows: bool) -> int:
    """Where a windowed read continues after ``shown``, in the window's unit.

    Extracted text pages in characters. Text files on sources with native
    windows page in raw bytes, so the offset is the bytes of ``shown``. Where
    the bytes behind it are not known (a parsed JSON or table, undecodable
    bytes) this is a position that repeats some text, never one that skips it.
    """
    if not byte_windows:
        return len(shown)
    if output.get("content_type") != "text":
        return 0
    return len(shown) if "\ufffd" in shown else len(shown.encode("utf-8", "replace"))


def _content_details(
    output: Dict[str, Any],
    *,
    runtime_ctx: Dict[str, Any] | None = None,
    max_chars: int | None = None,
    file_id: str | None = None,
    connection_id: str | None = None,
    byte_windows: bool = False,
) -> str:
    """Bounded, model-facing excerpt of a read's content with an honest
    trailer: how to continue first, then what else can be done."""
    body = output.get("text") if output.get("text") is not None else output.get("csv")
    if not isinstance(body, str) or not body:
        return ""
    tabular = output.get("content_type") == "tabular"
    cap = _TABULAR_DETAILS_MAX_CHARS if tabular else None
    shown = fit_read(body, runtime_ctx, max_chars=min(filter(None, (cap, max_chars)), default=None))
    partial = len(shown) < len(body) or bool(output.get("truncated"))
    if not partial:
        return shown
    shown = end_at_line(shown, more=True)
    if tabular:
        size = f"{len(shown):,} chars of a table with {output.get('row_count') or 'more'} rows"
    else:
        total = max(int(output.get("total_chars") or 0), len(body))
        size = f"{len(shown):,} of {total:,} chars"
    # Name the id to page with: with only session_file_id in sight, the model
    # paged with THAT id plus the connection_id (a provider 404). A file in
    # this conversation's <files> block has no connection_id to repeat.
    same = "the same file_id and connection_id" if connection_id else "the same file_id (no connection_id)"
    sfid = output.get("session_file_id")
    offset = _next_offset(output, shown, byte_windows)
    if output.get("pages_shown"):
        # Offsets count from the start of the document, not of these pages.
        how = f"call this tool again with {same} and a page_range of fewer pages"
    else:
        how = (
            f"call this tool again with {same} and offset={offset}"
            + (" (not the session_file_id)" if sfid else "") + ", then follow next_cursor until eof"
        )
    bits = [f"PARTIAL: showing the first {size}. To read the rest, {how}, before answering from the whole file"]
    if sfid:
        bits.append(f"full file is attached as session_file_id={sfid} (use inspect_data to analyze it)")
    if output.get("text") is not None:
        bits.append(_grep_hint(file_id, connection_id))
    return shown + "\n[" + "; ".join(bits) + "]"


def _fit_window(window: Dict[str, Any], runtime_ctx: Dict[str, Any] | None) -> Dict[str, Any]:
    """Shorten a text window to what the model can be shown, moving its cursor
    with it, so ``next_cursor`` is always the end of what was seen."""
    content = window.get("content")
    if window.get("encoding", "text") != "text" or not isinstance(content, str):
        return window
    shown = fit_read(content, runtime_ctx)
    if len(shown) == len(content):
        return window
    shown = end_at_line(shown, more=True)
    length = len(shown) if window.get("unit") == "chars" else len(shown.encode("utf-8"))
    return {
        **window, "content": shown, "length": length,
        "next_cursor": int(window.get("offset") or 0) + length, "eof": False,
        "not_shown_until": window.get("next_cursor") or window.get("total_size"),
    }


def _build_preview(output: Dict[str, Any], *, preview_file_id: Optional[str],
                   first_image_mime: Optional[str] = None,
                   source_is_image: bool = False) -> Dict[str, Any]:
    """The UI contract for this read (see ReadFilePreview).

    A DOCUMENT always beats its page renders: when a scanned PDF is rasterized
    so a vision model can read it, the user is still shown the real PDF opened
    at the page in question, not the PNG the model saw. `preview_file_id` is
    only ever passed when it holds the ORIGINAL bytes.

    Every branch returns the SAME keys — the frontend reads this as a fixed
    shape, so an absent id must be an explicit null, not a missing field.
    """
    preview: Dict[str, Any] = {
        "kind": "none",
        "file_id": None,
        "mime": None,
        "target_page": None,
        "pages_total": output.get("pages_total"),
        "image_file_ids": None,
        "truncated": False,
        # True when the images are page RENDERS of a document, not the source
        # picture itself. The card auto-shows real pictures (they ARE the
        # content) but keeps derived galleries — a lossy rasterized stand-in —
        # collapsed behind a click.
        "derived": False,
    }

    # page_range reports "10-15"; the viewer opens at the first of them.
    target_page = None
    shown = output.get("pages_shown")
    if shown:
        try:
            target_page = int(str(shown).split("-", 1)[0])
        except (TypeError, ValueError):
            target_page = None

    if preview_file_id and _doc_ext(output.get("file_name") or "") == "pdf":
        preview.update({
            "kind": "pdf",
            "file_id": preview_file_id,
            "mime": "application/pdf",
            "target_page": target_page or 1,
        })
        return preview

    if preview_file_id and _doc_ext(output.get("file_name") or "") in STEP_EXTS:
        preview.update({"kind": "model", "file_id": preview_file_id, "mime": "model/step"})
        return preview

    image_ids = output.get("image_file_ids") or []
    if image_ids:
        pages_total = preview["pages_total"]
        preview.update({
            "kind": "image",
            "file_id": image_ids[0],
            "mime": first_image_mime or "image/png",
            "image_file_ids": image_ids,
            # Renders are capped (render_file_images max_pages), so a gallery
            # showing fewer pages than the document has must say so.
            "truncated": bool(pages_total and len(image_ids) < pages_total),
            # A picture source stays "the picture" even when the id points at
            # a normalized re-encode; only document rasters count as derived.
            # A CAD file's picture is the one its author saved in it.
            "derived": not source_is_image and not is_cad_ext(_doc_ext(output.get("file_name") or "")),
        })
        return preview

    ct = output.get("content_type")
    if ct == "tabular":
        preview.update({"kind": "table", "truncated": bool(output.get("truncated"))})
    elif ct in ("text", "json"):
        preview.update({"kind": "text", "truncated": bool(output.get("truncated"))})
    return preview


class ReadFileTool(Tool):
    # Capability the resolved connection must expose. Overridden by ReadEmailTool
    # so the same read/materialize path backs a mailbox (READ_EMAIL) as well.
    _required_capability = Capability.READ_FILE
    _start_noun = "file"
    _operation_name = "read_file"
    # Whether a connector read is kept with the report as a session file (so
    # inspect_data / create_data can analyse it). Message reads (read_email,
    # read_chat_thread) turn this off: a mailbox or Teams thread read with the
    # user's own token must not leave a copy that anyone the report is shared
    # with could open.
    _keep_session_copy = True

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="read_file",
            description=(
                "Read a file from a file-based connection (Files & Directories, S3, "
                "SharePoint, OneDrive, Google Drive) AND attach it to the current "
                "conversation as a session file. USE THIS — not inspect_data — "
                "whenever you need to analyze a file that came from list_files or "
                "search_files. Tabular files (CSV, Excel, Google Sheets) are "
                "returned as CSV plus a `session_file_id` you can pass to "
                "inspect_data / create_data / read_excel_as_csv exactly like an "
                "uploaded file. Text/JSON content (and a CSV head) is shown to you "
                "directly in the result, up to what fits your context — trust it; the "
                "same read will return the same content, so never re-issue an "
                "identical read. The inline rows are for INSPECTION — checking "
                "shape, column names, and example values. Do NOT compute over "
                "them by hand: any count, sum, average, group-by or 'how many X' "
                "goes through create_data with this result's `session_file_id`, "
                "even when the file looks small enough to tally by eye. Counting "
                "rows in your head is where wrong answers come from. "
                "A file too long to show whole ends with a PARTIAL note: unless "
                "the part you need is already there, keep reading from the offset "
                "it gives until `eof` before you answer — this works on "
                "EVERY connection and on conversation attachments (`unit` says "
                "whether the offsets are bytes or characters; pass `next_cursor` "
                "as the next offset; leave `length` out to get as much as fits). "
                "For one specific PDF page, page_range is more precise. "
                "CAD files read as an outline: SOLIDWORKS (.sldprt, .sldasm, .slddrw) "
                "gives custom properties, material, components with quantities, saved "
                "tables and feature dimensions, plus its saved picture; STEP (.step, "
                ".stp) gives part names, structure and overall size, and the user can "
                "turn it in 3D. "
                "Binary files with no text return their size only. "
                "Email files (.eml, .msg) read as headers + body + an "
                "'Attachments' list; each attachment is a sub-file with its own "
                "file_id of the form `<email file id>#att:<index>:<filename>` — "
                "pass that id to read_file (same connection_id) to read the "
                "attachment like any file of its type (PDF text, CSV rows, …). "
                "Attachment ids are understood by read_file ONLY: to analyze an "
                "attachment with inspect_data / create_data, read it first and "
                "use the `session_file_id` that read returns. "
                "EXCEPTION — garbled text: if a document's extracted text comes "
                "back as unreadable symbol soup / mojibake (broken font encoding), "
                "do NOT try to interpret it; re-issue the same read with "
                "as_images=true to see the actual pages as images."
            ),
            category="research",
            input_schema=self.input_model.model_json_schema(),
            output_schema=ReadFileOutput.model_json_schema(),
            idempotent=True,
            timeout_seconds=60,
            tags=["files", "sharepoint", "onedrive", "drive", "read"],
            requires_capability="read_file",
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ReadDocumentInput if self._operation_name == "read_file" else ReadFileInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ReadFileOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        data = self.input_model(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={
            "title": f"Reading {self._start_noun} {data.file_id}",
            "connection_id": data.connection_id,
        })

        # An email attachment id (`<parent>#att:<i>:<name>`) resolves through
        # its PARENT: the email is looked up and read exactly as if it had been
        # named itself, so the parent's scope / permission checks are the
        # attachment's too. Split once here; the ladder below sees the parent.
        parent_file_id, attachment_chain = split_attachment_id(data.file_id)

        # Resolution ladder: the report's OWN file space first (uploads /
        # attach_file results — only when no connection was named; explicit
        # beats implicit), then the attached file connections. One verb, two
        # sources, identical read semantics.
        session_file = None
        if not (data.connection_id or "").strip():
            session_file = resolve_session_file(runtime_ctx, parent_file_id)
            if session_file is None:
                # Not in the report's own space. The overwhelmingly common cause
                # is a file-source id carried straight from list_files/search_files
                # with connection_id left empty — so when the agent has exactly one
                # file connection, read from it instead of failing. Access is NOT
                # assumed: resolve_file_client re-checks that this user can reach
                # the data source (and that it declares the capability) exactly as
                # it does for an explicitly named connection.
                fallback = self._implicit_connection(runtime_ctx, parent_file_id)
                if fallback is None:
                    yield self._fail_read(data, self._unresolved_error(runtime_ctx, parent_file_id))
                    return
                client, err = await resolve_file_client(
                    runtime_ctx, str(fallback.id), self._required_capability
                )
                if err:
                    yield self._fail_read(data, self._kms_client_error(runtime_ctx, str(fallback.id), err) or err)
                    return
                # Own the choice: the cache key, the output and the UI all read
                # connection_id, and a blank one would misreport a connector read
                # as a conversation attachment.
                data.connection_id = str(fallback.id)
                logger.info(
                    "%s: '%s' matched no session file; reading it from the agent's "
                    "only file connection %s (%s).",
                    self._operation_name, data.file_id, fallback.id, fallback.name,
                )
            else:
                client = SessionFileClient(session_file)
        else:
            client, err = await resolve_file_client(
                runtime_ctx, data.connection_id, self._required_capability
            )
            if err:
                err = self._kms_client_error(runtime_ctx, data.connection_id, err) or err
                yield ToolEndEvent(type="tool.end", payload={
                    "output": {
                        "success": False,
                        "connection_id": data.connection_id,
                        "file_id": data.file_id,
                        "error": err,
                    },
                    "observation": {"summary": err, "success": False},
                })
                return

        if attachment_chain:
            # Every read below goes through the parent's own raw-bytes path
            # first and then the same typed-read pipeline as any file of the
            # attachment's extension (see EmailAttachmentClient). The result
            # is a NEW file as far as the conversation is concerned — even
            # when the parent is an upload, the attachment's bytes/derivative
            # must be materialized on their own, not echoed as the email's id.
            client = EmailAttachmentClient(client, parent_file_id, attachment_chain)
            session_file = None

        # Windowed (ranged) read. Two routes to ONE contract (a window dict:
        # content/encoding/offset/length/next_cursor/total_size/eof):
        #   native   — network_dir / S3 answer offset/length themselves with a
        #              raw BYTE window, no parsing, no attaching (unit "bytes");
        #   fallback — every other connector (SharePoint, Graph drives, Google
        #              Drive, Documentum, mailboxes, notes) ignores the window
        #              kwargs and returns the whole file. The tool then renders
        #              it exactly as a normal read would (extracted document
        #              text, CSV, JSON, the string) and slices CHARACTERS
        #              (unit "chars"). Before this fallback those connectors
        #              answered "does not support windowed reads", and a long
        #              SharePoint document was unreadable past the 4,000-char
        #              observation cap of a whole-file read.
        # Neither route attaches or caches: paging is the lazy-read mode.
        if data.offset is not None:
            # A native byte window of a rich document (pdf/docx/pptx — a
            # network_dir file or a chat upload, which SessionFileClient serves
            # through NetworkDirClient) is a slice of the container: base64, or
            # PDF/OOXML syntax that happens to decode as text. Neither is the
            # document. When the name says document up front, skip the byte
            # route and page the EXTRACTED text (one whole read, no window
            # kwargs). Opaque ids (Graph) carry no name here, but those
            # connectors have no byte route to skip.
            pre_name = (
                getattr(client, "display_name", None) if session_file is not None
                else _name_from_path_id(data.file_id)
            ) or ""
            try:
                if _doc_ext(pre_name) in DOC_EXTS:
                    window = await client.aread_file(data.file_id, sheet=data.sheet)
                else:
                    window = await client.aread_file(
                        data.file_id, offset=data.offset, length=data.length, sheet=data.sheet
                    )
            except Exception as e:
                if isinstance(e, GlobScopeError):
                    await audit_file_access_denied(runtime_ctx, data.connection_id, data.file_id, str(e))
                    err = str(e)
                else:
                    from app.ai.tools.implementations._file_tool_common import friendly_tool_error as _fte
                    _cn = getattr(getattr(client, "_bow_connection", None), "name", "") or ""
                    err = _fte(f"{self._operation_name} (windowed)", _cn, e)
                yield ToolEndEvent(type="tool.end", payload={
                    "output": {
                        "success": False,
                        "connection_id": data.connection_id,
                        "file_id": data.file_id,
                        "error": err,
                    },
                    "observation": {"summary": err, "success": False},
                })
                return
            # The connector-supplied name (DocumentText/NamedBytes carry one
            # for opaque ids) beats the pre-call guess.
            window_name = pre_name if session_file is not None else payload_name(window, pre_name or data.file_id)
            if not _is_native_window(window):
                text = _window_text_of(window)
                if text is None:
                    yield self._fail_read(
                        data,
                        f"{window_name} has no text layer to page with offset/length "
                        "(scanned/image-only document or a picture). Read it with "
                        "as_images=true to see the pages, or attach_file to keep the "
                        "original in the conversation.",
                    )
                    return
                window = _char_window(text, data.offset, data.length)
            window = _fit_window(window, runtime_ctx)
            unit = window.get("unit") or "bytes"
            enc = window.get("encoding", "text")
            output = {
                "success": True,
                "connection_id": data.connection_id,
                "file_id": data.file_id,
                "windowed": True,
                "unit": unit,
                "path": _display_path(data.file_id, client if session_file is not None else None) or None,
                "content_type": "text" if enc == "text" else "binary",
                "text": window.get("content"),
                "encoding": enc,
                "next_cursor": None if window.get("eof") else window.get("next_cursor"),
                "total_size": window.get("total_size"),
                "eof": window.get("eof"),
                "byte_count": window.get("length") if unit == "bytes" else None,
            }
            end_pos = window.get("total_size") if window.get("eof") else window.get("next_cursor")
            pos = f"{window.get('offset')}–{end_pos}"
            total = window.get("total_size")
            summary = (
                f"Read window {pos} of {total} {unit} from {data.file_id}"
                + (" (eof)" if window.get("eof") else "")
            )
            if unit == "chars":
                summary += " — offsets are CHARACTERS of the extracted text"
                if _doc_ext(window_name) == "pdf":
                    summary += "; page_range reads a specific PDF page more precisely"
            observation: Dict[str, Any] = {"summary": summary, "success": True}
            # Ship the window text itself — paging through a file is useless
            # to the model if only the cursor arithmetic arrives.
            if enc == "text" and allow_llm_see_data(runtime_ctx):
                details = window.get("content") or ""
                if not window.get("eof"):
                    # A model that asked for a larger window steps by the
                    # length it asked for, and skips what was left out here.
                    left_out = window.get("not_shown_until")
                    gap = (
                        f"this window was SHORTENED: {unit} {window.get('next_cursor')}–{left_out} "
                        "were NOT shown, and a read starting later than that skips them; "
                    ) if left_out else ""
                    details += (
                        f"\n[PARTIAL: {gap}continue from offset={window.get('next_cursor')} "
                        f"(the file ends at {window.get('total_size')} {unit}); "
                        f"{_grep_hint(data.file_id, data.connection_id)}]"
                    )
                observation["details"] = details
            yield ToolEndEvent(type="tool.end", payload={
                "output": output,
                "observation": observation,
            })
            return

        # Page-range (document) read: extract ONLY the requested PDF pages.
        # Like the windowed path: no parsing beyond the range, no attach, no
        # cache — this is the lazy-read mode for large documents.
        if data.page_range is not None:
            rng = _parse_page_range(data.page_range)
            if rng is None:
                yield self._fail_read(
                    data, f"Invalid page_range {data.page_range!r} — use '3' or '10-15' (1-based)."
                )
                return
            try:
                paged = await client.aread_file(data.file_id, page_range=rng)
            except Exception as e:
                if isinstance(e, GlobScopeError):
                    await audit_file_access_denied(runtime_ctx, data.connection_id, data.file_id, str(e))
                    yield self._fail_read(data, str(e))
                else:
                    yield self._fail_read(
                        data, f"{self._operation_name} (page_range) failed: {e}"
                    )
                return
            if not isinstance(paged, dict) or not paged.get("__doc_pages__"):
                yield self._fail_read(
                    data, "This connection does not support page_range reads."
                )
                return
            shown = f"{paged.get('first')}-{paged.get('last')}"
            # Bytes and name the client carried over from the fetch it already
            # made (see the __doc_pages__ contract). Absent for network_dir,
            # which extracts straight from disk — there the fallback re-read is
            # local and free.
            paged_raw = paged.get("raw")
            paged_name = paged.get("name") or None

            # Scanned/image-only pages (no usable text), glyph-soup extractions
            # (text came back but it's garbled — subset font with a broken
            # ToUnicode map), or an explicit as_images request — rasterize the
            # REQUESTED pages for a vision model instead of returning an
            # empty/garbage read (the page-level analogue of the whole-file
            # vision fallback below).
            model = runtime_ctx.get("model")
            if (
                (
                    data.as_images
                    or not doc_text_is_usable(paged.get("text"))
                    or doc_text_looks_garbled(paged.get("text"))
                )
                and model and getattr(model, "supports_vision", False)
                and allow_llm_see_data(runtime_ctx)
            ):
                import asyncio as _asyncio

                raw_bytes = paged_raw
                try:
                    if raw_bytes is None:
                        raw = await _asyncio.to_thread(client.read_raw_bytes, data.file_id)
                        raw_bytes = raw[0] if isinstance(raw, tuple) else raw
                    imgs, total = render_pdf_pages_images(raw_bytes, rng[0], rng[1])
                except Exception:
                    imgs, total = [], paged.get("pages_total")
                if imgs:
                    reason = (
                        "as_images requested" if data.as_images
                        else "garbled text layer" if doc_text_is_usable(paged.get("text"))
                        else "no extractable text"
                    )
                    # Keep the ORIGINAL document so the UI can open it at the
                    # page that was read. The page PNGs stay vision-only — they
                    # ride the observation as base64 and are NOT materialized
                    # (attach_images=False), so paging through a long PDF can't
                    # mint a File row per page.
                    source_file_id = await persist_source_document(
                        runtime_ctx, client, data.file_id,
                        connection_id=data.connection_id,
                        session_file=session_file,
                        raw_bytes=raw_bytes,
                        raw_name=paged_name,
                    )
                    # source_file_id reaches the UI via preview_file_id only.
                    # As session_file_id it would be a raw PDF advertised to
                    # the model as inspect_data/read_excel_as_csv input — a
                    # guaranteed parse failure.
                    output, observation = await self._finalize(
                        data, runtime_ctx,
                        rendered={"content_type": "binary", "pages_shown": shown,
                                  "file_name": paged_name},
                        session_file_id=None,
                        image_pngs=[png for png, _mtype in imgs],
                        pages_total=total,
                        cached=False,
                        source_name=(
                            getattr(client, "display_name", None)
                            if session_file is not None else None
                        ),
                        attach_images=False,
                        summary_note=reason,
                        preview_file_id=source_file_id,
                    )
                    yield ToolEndEvent(type="tool.end", payload={
                        "output": output, "observation": observation,
                    })
                    return

            # Same deal for a text page read: the slice goes to the model, the
            # whole document is kept so the card can open it at that page.
            # Deliberately no cache write — the cache key carries no page
            # dimension, so storing a slice under the whole-file key would
            # later be served back as the entire file.
            source_file_id = await persist_source_document(
                runtime_ctx, client, data.file_id,
                connection_id=data.connection_id,
                session_file=session_file,
                raw_bytes=paged_raw,
                raw_name=paged_name,
            )
            output, observation = await self._finalize(
                data, runtime_ctx,
                rendered={
                    "content_type": "text",
                    "text": paged.get("text") or "",
                    "pages_total": paged.get("pages_total"),
                    "pages_shown": shown,
                    "file_name": paged_name,
                },
                session_file_id=None,
                image_pngs=[],
                pages_total=paged.get("pages_total"),
                cached=False,
                source_name=(
                    getattr(client, "display_name", None)
                    if session_file is not None else None
                ),
                preview_file_id=source_file_id,
            )
            yield ToolEndEvent(type="tool.end", payload={
                "output": output, "observation": observation,
            })
            return

        # ------------------------------- content cache -------------------------
        # Skip re-download / re-extract / re-render for an UNCHANGED file. Only
        # for system-identity, glob-enforced connections (never per-user OAuth: a
        # shared cache could serve content past an ACL). file_version is a cheap,
        # scope-enforced probe (raises for an off-scope id), so a cache hit stays
        # access-checked. No cheap version → skip caching, read live.
        conn_obj = getattr(client, "_bow_connection", None)
        per_user = bool(
            conn_obj is not None
            and getattr(conn_obj, "auth_policy", None) == "user_required"
            and "oauth" in (getattr(conn_obj, "allowed_user_auth_modes", None) or [])
        )
        sheet_ref, sheet_name_id = _sheet_keys(data.file_id, data.sheet)
        version = None
        # The cache is keyed on the connection the client was actually built
        # for, never on the id string the model supplied (which resolves
        # forgivingly and is not unique to a connection).
        cache_conn_id = str(conn_obj.id) if getattr(conn_obj, "id", None) else None
        # Session files are already local + immutable — the connector cache
        # buys nothing and its keying assumes a connection id.
        if not per_user and session_file is None and cache_conn_id:
            try:
                version = await client.afile_version(data.file_id)
            except GlobScopeError as e:
                await audit_file_access_denied(runtime_ctx, data.connection_id, data.file_id, str(e))
                yield self._fail_read(data, str(e))
                return
            except Exception:
                version = None

        # An explicit as_images read must bypass the cache read: the cached
        # entry may be a pre-escalation text render (possibly garbled) and
        # serving it back would defeat the model's explicit request. The fresh
        # image render then overwrites the entry below.
        if version and not data.as_images:
            cached = _file_cache.read(cache_conn_id, sheet_ref, version)
            # Never serve a TRUNCATED render from cache: the cached text is
            # frozen at the caps of whichever call populated it, so (a) a
            # retry asking for more (bigger max_chars/max_rows) would get the
            # same clipped content back, and (b) _persist_rendered_session
            # would re-materialize the session file from the clipped text,
            # poisoning downstream analysis (inspect_data / write_csv) with a
            # fraction of the file. Truncated renders read live instead.
            if cached and (cached.get("rendered") or {}).get("truncated"):
                cached = None
            if cached:
                rendered = cached.get("rendered") or {}
                session_file_id = None if not self._keep_session_copy else await self._persist_rendered_session(
                    runtime_ctx, data.file_id, rendered,
                    source_ref=sheet_ref, name_id=sheet_name_id,
                    connection_id=getattr(data, "connection_id", None))
                # The cached entry carries the source's real name (opaque Graph
                # ids have none of their own), which is what says whether there
                # is a document worth showing.
                cached_name = rendered.get("file_name") or _name_from_path_id(data.file_id)
                if _doc_ext(cached_name or "") == "pdf":
                    # A cache hit means file_version matched, so a copy already
                    # kept for THIS report is still faithful — reuse it with no
                    # fetch. The content cache is shared across reports, so a
                    # report seeing this file for the first time still fetches.
                    preview_file_id = await persist_source_document(
                        runtime_ctx, client, data.file_id,
                        connection_id=data.connection_id,
                        session_file=session_file,
                        reuse_existing=True,
                    )
                else:
                    preview_file_id = None
                output, observation = await self._finalize(
                    data, runtime_ctx, rendered=rendered, session_file_id=session_file_id,
                    image_pngs=cached.get("image_bytes") or [], pages_total=cached.get("pages_total"),
                    cached=True, preview_file_id=preview_file_id,
                    byte_windows=getattr(client, "native_byte_windows", None) is True,
                )
                yield ToolEndEvent(type="tool.end", payload={"output": output, "observation": observation})
                return

        try:
            payload = await client.aread_file(data.file_id, sheet=data.sheet)
        except Exception as e:
            if isinstance(e, GlobScopeError):
                await audit_file_access_denied(runtime_ctx, data.connection_id, data.file_id, str(e))
                err = str(e)
            else:
                from app.ai.tools.implementations._file_tool_common import friendly_tool_error as _fte
                _cn = getattr(getattr(client, "_bow_connection", None), "name", "") or ""
                err = _fte(self._operation_name, _cn, e)
            yield self._fail_read(data, err)
            return

        # The connector handed us the source bytes alongside the extracted text
        # (DocumentText), from the one and only fetch. Captured here because the
        # garbled-text escalation below reassigns `payload`. Re-downloading a
        # 20 MB object from S3/SharePoint just to render a preview is not an
        # acceptable cost, so this is the ONLY place the bytes come from.
        source_raw = getattr(payload, "raw", None)
        source_raw_mime = getattr(payload, "mime", "") or None

        # Note pages (OneNote) are text PLUS embedded media. The images are
        # separate Graph resources, not bytes inside the payload, so — unlike
        # every other source — they cannot be recovered by re-rendering the
        # payload later. The client hands both over at once and we split them
        # here: text goes through the normal render path, images ride the
        # existing vision channel via `prerendered`.
        note_images: list = []
        note_path: Optional[str] = None
        if isinstance(payload, dict) and payload.get("__note_page__"):
            note_images = list(payload.get("images") or [])
            # A OneNote page id is an opaque Graph token, so without the path
            # the tool card reads "Read 1-69cc87…". The client already knows
            # the page's `Notebook/Section/Page` path — surface it as the
            # display name.
            note_path = payload.get("path") or None
            payload = payload.get("text") or ""

        # Dispatch on the file's real NAME. Opaque provider ids (Graph) carry no
        # extension, so without the connector-supplied name a scanned PDF from
        # SharePoint reached the renderer unidentifiable and never rendered —
        # and the output carried no file_name for the UI to key off either.
        render_name = (
            getattr(client, "display_name", None) if session_file is not None
            else payload_name(payload, data.file_id)
        )
        rendered = render_file_payload(
            name=render_name, payload=payload,
            max_rows=data.max_rows, max_chars=data.max_chars,
        )
        # An email's rendered text lists its attachments with ids the
        # extractor could only write relative to a placeholder (it knows the
        # file's NAME, not its connector id). Substitute the id this read was
        # made with, in both what the model sees and what gets materialized.
        if (
            rendered.get("content_type") == "text"
            and _doc_ext(render_name) in EMAIL_EXTS
            and isinstance(payload, str)
        ):
            rendered["text"] = absolutize_attachment_ids(rendered["text"], data.file_id)
            payload = DocumentText(
                absolutize_attachment_ids(str(payload), data.file_id),
                raw=source_raw, name=payload_name(payload, ""), mime=source_raw_mime,
            )

        # Garbled-text escalation for rich documents. Extraction can "succeed"
        # while producing glyph soup (subset-font PDF with a broken/missing
        # ToUnicode map: renders fine, extracts as symbol salad) — a length
        # gate can't catch that. When the extracted text looks garbled, or the
        # model explicitly asked with as_images, re-fetch the ORIGINAL bytes
        # and reshape this read as binary so the vision path renders the pages.
        # Every DOC_EXTS format qualifies now that render_file_images routes
        # docx/pptx through LibreOffice; previously this was PDF-only, so
        # as_images on a Word file was silently a no-op.
        garble_note: Optional[str] = None
        # Images rendered during escalation, reused below rather than rendered
        # twice — a LibreOffice conversion is far too expensive to repeat.
        prerendered: Optional[tuple] = None
        if note_images:
            # Normalize to PNG through the same renderer everything else uses —
            # a page can embed jpeg/gif/bmp, and the vision blocks below are
            # declared as image/png.
            model = runtime_ctx.get("model")
            if model and getattr(model, "supports_vision", False) and allow_llm_see_data(runtime_ctx):
                pngs = []
                for raw_img, img_name in note_images:
                    try:
                        imgs, _total = await asyncio.to_thread(
                            render_file_images, img_name, raw_img
                        )
                        pngs.extend(png for png, _m in imgs)
                    except Exception:
                        continue
                if pngs:
                    prerendered = (pngs, None)
        if (
            prerendered is None and rendered.get("content_type") == "text"
            and _doc_ext(render_name) in DOC_EXTS
            # A BI app file's outline is the whole readable content; it has
            # no pages to render for vision. A CAD file's picture is always
            # sent along with its outline (below).
            and not is_bi_ext(_doc_ext(render_name))
            and not is_cad_ext(_doc_ext(render_name))
        ):
            garbled = doc_text_looks_garbled(rendered.get("text"))
            if data.as_images or garbled:
                model = runtime_ctx.get("model")
                vision_ok = bool(
                    model and getattr(model, "supports_vision", False)
                    and allow_llm_see_data(runtime_ctx)
                )
                # The read already fetched the original bytes once (source_raw,
                # captured above) — S3/SharePoint/Drive carry them on the
                # DocumentText payload. Re-fetching here made every as_images /
                # garble escalation download the object a second time. Only
                # path-backed sources (network_dir returns plain str) fall back
                # to read_raw_bytes, where the re-read is a local file open.
                raw_bytes = None
                if vision_ok:
                    raw_bytes = source_raw
                    if raw_bytes is None and hasattr(client, "read_raw_bytes"):
                        try:
                            raw = await asyncio.to_thread(client.read_raw_bytes, data.file_id)
                            raw_bytes = raw[0] if isinstance(raw, tuple) else raw
                        except Exception:
                            raw_bytes = None
                # Render BEFORE discarding the text: conversion can fail (no
                # soffice, missing format filter, corrupt file), and dropping
                # readable text for a render that never materializes would be a
                # strictly worse read than the one we started with.
                imgs, total = [], None
                if raw_bytes is not None:
                    try:
                        rimgs, total = await asyncio.to_thread(
                            render_file_images, render_name, raw_bytes
                        )
                        imgs = [png for png, _mtype in rimgs]
                    except Exception:
                        imgs, total = [], None
                if imgs:
                    payload = raw_bytes
                    rendered = {
                        "file_name": rendered.get("file_name") or render_name,
                        "content_type": "binary",
                        "byte_count": len(raw_bytes),
                        "truncated": False,
                    }
                    prerendered = (imgs, total)
                    garble_note = (
                        "extracted text was garbled (broken font encoding) — showing pages as images"
                        if garbled else "as images (as_images requested)"
                    )
                elif garbled:
                    # No vision / render unavailable / raw fetch failed: keep the
                    # text — digits and layout may still carry signal — but mark
                    # it so the model doesn't treat it as a faithful read.
                    rendered["garbled"] = True

        cad = None
        if is_cad_ext(_doc_ext(render_name)) and rendered.get("content_type") == "text":
            cad = await self._cad_views(
                data, runtime_ctx, client, session_file=session_file, name=render_name, raw=source_raw)
            if cad["size_mm"] and not data.sheet:
                size = " x ".join(f"{v:.1f}" for v in cad["size_mm"])
                head, _, rest = rendered["text"].partition("\n")
                rendered["text"] = f"{head}\noverall size (X x Y x Z, approximate, measured on the 3D model): {size} mm\n{rest}"

        # Persist the file as a session attachment so the existing analysis
        # stack (inspect_data, read_excel_as_csv, create_data) can pick it up.
        # A session file is ALREADY in the space — echo its own id instead of
        # spawning a duplicate File row on every read.
        if session_file is not None:
            session_file_id = str(session_file.id)
        elif not self._keep_session_copy:
            session_file_id = None
        else:
            session_file_id = await _persist_session_file(
                runtime_ctx, file_id=data.file_id, payload=payload,
                source_ref=sheet_ref, name_id=sheet_name_id,
                connection_id=getattr(data, "connection_id", None),
            )

        # What the UI can actually open. A session file IS the upload, and a
        # binary read already persisted the real bytes — both are viewable as
        # they stand. A text-extracted document is the gap: its session file is
        # a .txt derivative, so keep the original alongside it, reusing the
        # bytes the read already fetched.
        if cad is not None:
            preview_file_id = cad["model_file_id"]
        elif session_file is not None or rendered.get("content_type") == "binary":
            preview_file_id = session_file_id
        elif _doc_ext(render_name) == "pdf":
            preview_file_id = await persist_source_document(
                runtime_ctx, client, data.file_id,
                connection_id=data.connection_id,
                raw_bytes=source_raw,
                raw_name=render_name,
                raw_mime=source_raw_mime or "application/pdf",
            )
        else:
            # Office documents need a LibreOffice conversion before a browser
            # can show them; that runs on demand, not on every read.
            preview_file_id = None

        # Vision fallback: a file that couldn't be turned into text (scanned /
        # image-based / CID-font PDF, or a picture) comes back as binary — render
        # its pages so a vision model can read it instead of an opaque blob.
        # Extension dispatch uses the DISPLAY name (a session file's id is a
        # bare UUID that would never match _RENDERABLE_IMAGE_EXTS).
        image_pngs, pages_total = [], None
        if cad is not None:
            image_pngs = cad["vision_images"]
        elif prerendered is not None:
            image_pngs, pages_total = prerendered
        elif rendered.get("content_type") == "binary":
            model = runtime_ctx.get("model")
            if model and getattr(model, "supports_vision", False) and allow_llm_see_data(runtime_ctx):
                try:
                    # Off the event loop: PDF rasterizing is CPU-bound and the
                    # Office path shells out to LibreOffice.
                    rendered_imgs, pages_total = await asyncio.to_thread(
                        render_file_images, render_name, payload
                    )
                    image_pngs = [png for png, _mtype in rendered_imgs]
                except Exception:
                    image_pngs, pages_total = [], None

        output, observation = await self._finalize(
            data, runtime_ctx, rendered=rendered, session_file_id=session_file_id,
            image_pngs=image_pngs, pages_total=pages_total, cached=False,
            byte_windows=getattr(client, "native_byte_windows", None) is True,
            source_name=(
                note_path
                or (getattr(client, "display_name", None) if session_file is not None else None)
            ),
            attach_images=(session_file is None and cad is None),
            preview_image_ids=cad["image_file_ids"] if cad else None,
            summary_note=garble_note,
            source_is_image=is_picture_name(render_name),
            # Only when session_file_id holds the ORIGINAL bytes: a session file
            # IS the upload, and a binary render persisted the real file. A
            # text/tabular connector read stored a .txt/.csv derivative instead,
            # which no viewer can open — that gap closes when connector
            # documents get their originals kept.
            preview_file_id=preview_file_id,
        )

        # Populate the cache. Skip un-rendered binary so a later vision-capable
        # read still gets its chance to render the pages, and skip TRUNCATED
        # renders — they're only valid for the caps of THIS call and would be
        # served verbatim to later calls asking for more (see the read-side
        # guard above).
        # CAD reads are not cached: their picture / 3D file belongs to the
        # report, and the outline takes milliseconds to read again.
        if (
            version
            and cad is None
            and output.get("content_type") in ("text", "tabular", "json", "images")
            and not output.get("truncated")
        ):
            cache_rendered = {
                k: v for k, v in output.items()
                if k not in ("success", "connection_id", "file_id", "session_file_id",
                             "image_file_ids", "preview")
            }
            _file_cache.write(
                cache_conn_id, sheet_ref, version,
                rendered=cache_rendered, image_pngs=image_pngs, pages_total=pages_total,
            )

        yield ToolEndEvent(type="tool.end", payload={"output": output, "observation": observation})

    async def _cad_views(self, data, runtime_ctx, client, *, session_file, name, raw) -> Dict[str, Any]:
        """What a CAD read can show besides its outline: the saved picture of a
        SOLIDWORKS file (for the user, and for a vision model), or the kept STEP
        file the UI draws in 3D, with its measured size. Best effort: a file
        with no picture or no solids still reads as text."""
        views: Dict[str, Any] = {
            "model_file_id": None, "image_file_ids": None, "vision_images": [], "size_mm": None}
        try:
            if raw is None:
                raw, _, _ = await read_source_bytes(client, data.file_id, max_bytes=_CAD_SOURCE_MAX_BYTES)
            if _doc_ext(name) in STEP_EXTS:
                from app.data_sources.clients._step_model import step_model_async

                model = await step_model_async(raw)
                if model is not None:
                    views["size_mm"] = model.size_mm
                    views["model_file_id"] = await persist_source_document(
                        runtime_ctx, client, data.file_id, connection_id=data.connection_id,
                        session_file=session_file, raw_bytes=raw, raw_name=name)
                return views
            from app.data_sources.clients._cad_file import solidworks_preview_from_bytes

            png = await asyncio.to_thread(solidworks_preview_from_bytes, raw)
            if not png:
                return views
            leaf = str(name).replace("\\", "/").rsplit("/", 1)[-1]
            picture = await attach_drive_file_to_session(
                runtime_ctx, filename=f"{leaf}.png", content_bytes=png, mime_type="image/png",
                connection_id=data.connection_id or None, source_ref=f"{data.file_id}#preview", analysis=False)
            views["image_file_ids"] = [picture] if picture else None
            model = runtime_ctx.get("model")
            if model and getattr(model, "supports_vision", False) and allow_llm_see_data(runtime_ctx):
                views["vision_images"] = [png]
        except Exception as e:
            logger.info("no CAD preview for %s: %s", data.file_id, e)
        return views

    def _cite_hint(self, file_id: str, session_file_id: Optional[str], output: Dict[str, Any]) -> str:
        """How the answer cites this file (app/ai/citations.py), told where the
        model reads the result — the planner rule alone was not enough for it
        to cite pages or show one. Surfaces that render no marker strip it."""
        if self._operation_name != "read_file":
            return ""
        from app.ai.citations import file_read_ids

        ids = file_read_ids({"file_id": file_id}, {"session_file_id": session_file_id})
        if not ids:
            return ""
        short = ids[0][:8]
        from app.data_sources.clients._document_text import PAGE_MARK_RE

        paged = bool(PAGE_MARK_RE.search(str(output.get("text") or "")))
        hint = f"cite a finding from it with {{{{cite:{short}}}}}"
        if paged:
            hint = f"cite a finding from it with {{{{cite:{short} page=\"N\"}}}}, N from the [page N] mark above it"
        if (output.get("preview") or {}).get("kind") in ("pdf", "image"):
            hint += f"; show a page to the reader with a line holding only {{{{show:{short}" + (' page=\"N\"' if paged else "") + "}}"
        return f"in your final chat answer (never in a doc or app), {hint}"

    def _implicit_connection(self, runtime_ctx: Dict[str, Any], file_id: str):
        """The connection to read `file_id` from when the model named none, or
        None when the id must be reported as unresolved.

        Only ever the agent's SINGLE attached file connection: with two or more,
        guessing could read the wrong source, so the error names them instead.
        A uuid4 id is a conversation-attachment id by construction — if it isn't
        in this report's space it is stale or from another report, and probing a
        connector with it would swap a precise error for a provider 404.
        """
        if _looks_like_session_file_id(file_id):
            return None
        attached = attached_file_connections(runtime_ctx)
        return attached[0][1] if len(attached) == 1 else None

    def _unresolved_error(self, runtime_ctx: Dict[str, Any], file_id: str) -> str:
        """Error for an id that resolved to nothing — written so the model's next
        move is a corrected call, not another list_files. The old text ended at
        'not a file attached to this conversation', which reads as 'your id is
        wrong'; re-listing returns the same id, so the agent could loop."""
        attached = attached_file_connections(runtime_ctx)
        if not attached:
            return (
                f"'{file_id}' is not a file attached to this conversation, and no "
                "file source is attached to this agent. Pass a file id from the "
                "<files> block. A repository path from MCP search is not a conversation file id: "
                "use that connector's get-file/content tool with the repository and path. "
                "Use read_file only for an actual returned file_id; do not retry the same unresolved path."
            )
        choices = describe_file_connections(attached)
        if _looks_like_session_file_id(file_id):
            return (
                f"'{file_id}' is not a file attached to this conversation (it may "
                "belong to another report). Pass a file id from the <files> block, "
                "or a file-source id from list_files/search_files together with "
                f"connection_id — attached source(s): {choices}."
            )
        return (
            f"'{file_id}' is not a file attached to this conversation — it looks "
            "like a file-source id. The id is probably fine: re-issue this SAME "
            f"{self._operation_name} call with connection_id set to the source it "
            f"came from. Do NOT re-run list_files. Attached source(s): {choices}."
        )

    def _kms_client_error(self, runtime_ctx: Dict[str, Any], connection_id: str, err: str) -> Optional[str]:
        """KMS Lighthouse only: the same client-build text list_files gives (Connect, or inactive)."""
        from .list_files import kms_client_error
        return kms_client_error(runtime_ctx, connection_id, self._operation_name, err)

    def _fail_read(self, data, err: str) -> ToolEndEvent:
        return ToolEndEvent(type="tool.end", payload={
            "output": {"success": False, "connection_id": data.connection_id,
                       "file_id": data.file_id, "error": err},
            "observation": {"summary": err, "success": False},
        })

    async def _finalize(self, data, runtime_ctx, *, rendered, session_file_id,
                        image_pngs, pages_total, cached, source_name=None,
                        attach_images=True, summary_note=None,
                        source_is_image=False, preview_file_id=None,
                        preview_image_ids=None, byte_windows=False):
        """Assemble the tool output + observation from a rendered payload and any
        page images. Shared by the fresh-read and cache-hit paths so both emit an
        identical shape. Materializes page images as session files (unless the
        source is itself a session file — attach_images=False) and, when the
        model supports vision, attaches them as observation image blocks.

        ``source_is_image`` says the SOURCE is a picture, not merely that it was
        rendered to one — see the image_file_ids fallback below.
        ``preview_file_id`` is the File id holding the ORIGINAL document, when
        one was kept; it is what lets the UI show a .pdf rather than a render.
        ``preview_image_ids`` are pictures the caller already stored for the UI."""
        output = {"success": True, "connection_id": data.connection_id, "file_id": data.file_id}
        output.update({k: v for k, v in (rendered or {}).items() if k != "_pages"})
        if output.get("file_name") is None:
            # Session files carry their upload name; path-shaped connector ids
            # (network_dir / s3) carry a human name — surface either so the UI
            # header isn't a truncated id. Opaque provider ids (Graph) stay
            # unset; the model-authored title covers those.
            derived = source_name or _name_from_path_id(data.file_id)
            if derived:
                output["file_name"] = derived
            else:
                output.pop("file_name", None)
        if not output.get("path"):
            p = source_name or _display_path(data.file_id)
            if p:
                output["path"] = p
        if session_file_id:
            output["session_file_id"] = session_file_id

        observation_images = None
        first_image_mime = None
        if image_pngs:
            import base64
            model = runtime_ctx.get("model")
            supports_vision = bool(model and getattr(model, "supports_vision", False))
            # A note page is text AND images: the images are embedded IN the
            # body, they don't replace it. Every other source that supplies
            # images has already been reshaped to `binary` (a page render
            # REPLACES the text), so keeping content_type=text here only
            # affects note-shaped reads — and without it the page body would be
            # dropped from the observation entirely, since only text/json/
            # tabular reads emit their content below.
            text_plus_images = output.get("content_type") == "text"
            if not text_plus_images:
                output["content_type"] = "images"
                output.pop("byte_count", None)
                output["pages_total"] = pages_total
            output["image_count"] = len(image_pngs)
            from app.ai.llm.image_utils import sniff_image_mime
            file_ids, blocks = [], []
            for i, png in enumerate(image_pngs):
                # Renders are PNG or JPEG (image_utils re-encodes heavy pages);
                # cached entries are bare bytes, so the mime comes from the
                # bytes themselves — a wrong declared media_type is a provider
                # 400.
                mime = sniff_image_mime(png)
                if first_image_mime is None:
                    first_image_mime = mime
                ext = "jpg" if mime == "image/jpeg" else "png"
                if attach_images:
                    fid = await attach_drive_file_to_session(
                        runtime_ctx, filename=f"{data.file_id}.p{i + 1}.{ext}",
                        content_bytes=png, mime_type=mime,
                    )
                    if fid:
                        file_ids.append(fid)
                if supports_vision:
                    blocks.append({"data": base64.b64encode(png).decode("utf-8"),
                                   "media_type": mime, "source_type": "base64"})
            if not attach_images and source_is_image and session_file_id:
                # The source image is already a session file — point back at it
                # instead of duplicating the bytes on every look. Gated on the
                # source actually BEING a picture: for a rendered document this
                # id is the .pdf/.docx itself, and handing it back as an image
                # id gives the UI a broken <img> and the model a wrong type.
                file_ids = [session_file_id]
            if file_ids:
                output["image_file_ids"] = file_ids
            if blocks:
                observation_images = blocks

        if preview_image_ids:
            output["image_file_ids"] = preview_image_ids

        output["preview"] = _build_preview(
            output, preview_file_id=preview_file_id,
            first_image_mime=first_image_mime,
            source_is_image=source_is_image,
        )

        ct = output.get("content_type", "?")
        # A page-scoped read names its slice: "Read pages 10-15 of 120" is what
        # makes paging progress legible to the model across turns.
        shown_pages = output.get("pages_shown")
        bits = [
            f"Read pages {shown_pages} of {output.get('pages_total')} from {data.file_id}"
            if shown_pages else f"Read {data.file_id}",
            ct,
        ]
        if ct == "tabular":
            bits.append(f"{output.get('row_count')} rows × {output.get('col_count')} cols")
            sheet_bit = _sheets_summary(output.get("sheet"), output.get("sheets"))
            if sheet_bit:
                bits.append(sheet_bit)
        elif ct == "images":
            bits.append(f"{output.get('image_count')} of {pages_total} page(s) as image(s) for vision")
        elif output.get("image_count"):
            bits.append(f"+{output['image_count']} embedded image(s) for vision")
        if output.get("truncated"):
            bits.append("(truncated)")
        if summary_note:
            bits.append(summary_note)
        if cached:
            bits.append("cached")
        if session_file_id:
            bits.append(f"session_file_id={session_file_id} (use this ID for inspect_data/create_data, not the source path)")
        cite_hint = self._cite_hint(data.file_id, session_file_id, output)
        if cite_hint:
            bits.append(cite_hint)
        observation = {"summary": " — ".join(bits), "success": True}
        if session_file_id:
            observation["session_file_id"] = session_file_id
        # The content itself, bounded — without this the model receives only
        # the summary line above and re-reads the file forever.
        if ct in ("text", "json", "tabular") and allow_llm_see_data(runtime_ctx):
            details = _content_details(
                output, runtime_ctx=runtime_ctx, max_chars=data.max_chars,
                file_id=data.file_id, connection_id=data.connection_id,
                # A document is paged as its extracted text even there.
                byte_windows=byte_windows and _doc_ext(output.get("file_name") or "") not in DOC_EXTS,
            )
            if output.get("garbled"):
                details = (
                    "[warning: this document's text layer is garbled (broken "
                    "font encoding) — labels are unreadable; digits/layout may "
                    "carry partial signal. Do not treat this as a faithful "
                    "read. Re-read with as_images=true on a vision-capable "
                    "model for the real content.]\n" + (details or "")
                )
            if details:
                observation["details"] = details
        if observation_images:
            observation["images"] = observation_images
        return output, observation

    async def _persist_rendered_session(self, runtime_ctx, file_id, rendered,
                                        connection_id=None, source_ref=None,
                                        name_id=None):
        """Re-materialize a session file from a cached rendered payload (text/csv/
        json) so inspect_data / create_data still work on a cache hit. Images and
        binary carry no attachable text — return None."""
        ct = (rendered or {}).get("content_type")
        name_id = name_id or file_id
        if ct == "tabular" and rendered.get("csv") is not None:
            return await attach_drive_file_to_session(
                runtime_ctx, filename=_materialized_name(name_id, "csv"),
                content_bytes=rendered["csv"].encode("utf-8"), mime_type="text/csv",
                connection_id=connection_id, source_ref=source_ref or file_id)
        if ct == "text" and rendered.get("text") is not None:
            return await attach_drive_file_to_session(
                runtime_ctx, filename=_materialized_name(file_id, "txt"),
                content_bytes=rendered["text"].encode("utf-8"), mime_type="text/plain",
                connection_id=connection_id, source_ref=file_id)
        if ct == "json" and rendered.get("text") is not None:
            return await attach_drive_file_to_session(
                runtime_ctx, filename=_materialized_name(file_id, "json"),
                content_bytes=rendered["text"].encode("utf-8"), mime_type="application/json",
                connection_id=connection_id, source_ref=file_id)
        return None


async def _persist_session_file(
    runtime_ctx: Dict[str, Any], *, file_id: str, payload: Any,
    connection_id: Optional[str] = None,
    source_ref: Optional[str] = None,
    name_id: Optional[str] = None,
) -> Optional[str]:
    """Serialize the parsed payload back to bytes + attach to current report.

    Tabular  → CSV bytes, filename `<file_id>.csv`
    Text/JSON → utf-8 bytes, filename `<file_id>.txt` or `.json`
    Binary   → raw bytes under the source file's own name when the connector
               supplied one (`Document.docx`), else `<file_id>.bin`

    The name matters: `.bin` isn't in `_ATTACHABLE_BY_EXT`, so an unnamed binary
    is dropped. That's how a docx whose text extraction came up empty ended up
    with no text, no images AND no session file — nothing for the model to act
    on. Keeping the real name lands the original file in the conversation.

    Returns the resulting session File id, or None if attach was skipped.
    """
    import io
    import json
    import pandas as pd

    name: str
    content: bytes
    mime: Optional[str] = None

    if isinstance(payload, pd.DataFrame):
        buf = io.StringIO()
        payload.to_csv(buf, index=False)
        content = buf.getvalue().encode("utf-8")
        # One session file per sheet (see _sheet_keys).
        name = _materialized_name(name_id or file_id, "csv")
        mime = "text/csv"
    elif isinstance(payload, (dict, list)):
        content = json.dumps(payload, default=str, ensure_ascii=False).encode("utf-8")
        name = _materialized_name(file_id, "json")
        mime = "application/json"
    elif isinstance(payload, str):
        content = payload.encode("utf-8")
        # An id that is not a file name (a PDM or drive id) would name the copy "106@3.txt".
        leaf = payload_name(payload, "").rsplit("/", 1)[-1]
        name = _materialized_name(leaf if leaf and "." not in file_id else file_id, "txt")
        mime = "text/plain"
    elif isinstance(payload, (bytes, bytearray)):
        content = bytes(payload)
        leaf = payload_name(payload).rsplit("/", 1)[-1]
        # Unknown extension still falls through to .bin (and is skipped) rather
        # than littering the conversation with opaque blobs.
        name = leaf if "." in leaf else f"{file_id}.bin"
        mime = getattr(payload, "mime", "") or None
    else:
        return None

    return await attach_drive_file_to_session(
        runtime_ctx, filename=name, content_bytes=content, mime_type=mime,
        connection_id=connection_id,
        source_ref=(source_ref or file_id) if isinstance(payload, pd.DataFrame) else file_id,
    )
