"""Input/output schemas for file-source agent tools (SharePoint, OneDrive,
Google Drive, and any future client declaring the LIST_FILES / READ_FILE /
SEARCH_FILES capabilities)."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


def _title_field() -> "Field":
    """A short, model-authored label rendered as the tool's live title in the UI.

    Shared across every file-source (connection) tool so the agent labels each
    action in plain language (e.g. "Reading the Q3 contract") instead of the
    raw tool name showing.
    """
    return Field(
        default=None,
        description=(
            "A short, human-readable label for this action in the active voice — "
            "3-6 words naming what you're doing, e.g. 'Searching files for signed "
            "contracts' or 'Reading the Q3 revenue sheet'. Shown to the user as the "
            "live title while the tool runs, instead of the raw tool name. Do NOT "
            "include ids; write it for a non-technical reader."
        ),
    )


class FileEntry(BaseModel):
    id: str = Field(..., description="Opaque file identifier — pass to read_file.")
    name: str
    path: Optional[str] = None
    mime_type: Optional[str] = None
    size: Optional[int] = None
    modified_at: Optional[str] = Field(
        None,
        description=(
            "ISO-8601 timestamp. For files this is the last-modified time; for "
            "EMAIL items it is the date the message was RECEIVED — use it "
            "directly instead of reading each message just to get its date."
        ),
    )
    created_at: Optional[str] = Field(
        None,
        description="ISO-8601 creation time when the source reports one (SharePoint Server); otherwise null.",
    )
    sender: Optional[str] = Field(
        None,
        description=(
            "For EMAIL items, the sender's address. Together with "
            "`modified_at` (the received date) this answers \"who sent what, "
            "when\" from the listing alone — no need to open each message. "
            "None for ordinary files."
        ),
    )
    web_url: Optional[str] = None
    preview: Optional[str] = Field(
        None,
        description=(
            "For EMAIL items, the first ~255 characters of the body as plain "
            "text — enough to triage a message without opening it. None for "
            "ordinary files."
        ),
    )
    is_read: Optional[bool] = Field(None, description="For EMAIL items, whether the message is marked read.")
    folder: Optional[str] = Field(None, description="For EMAIL items, the mail folder (or label) path when known.")
    matches: Optional[List[Dict[str, Any]]] = Field(
        None,
        description=(
            "search_files on a full-text indexed connection: where in the file "
            "the query matched, best first. Each item has `kind` (page | sheet "
            "| chars | bytes), the location (`page`, `sheet`, or `offset` + "
            "`length`) and `read_with` — the read_file arguments that return "
            "exactly that part. Empty when only the file's name matched."
        ),
    )
    index_status: Optional[str] = Field(
        None,
        description=(
            "Full-text index coverage of this file: 'indexed' (all of its "
            "text), 'partial' (up to a size limit — a miss inside it is not "
            "proof), 'no_text' (scanned/binary: findable by name only)."
        ),
    )


# ----------------------------------------------------------- list_files


class ListFilesInput(BaseModel):
    limit: int = Field(
        50, ge=1, le=500,
        description=(
            "SharePoint only: maximum matching files to return (default 50). "
            "Use 1 when any one file is sufficient. Other connectors keep their existing limits. "
            "With persist=true: only the number of preview rows (default 20, max 50)."
        ),
    )
    connection_id: str = Field(
        ...,
        description=(
            "UUID of the file-source connection to list (network dir, S3, "
            "SharePoint, OneDrive, Google Drive, …). Use the value from the "
            "`id=` attribute of the `<connection>` tag in the schema — NOT the "
            "connection's display name. The connection must be attached to the "
            "current agent."
        ),
    )
    folder_id: Optional[str] = Field(
        None,
        description=(
            "Optional folder: an id returned by a previous list_files call, or for "
            "SharePoint a folder path relative to the library ('Finance/2026'). "
            "For KMS Lighthouse, pass the folder part of an entry's path (for example 'Folder/Subfolder'); "
            "paths start below the connection's root folder when one is set. "
            "Leave blank to use the connection's configured root."
        ),
    )
    recursive: bool = Field(
        False,
        description="Include files in subfolders. Off by default to keep results focused.",
    )
    name_pattern: Optional[str] = Field(
        None,
        description=(
            "Optional glob pattern (fnmatch syntax) to filter filenames — e.g. "
            "'*.xlsx', 'Book *.xlsx', 'Q?_*.csv'. Case-insensitive. Saves a "
            "roundtrip vs listing everything and filtering client-side."
        ),
    )
    created_after: Optional[str] = Field(
        None,
        description=(
            "SharePoint only: keep files created at or after this ISO-8601 date/datetime "
            "(UTC when no offset is given). Files whose source reports no creation time never match."
        ),
    )
    created_before: Optional[str] = Field(
        None, description="SharePoint only: keep files created strictly before this ISO-8601 date/datetime.",
    )
    modified_after: Optional[str] = Field(
        None, description="SharePoint only: keep files last modified at or after this ISO-8601 date/datetime.",
    )
    modified_before: Optional[str] = Field(
        None, description="SharePoint only: keep files last modified strictly before this ISO-8601 date/datetime.",
    )
    source: Literal["auto", "catalog", "live"] = Field(
        "auto",
        description=(
            "Where to list from. 'auto' (default) uses the indexed catalog when the connection has one "
            "(SharePoint; instant, supports cursor paging and sorting; as fresh as the last index run, "
            "see indexed_at in the result) and otherwise reads the source live. 'catalog' requires the "
            "catalog and fails if there is none. 'live' always reads the source (bounded, slower; use it "
            "when a file was added since the last index run)."
        ),
    )
    cursor: Optional[str] = Field(
        None,
        description=(
            "Continuation token (next_cursor from the previous list_files call) to fetch the next page of the "
            "SAME listing — keep every other input identical. Catalog listings only."
        ),
    )
    sort_by: Literal["name", "modified_at", "created_at", "size"] = Field(
        "name", description="Catalog listings only: sort key. Files lacking the field sort last.",
    )
    sort_order: Literal["asc", "desc"] = Field("asc", description="Catalog listings only: sort direction.")
    group_by: Literal["file", "folder"] = Field(
        "file",
        description=(
            "Catalog listings only. 'file' (default) lists files. 'folder' lists the folders `depth` levels "
            "below the scope (or below folder_id), one row per folder with its file count, latest modified "
            "and earliest created time and sample file names — every top-level folder in one call. Filters "
            "(name_pattern, dates, folder_id) apply to files before grouping and always include subfolders. "
            "sort_by='size' sorts folders by file count. Needs the indexed catalog; fails with source='live'."
        ),
    )
    depth: int = Field(
        1, ge=1, le=20,
        description="With group_by='folder': folder level to group at (1 = top-level folders, 2 = their subfolders).",
    )
    persist: bool = Field(
        False,
        description=(
            "Save the COMPLETE listing as a CSV in this report; returns a file_id and a short preview instead "
            "of rows. Use for large listings, folder-by-folder work, resuming an interrupted run, or giving "
            "sub-agents slices. Every row matching folder_id, recursive, name_pattern, the dates and group_by is "
            "saved, in sort_by order; limit only sizes the preview (default 20, max 50); no cursor. Columns: "
            "files — id, path, folder (parent path), folder_1..N (folder name per level, folder_1 = top), name, "
            "ext, size, modified_at, created_at, web_url, indexed_at; folders — path, name, parent, depth, "
            "folder_1..N, file_count, latest_modified_at, earliest_created_at, sample_files, indexed_at. Reads "
            "the indexed catalog only: leave source='auto' (source='live' is refused). On a per-user (sign-in) "
            "connection it saves only YOUR own indexed files. Query it with create_data(source_file_ids=[file_id]); for folders not yet in an "
            "Agent List, pass the file_id AND the list's table (tables_by_source) to one create_data and keep "
            "folders with no matching key. The same call again returns the same file; reuse its file_id on "
            "later turns instead of listing again."
        ),
    )
    title: Optional[str] = _title_field()


class FolderEntry(BaseModel):
    path: str = Field(..., description="Folder path relative to the library; pass as folder_id to list its files.")
    name: str
    file_count: int = Field(..., description="Matching files in this folder, including its subfolders.")
    latest_modified_at: Optional[str] = None
    earliest_created_at: Optional[str] = None
    sample_files: List[str] = Field(default_factory=list)


class ListFilesOutput(BaseModel):
    success: bool
    connection_id: str
    file_count: int = 0
    files: List[FileEntry] = Field(default_factory=list)
    truncated: bool = False
    incomplete: bool = False
    stop_reason: Optional[str] = None
    source: Optional[str] = Field(None, description="'catalog' or 'live' — where this listing came from.")
    indexed_at: Optional[str] = Field(None, description="Catalog listings: when the catalog was last indexed (UTC).")
    catalog_files: Optional[int] = Field(None, description="Catalog listings: files in the whole catalog.")
    matched: Optional[int] = Field(None, description="Catalog listings: files matching the filters before paging.")
    next_cursor: Optional[str] = Field(None, description="Pass back as `cursor` for the next page. Null when complete.")
    group_by: Optional[str] = Field(None, description="'folder' when this is a folder listing.")
    folders: List[FolderEntry] = Field(default_factory=list, description="group_by='folder': this page of folders.")
    folder_count: Optional[int] = Field(None, description="group_by='folder': folders matching in total, before paging.")
    files_outside_folders: Optional[int] = Field(
        None, description="group_by='folder': matching files above the grouped level (in no folder at that depth).",
    )
    persisted: bool = Field(False, description="persist=true: the full listing was saved to file_id.")
    file_id: Optional[str] = Field(
        None, description="persist=true: the saved CSV — pass in create_data(source_file_ids=[...]) or read_file.",
    )
    file_name: Optional[str] = None
    listed_as: Optional[str] = Field(
        None, description="persist=true: whose view was saved — 'service_account' or 'user:<id>' (per-user).",
    )
    row_count: Optional[int] = Field(None, description="persist=true: rows saved to the file.")
    columns: List[str] = Field(default_factory=list, description="persist=true: the CSV's columns.")
    error: Optional[str] = None


# ----------------------------------------------------------- read_file


class ReadFileInput(BaseModel):
    connection_id: Optional[str] = Field(
        default="",
        description=(
            "For files on a FILE SOURCE (SharePoint, Drive, network dir, S3): "
            "the connection UUID from the `id=` attribute of the `<connection>` "
            "tag (the Connection ID or the DataSource/agent ID both work). "
            "LEAVE EMPTY to read a file attached to this conversation — pass "
            "its id from the <files> block as file_id."
        ),
    )
    file_id: str = Field(
        ...,
        description=(
            "The file's id: a session file id from the <files> block "
            "(conversation attachments — leave connection_id empty), or the "
            "`id` returned by list_files/search_files for a file source (with "
            "connection_id set). A filename like 'Book 7.xlsx' is resolved as "
            "a fallback on file sources, but the id is unambiguous. "
            "EMAIL ATTACHMENTS: an attachment of an .eml/.msg file is addressed "
            "as `<email file id>#att:<index>:<filename>` (0-based index; the "
            "email's read lists these ids) — pass it here with the email's "
            "connection_id to read the attachment as a file of its own type. "
            "A nested forwarded message chains another `#att:` segment. These "
            "ids are for read_file only — inspect_data / create_data take the "
            "`session_file_id` that reading the attachment returns."
        ),
    )
    sheet: Optional[str] = Field(
        None,
        description=(
            "For Excel / Google Sheets only: the sheet to read. Defaults to the "
            "first sheet. A workbook read returns `sheets` (every sheet name in "
            "the file) — read another one by passing its name here."
        ),
    )
    max_rows: int = Field(
        default=1000,
        ge=1,
        le=100000,
        description="For tabular files: max rows to return. Extra rows are dropped; truncated=true is set.",
    )
    max_chars: int = Field(
        default=100_000,
        ge=100,
        le=500000,
        description=(
            "For text files: max characters to return. Leave unset. How much "
            "you are shown also depends on your context size; a file longer "
            "than that says where to continue."
        ),
    )
    offset: Optional[int] = Field(
        default=None,
        ge=0,
        description=(
            "Start position for a windowed read of a LONG file — works on every "
            "connection and on conversation attachments. When set, the file is "
            "NOT attached; you get one window of its content plus "
            "`next_cursor`/`eof`. Pass `next_cursor` from the previous read as "
            "the next `offset` until `eof` is true. Never step by a length you "
            "asked for: a window can come back shorter. Only windows of 8000 or "
            "less can be read in parallel at a fixed stride (0, length, 2*length, "
            "…); they are contiguous. "
            "The result's `unit` says what the offsets count: 'bytes' (raw byte "
            "windows on Files & Directories / S3 text files, adjusted by at most "
            "3 bytes at an edge so a multi-byte character is never split) or "
            "'chars' (characters of the extracted text — documents, SharePoint, "
            "Drive, mail and every other source). Use 0 to start. Leave unset "
            "for a normal whole-file read. For one specific PDF page, prefer "
            "page_range."
        ),
    )
    length: Optional[int] = Field(
        default=None,
        ge=1,
        le=50_000_000,
        description=(
            "For windowed reads: how much to return from `offset`, in the "
            "result's `unit` (bytes or characters). Leave unset to get as much "
            "as fits your context. A window may be shorter than asked: always "
            "continue from its `next_cursor`. Lines are NOT kept whole across "
            "a window boundary."
        ),
    )
    page_range: Optional[str] = Field(
        default=None,
        description=(
            "For PDF documents: read ONLY these pages, e.g. '3' or '10-15' "
            "(1-based, inclusive). The result reports pages_total so you can "
            "page through a large document deliberately — the precise way to "
            "reach a specific page, where offset/length pages by text position. "
            "Mutually exclusive with offset."
        ),
    )
    as_images: bool = Field(
        default=False,
        description=(
            "For PDF documents: skip text extraction and render the pages as "
            "images for vision instead. USE THIS when a previous read of the "
            "document returned garbled/unreadable text — mojibake, symbol "
            "soup, wrong letters (a broken font encoding in the PDF; re-reads "
            "as text will NEVER improve). Combines with page_range to render "
            "only those pages."
        ),
    )
    title: Optional[str] = _title_field()


class ReadDocumentInput(ReadFileInput):
    """Only read_file presents documents. Other readers share the base fields."""

    show_in_answer: bool = Field(
        default=False,
        description=(
            "In web chat, set true when the user asks to see or open this PDF, "
            "image or CAD file (STEP shows as a 3D model, SOLIDWORKS as its "
            "saved picture) itself. Only select the requested file. Leave false for "
            "search candidates, summaries, comparisons and background reading."
        ),
    )


class ReadFilePreview(BaseModel):
    """What the UI should render for this read — decided server-side.

    The frontend cannot work this out on its own: the session file a read
    produces is often a DERIVATIVE of the source (report.pdf → report.pdf.txt,
    sales.xlsx → sales.csv), so neither `file_name` nor `content_type` says
    which file id to fetch or how to display it. This states it outright.

    A document always beats its page renders. When a scanned PDF is rasterized
    so a vision model can read it, the USER is still shown the real PDF opened
    at the page in question — not the PNG the model saw.
    """

    kind: Literal["pdf", "image", "model", "table", "text", "none"] = Field(
        default="none",
        description=(
            "How to render: 'pdf' in a document viewer, 'image' as a picture / "
            "page gallery, 'model' as a rotatable 3D model, 'table' from the returned csv, 'text' as plain text, "
            "'none' when there is nothing to show."
        ),
    )
    file_id: Optional[str] = Field(
        default=None,
        description="File id the viewer should load. Null for 'table'/'text'/'none', which render from this result's own csv/text.",
    )
    mime: Optional[str] = Field(
        default=None,
        description="Authoritative content type of `file_id` — never infer it from file_name, which names the SOURCE and not the stored copy.",
    )
    target_page: Optional[int] = Field(
        default=None,
        description="1-based page the viewer should open at (from page_range). 1 when the whole document was read.",
    )
    pages_total: Optional[int] = None
    image_file_ids: Optional[List[str]] = Field(
        default=None,
        description="Page-ordered image ids for a gallery, when kind='image'.",
    )
    truncated: bool = Field(
        default=False,
        description="The preview shows less than the whole file — a capped page render, or a row-limited table.",
    )


class ReadFileOutput(BaseModel):
    success: bool
    connection_id: Optional[str] = ""
    file_id: str
    file_name: Optional[str] = None
    path: Optional[str] = Field(
        default=None,
        description=(
            "Human-readable location of the file: the source-relative path for "
            "path-addressed connectors (network_dir/S3), the upload filename "
            "for conversation attachments. Unset for opaque provider ids."
        ),
    )
    content_type: str = Field(
        default="unknown",
        description="One of: tabular, text, json, binary, images, unknown.",
    )
    csv: Optional[str] = None  # for tabular
    text: Optional[str] = None  # for text/json/document
    # row_count is the file's REAL row count; rows_shown is how many made it
    # into `csv` after max_rows. They differ only when `truncated` is true.
    row_count: Optional[int] = None
    rows_shown: Optional[int] = None
    col_count: Optional[int] = None
    truncated: bool = False
    # Excel / Google Sheets: the sheet shown in `csv`, and every sheet in the
    # workbook (in workbook order). Unset for non-workbook files.
    sheet: Optional[str] = None
    sheets: Optional[List[str]] = Field(
        default=None,
        description="Every sheet name in the workbook. Pass one as `sheet` to read it.",
    )
    total_chars: Optional[int] = Field(
        default=None,
        description="Length of the whole text, when `text` may hold only its start.",
    )
    byte_count: Optional[int] = None  # for binary
    garbled: Optional[bool] = Field(
        default=None,
        description=(
            "True when the document's extracted text looks garbled (broken "
            "font encoding) but couldn't be escalated to images (no vision "
            "model / non-PDF). Treat the text as unfaithful."
        ),
    )
    # Set when the file was persisted as a session File attached to the
    # current report. Pass this ID to inspect_data / read_excel_as_csv /
    # create_data exactly like a user-uploaded file.
    session_file_id: Optional[str] = Field(
        default=None,
        description="Session file id you can pass to inspect_data / create_data / read_excel_as_csv. None for files that aren't attachable (oversize, unknown binary).",
    )
    # Windowed (ranged) read fields — set only when `offset` was passed. The
    # window arrives in `text` (utf-8) or, for binary, base64 in `text` with
    # content_type="binary". Page forward by passing `next_cursor` as the next
    # `offset` until `eof` is true.
    windowed: bool = Field(
        default=False,
        description="True when this was a windowed (offset/length) read, not a parsed/attached whole-file read.",
    )
    unit: Literal["bytes", "chars"] | None = Field(
        default=None,
        description=(
            "What `offset`, `next_cursor` and `total_size` count for a windowed "
            "read: 'bytes' when the source served a raw byte window, 'chars' "
            "when the tool paged the extracted text (documents and every "
            "connector without native ranged reads)."
        ),
    )
    next_cursor: Optional[int] = Field(
        default=None,
        description="Position (in `unit`) of the first byte/character NOT returned by this window: pass it as the next `offset` to continue reading. Null when eof.",
    )
    total_size: Optional[int] = Field(
        default=None,
        description="Total size of the content in `unit` (for windowed reads).",
    )
    eof: Optional[bool] = Field(
        default=None,
        description="True when the window reached the end of the content.",
    )
    encoding: Optional[str] = Field(
        default=None,
        description="For windowed reads: 'text' (content is utf-8 in `text`) or 'base64' (content is base64 in `text`).",
    )
    # Vision fallback — set when content_type == "images": the file couldn't be
    # extracted to text so its pages were rendered and shown to the model as
    # images (see the observation). Also materialized as session files.
    image_count: Optional[int] = Field(
        default=None,
        description="Number of page images shown to the model (content_type='images').",
    )
    pages_total: Optional[int] = Field(
        default=None,
        description="Total pages in the source document (image_count may be capped below this).",
    )
    image_file_ids: Optional[list[str]] = Field(
        default=None,
        description="Session file ids of the rendered page images, in page order.",
    )
    # Page-range (document) reads — set only when `page_range` was passed.
    pages_shown: Optional[str] = Field(
        default=None,
        description="The 1-based inclusive page range actually read, e.g. '10-15'. Compare with pages_total to continue paging.",
    )
    preview: Optional[ReadFilePreview] = Field(
        default=None,
        description=(
            "UI ONLY — how the user's screen should render this read. IGNORE "
            "it: it is not an input to any tool, and its `file_id` must never "
            "be passed to inspect_data / create_data / read_excel_as_csv. Use "
            "`session_file_id` for that."
        ),
    )
    error: Optional[str] = None


# --------------------------------------------------------- search_files


class SearchFilesInput(BaseModel):
    connection_id: str = Field(
        ...,
        description=(
            "UUID of the file source attached to this agent. Use the value from "
            "the `id=` attribute of the `<connection>` tag in the schema — NOT the "
            "connection's display name. Either the Connection ID or the DataSource "
            "(agent) ID is accepted — when the agent has one file connection, "
            "passing the agent's own ID is the simplest path."
        ),
    )
    query: str = Field(
        ...,
        description=(
            "Free-text search query — matches filename / content depending on "
            "the provider. On a full-text indexed connection: any of the words "
            "may match and results are ranked (rarer words count more), so "
            "give the distinctive words — names, IDs, numbers, exact terms — "
            "rather than a whole sentence; put an exact phrase in double quotes."
        ),
    )
    max_results: int = Field(default=50, ge=1, le=500)
    deep: bool = Field(
        default=False,
        description=(
            "Also run an exhaustive live scan and merge it with the index "
            "hits. Slower — use only when the fast search misses a term you're "
            "sure is inside a file. On SharePoint Server the live scan matches "
            "filenames only; the keyword index is the content search there. "
            "On a full-text indexed connection the index already covers every "
            "word of every readable file, so deep only helps for files added "
            "since the last index run or ones reported as not fully indexed."
        ),
    )
    title: Optional[str] = _title_field()


class SearchFilesOutput(BaseModel):
    success: bool
    connection_id: str
    query: str
    file_count: int = 0
    files: List[FileEntry] = Field(default_factory=list)
    error: Optional[str] = None
    # "catalog" (full-text index, keyword index or catalog name match),
    # "live", or "catalog+live".
    source: Optional[str] = None
    # Which catalog answered: "fulltext" | "keywords" | "names" (None for live).
    index: Optional[str] = None
    # When the catalog was last indexed (UTC ISO), for catalog answers.
    indexed_at: Optional[str] = None
    # True when a live scan stopped early; stop_reason says why
    # (deadline / cancelled / folder_limit / catalog_limit).
    incomplete: bool = False
    stop_reason: Optional[str] = None


# ----------------------------------------------------------- grep_files


class GrepFilesInput(BaseModel):
    connection_id: Optional[str] = Field(
        default="",
        description=(
            "For files on a FILE SOURCE: the connection UUID from the `id=` "
            "attribute of the `<connection>` tag (Connection ID or "
            "DataSource/agent ID). LEAVE EMPTY to grep the files in this "
            "conversation's <files> block instead — uploads and the agent's "
            "library files (those carry source=\"agent\")."
        ),
    )
    pattern: str = Field(
        ...,
        description=(
            "Pattern matched against each LINE of the scanned files. Python-regex "
            "syntax when is_regex=true (the default), otherwise a literal "
            "substring. Returns matching lines with context — use search_files "
            "to find WHICH documents are relevant instead."
        ),
    )
    is_regex: bool = Field(
        True, description="Treat pattern as a regex. Set false for a literal substring."
    )
    ignore_case: bool = Field(False, description="Case-insensitive matching.")
    file_ids: Optional[List[str]] = Field(
        None,
        description=(
            "Explicit files to scan (ids from the <files> block, list_files or "
            "search_files). "
            "Mutually exclusive with name_pattern/folder_id — use this to grep "
            "a known set, or name_pattern to sweep a corpus."
        ),
    )
    folder_id: Optional[str] = Field(
        None, description="Restrict the sweep to this folder (id from list_files)."
    )
    name_pattern: Optional[str] = Field(
        None,
        description=(
            "Glob (fnmatch) filter for the sweep, e.g. '*.log', 'app-2026-*.txt'. "
            "Case-insensitive, matched against filename and relative path. "
            "Omitting both file_ids and name_pattern sweeps every text file in "
            "scope, bounded by max_files."
        ),
    )
    recursive: bool = Field(
        True,
        description="Sweep subfolders. On by default — grep's unit of scope is the corpus.",
    )
    before: int = Field(0, ge=0, le=10, description="Context lines before each match (grep -B).")
    after: int = Field(0, ge=0, le=10, description="Context lines after each match (grep -A).")
    max_matches: int = Field(
        100, ge=1, le=2000,
        description="Total match cap for this call. Continue with `cursor` for more.",
    )
    max_matches_per_file: int = Field(
        50, ge=1, le=500,
        description="Per-file match cap. Network directory/S3 returns a cursor to continue this file; other sources may truncate it.",
    )
    max_files: int = Field(500, ge=1, le=5000, description="Max files to scan this call.")
    max_bytes_per_file: int = Field(
        20_000_000, ge=1024, le=100_000_000,
        description=(
            "Network directory/S3 text: bytes scanned per file per call, resumable "
            "with cursor; also bounded by 100 MB total per call. Budgets may "
            "overrun to finish a line/context (1 MiB maximum line). Other sources "
            "retain a file-size cap; email extraction is capped at 20 MB."
        ),
    )
    cursor: Optional[str] = Field(
        None,
        description=(
            "Opaque resume token from a previous grep_files call (next_cursor). "
            "Continues the same sweep — pattern and scope must be identical."
        ),
    )
    title: Optional[str] = _title_field()


class GrepMatch(BaseModel):
    file_id: str
    path: Optional[str] = None
    line_no: int = Field(..., description="1-based line number, grep convention.")
    line: str = Field(..., description="The matched line (clipped at 500 chars).")
    line_truncated: bool = False
    before: List[str] = Field(default_factory=list)
    after: List[str] = Field(default_factory=list)


class SkippedFile(BaseModel):
    file_id: str
    reason: Literal["too_large", "binary", "unreadable", "access_denied", "not_found", "file_changed", "line_too_long", "regex_timeout"]


class GrepFilesOutput(BaseModel):
    success: bool
    connection_id: str
    pattern: str
    matches: List[GrepMatch] = Field(default_factory=list)
    total_matches: int = Field(
        0,
        description=(
            "Matches found in the scanned files — a lower bound when the sweep "
            "stopped early (see stop_reason)."
        ),
    )
    files_scanned: int = 0
    files_with_matches: int = 0
    bytes_read: int = 0
    verification_bytes: int = Field(0, description="Additional integrity reads for local append validation; separate from scanned-content bytes.")
    coverage_complete: bool = True
    files_skipped: List[SkippedFile] = Field(default_factory=list)
    truncated: bool = Field(
        False, description="True when a scan or result budget prevented completing the sweep."
    )
    stop_reason: Literal["complete", "max_matches", "max_files", "time_budget", "byte_budget", "cancelled", "catalog_limit"] = Field(
        "complete",
        description=(
            "Why the sweep ended: 'complete' = enumeration finished; check skipped files and coverage_complete; "
            "'max_matches' = page forward with cursor; 'max_files'/'time_budget' "
            "= narrow the scope or continue with cursor."
        ),
    )
    next_cursor: Optional[str] = Field(
        None,
        description="Pass back as `cursor` (same pattern + scope + context) to continue. Null means no continuation; check coverage_complete and skips before claiming exhaustive results.",
    )
    error: Optional[str] = None


# ----------------------------------------------------------- write_file


class WriteFileInput(BaseModel):
    connection_id: str = Field(
        ...,
        description=(
            "UUID of a WRITABLE file source attached to this agent — the value "
            "from the `id=` attribute of the `<connection>` tag, NOT its display "
            "name (Connection ID or the DataSource/agent ID). Only connections "
            "with writes enabled accept this — a read-only source rejects the call."
        ),
    )
    filename: str = Field(
        ...,
        description=(
            "Destination file name, optionally with a relative folder path "
            "(e.g. 'contracts/acme_2025.csv'). Resolved under the connection's "
            "configured root; paths escaping the root are rejected."
        ),
    )
    content: Optional[str] = Field(
        None,
        description=(
            "Text content to write. Provide EITHER content OR source_file_id, "
            "not both. Use content for text/CSV/markdown you generate."
        ),
    )
    source_file_id: Optional[str] = Field(
        None,
        description=(
            "Copy an existing session file into the destination instead of "
            "writing literal text. Pass a session_file_id returned by read_file "
            "(or an uploaded file's id). Use this to 'put' a file you found "
            "into the directory (cp / put). Mutually exclusive with content."
        ),
    )
    folder: Optional[str] = Field(
        None,
        description="Optional destination subfolder under the root. Combined with filename.",
    )
    overwrite: bool = Field(
        False,
        description="Overwrite the target if it already exists. Off by default to avoid clobbering.",
    )
    title: Optional[str] = _title_field()


class WriteFileOutput(BaseModel):
    success: bool
    connection_id: str
    file: Optional[FileEntry] = None
    error: Optional[str] = None


# ----------------------------------------------------------- attach_file


class AttachFileInput(BaseModel):
    connection_id: Optional[str] = Field(
        default="",
        description=(
            "UUID of the file source attached to this agent — the value from the "
            "`id=` attribute of the `<connection>` tag, NOT its display name "
            "(Connection ID or the DataSource/agent ID). LEAVE EMPTY to attach a "
            "file already in this conversation (e.g. a browser download) by its "
            "file_id."
        ),
    )
    file_ids: List[str] = Field(
        ...,
        description=(
            "One or more file IDs to attach to the current report as durable "
            "files — usable by inspect_data / create_data and downloadable. With "
            "a connection_id: ids from list_files / search_files. Without one: "
            "file_ids of files in this conversation (a browser download's "
            "file_id). Pass several to attach a whole set at once."
        ),
    )
    title: Optional[str] = _title_field()


class AttachedFile(BaseModel):
    file_id: str
    name: Optional[str] = None
    session_file_id: Optional[str] = None
    size: Optional[int] = None
    error: Optional[str] = None


class AttachFileOutput(BaseModel):
    success: bool
    connection_id: Optional[str] = ""
    attached_count: int = 0
    files: List[AttachedFile] = Field(default_factory=list)
    error: Optional[str] = None
