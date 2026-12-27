import json
import logging
from typing import AsyncIterator, Dict, Any, Optional, Type
from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.execute_mcp import ExecuteMCPInput, ExecuteMCPOutput
from app.ai.tools.schemas import (
    ToolEvent,
    ToolStartEvent,
    ToolProgressEvent,
    ToolEndEvent,
)
from app.ee.audit.tool_audit import log_tool_audit
from app.utils.tabular_payload import (
    envelope_metadata,
    find_table,
    parse_text_payload,
    table_candidates,
)

logger = logging.getLogger(__name__)

# How many records to inspect when describing the row shape, and how many
# columns to name. Enough for a consumer to write a reader; short enough that
# the observation stays readable.
_SHAPE_SAMPLE_ROWS = 20
_SHAPE_MAX_COLUMNS = 40

# How much of a result goes inline, in characters. The whole response is on
# disk either way (see the materialization block below) — this only decides how
# much the model can read WITHOUT opening the file.
#
# There is no fixed cap: a result arrives whole whenever it fits the model's
# window. It used to be min(org setting, default 50k / max 500k chars, 15% of the
# transcript budget). On a 1M-token model that showed 50k of a 360k-char export;
# the agent then paged the file 8k chars at a time, made 4-18 model calls and
# answered correctly 1-3 times in 5. Clients that pass the whole result answer
# from it in one call.
#
# The window still decides. The transcript's decay ladder protects the last
# PROTECT_LAST_TURNS turns, which shields roughly the last TWO tool results, so
# one result may take at most half the transcript budget. Characters per token
# is taken at 2: dense tabular payloads measured ~1.8 (a CSV export of 360k
# chars was 203k tokens), well below the ~4 of English prose, and
# underestimating is what overflows the window.
_PROTECTED_RESULT_SHARE = 0.5
_CHARS_PER_TOKEN = 2
# Fallback for the one path that wants a budget when none was computed.
_MAX_INLINE_CHARS = 500_000

# Files saved from one tool result; the rest are reported, not saved.
_MAX_ATTACHED_FILES = 10
# Floor for a result too big for the window: the shape has to survive, or the
# agent cannot write a reader for the file without opening it first.
_MIN_PREVIEW_ROWS = 3


def _inline_budget(organization_settings: Any = None, context_window_tokens: Any = None) -> int:
    """Characters of result the model may see inline: as much as the window holds.

    ``organization_settings`` is accepted for callers that still pass it; no
    setting caps the result any more. An unknown window uses the transcript's
    own assumed window.
    """
    try:
        from app.ai.agents.planner.transcript_bridge import transcript_budget_tokens

        window = context_window_tokens if isinstance(context_window_tokens, int) and context_window_tokens > 0 else None
        transcript_budget = transcript_budget_tokens(
            type("_S", (), {"context_window_tokens": window})()
        )
    except Exception:
        return _MAX_INLINE_CHARS // 10
    return max(0, int(transcript_budget * _PROTECTED_RESULT_SHARE * _CHARS_PER_TOKEN))


def _fit_rows(rows: list, budget: int) -> tuple:
    """(leading records that fit in `budget` chars, whether any were left out).

    Measured per record rather than by slicing the serialized whole, so one
    pathological wide row can't collapse the sample to nothing — the first
    record always goes in, and `row_count` tells the model what it is missing.
    """
    import json

    if budget <= 0:
        return rows[:_MIN_PREVIEW_ROWS], len(rows) > _MIN_PREVIEW_ROWS
    used = 0
    for i, row in enumerate(rows):
        try:
            used += len(json.dumps(row, default=str)) + 1
        except Exception:
            used += len(str(row)) + 1
        if used > budget and i > 0:
            return rows[:i], True
    return rows, False


def _inline_preview(result_data: Any, table_rows: list, table_path: str, budget: int) -> tuple:
    """What goes inline for a tabular result.

    Returns (preview, preview_row_count, preview_truncated, is_full_payload).

    When the rows were extracted from inside an envelope, the extraction used
    to decide the inline copy too: everything outside the detected list — the
    rest of a wide record, sibling objects, the envelope's own fields — never
    reached the model even with 99% of the budget unspent, and a small sidecar
    list could shadow the actual answer. The detector is advisory for the file
    on disk; this makes it advisory inline as well: if the WHOLE payload fits
    the budget, inline the whole payload, and only fall back to leading records
    when it does not.
    """
    import json

    if table_path and budget > 0:
        try:
            serialized = json.dumps(result_data, default=str)
        except Exception:
            serialized = None
        if serialized is not None and len(serialized) <= budget:
            return result_data, len(table_rows), False, True
    fitted, truncated = _fit_rows(table_rows, budget)
    return fitted, len(fitted), truncated, False


def _register_same_turn(file: Any, runtime_ctx: dict, report: Any) -> None:
    """Make a just-written file visible to the tools that run after it.

    Two separate collections need it, and missing either one is silent:

    * ``runtime_ctx["excel_files"]`` — what create_data / write_csv / inspect_data
      hand to generated code.
    * ``report.files`` — what read_file resolves a session file id against
      (resolve_session_file). The association row IS written, so a later turn
      sees the file; but the collection was loaded once at run start and a Core
      insert into the secondary table doesn't touch it, and expire_on_commit is
      False so no commit refreshes it either. Without this append, read_file on
      a file materialized earlier in the SAME turn returns "not found".

    The update goes through ``set_committed_value``, NOT ``report.files.append``.
    Appending to the loaded collection marks it dirty, so SQLAlchemy emits its
    own INSERT for the association on the next flush — on top of the one above —
    and the run dies on ``UNIQUE constraint failed: report_file_association``.
    ``set_committed_value`` installs the value as already-persisted, which is
    exactly what it is. The presence check keeps this off reports loaded with
    ``noload(Report.files)``, where touching the attribute would trigger a lazy
    load and raise under async.
    """
    try:
        ef = runtime_ctx.get("excel_files")
        if isinstance(ef, list) and all(getattr(x, "id", None) != file.id for x in ef):
            ef.append(file)
    except Exception as e:
        logger.debug(f"execute_mcp: excel_files registration skipped: {e}")

    try:
        from sqlalchemy.orm.attributes import set_committed_value

        # `files` in the instance dict means selectinload ran; absent means
        # noload/lazy, and we leave it alone.
        loaded = getattr(report, "__dict__", {}).get("files") if report is not None else None
        if loaded is not None and all(getattr(x, "id", None) != file.id for x in loaded):
            set_committed_value(report, "files", list(loaded) + [file])
    except Exception as e:
        logger.debug(f"execute_mcp: report.files registration skipped: {e}")


_UPLOAD_DIR = "uploads/files"


def _upload_path(filename: str) -> str:
    """Path under the uploads dir, creating the dir if it is missing.

    The write used to assume the directory existed; when it didn't, every
    materialization raised ENOENT into the same swallow-and-warn handler as a
    genuine failure, and the run continued as though the tool had returned
    nothing worth saving.
    """
    import os

    os.makedirs(_UPLOAD_DIR, exist_ok=True)
    return os.path.join(_UPLOAD_DIR, filename)


async def save_text_artifact(runtime_ctx: dict, filename: str, text: str, *, content_type: str = "text/plain",
                             source_ref: Optional[str] = None):
    """Save `text` as a tool-produced File on the current report.

    The one persistence path for agent-tool artifacts (execute_mcp results,
    list_files persisted listings): bytes under uploads/files, a File owned by
    the acting user with source_kind="artifact", linked to the report, and
    registered for the tools that run later in the same turn — so
    create_data / inspect_data / read_file can load it by file_id right away
    and later turns find it in the report's files.
    """
    from uuid import uuid4
    from app.models.file import File

    db = runtime_ctx.get("db")
    report = runtime_ctx.get("report")
    organization = runtime_ctx.get("organization")
    # The agent loop puts the acting user under "user"; only some callers set
    # "current_user" (files.user_id is NOT NULL).
    user = runtime_ctx.get("user") or runtime_ctx.get("current_user")

    path = _upload_path(f"{uuid4()}_{filename}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    from app.services import storage
    await storage.apersist(path, content_type)

    file = File(
        filename=filename,
        path=path,
        content_type=content_type,
        # A tool product, not a user attachment: keeps it off the prompt
        # box's pending-attachment chips (see File.source_kind).
        source_kind="artifact",
        # Optional producer tag (e.g. list_files' listing fingerprint) so the
        # producer can find and reuse its own earlier artifact.
        source_ref=source_ref,
        user_id=str(user.id) if user else None,
        organization_id=str(organization.id) if organization else None,
    )

    try:
        from app.services.file_preview import generate_file_preview
        file.preview = generate_file_preview(file)
    except Exception:
        pass

    async with db.begin_nested():
        db.add(file)
        await db.flush()

        if report:
            from app.models.report_file_association import report_file_association
            from sqlalchemy import insert
            await db.execute(
                insert(report_file_association).values(
                    report_id=str(report.id),
                    file_id=str(file.id),
                )
            )

    _register_same_turn(file, runtime_ctx, report)
    return file


def _record_shape(rows: list) -> Dict[str, Any]:
    """Column names and types for the first rows of a table.

    Handed to the tool that consumes the artifact so it can write the reader
    from fact instead of inferring the schema from a 3-row preview.
    """
    columns: Dict[str, str] = {}
    for row in rows[:_SHAPE_SAMPLE_ROWS]:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            if key in columns and columns[key] != "null":
                continue
            if value is None:
                columns.setdefault(key, "null")
            elif isinstance(value, bool):
                columns[key] = "bool"
            elif isinstance(value, int):
                columns[key] = "int"
            elif isinstance(value, float):
                columns[key] = "float"
            elif isinstance(value, (dict, list)):
                columns[key] = "nested"
            else:
                columns[key] = "str"
    trimmed = dict(list(columns.items())[:_SHAPE_MAX_COLUMNS])
    return {
        "row_count": len(rows),
        "column_count": len(columns),
        "columns": trimmed,
        "columns_truncated": len(columns) > len(trimmed),
    }


def _is_loopback_url(url: str) -> bool:
    """True when a URL points back at this instance (a localhost/loopback host).

    Such a connection is a self-call to our own /api/mcp; calling it over HTTP
    re-enters the app, so on SQLite we must release the agent's transaction
    first to avoid the single-writer deadlock.
    """
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".localhost")


def _result_summary(tool_name: str, content_type: str, output: Dict[str, Any]) -> str:
    """Prose that tells the agent what it got and what to do with it next.

    Extracted from run_stream so the routing is testable on its own: which
    tool this names is the difference between the agent reading the records
    it asked for and generating pandas to re-fetch them.
    """
    # Route on `media` — what the artifact IS — rather than leaving the
    # choice to prose. Each media has exactly one right next tool, and
    # naming the wrong one is how a text result ends up in a codegen tool
    # that has no reader for it.
    summary = f"Executed '{tool_name}'"
    file_id = output.get("file_id")
    media = output.get("media")
    if file_id and content_type == "tabular":
        source = f" at '{output['tabular_path']}'" if output.get("tabular_path") else ""
        summary += (
            f" → saved as {output['file_name']}, file_id={file_id}."
            f" It holds {output['row_count']} records{source}."
        )
        # Whether the records above are the whole set decides the agent's
        # next move, so say which it is. Told only "saved to a file", it
        # spends a create_data round trip re-reading data it can already
        # see; told nothing about a cut, it answers from a partial list.
        if output.get("preview_truncated"):
            summary += (
                f" The first {output['preview_row_count']} are shown above —"
                " do NOT answer from those alone."
            )
            # When the server handed back its own cursor, paging the source
            # beats reading our copy: it is the only route that returns
            # records this call never fetched. `result_metadata` carries
            # whatever cursors/totals the envelope declared.
            if output.get("result_metadata"):
                summary += (
                    f" This response carried pagination metadata"
                    f" ({output['result_metadata']}) — to get records beyond"
                    f" this page, call '{tool_name}' again with the next"
                    " cursor/offset rather than re-reading the file."
                )
            summary += (
                f" To READ more of what was already fetched, use"
                f" read_file(file_id='{file_id}', offset=…) and page with the"
                " returned next_cursor; offsets are BYTE offsets into the"
                " JSON, so a window may start mid-record — that is fine for"
                " reading, not for parsing."
            )
        elif output.get("preview_is_full_payload"):
            summary += (
                " The COMPLETE response is shown above — the record list plus"
                " everything around it — so answer directly from it instead of"
                " re-reading the file."
            )
        elif output.get("tabular_path"):
            # Untruncated rows extracted from inside an envelope the budget
            # could not hold whole: the list is complete, the response is not.
            # Claiming "all shown" here is how a small sidecar list shadowing a
            # large record turned into a wrong answer.
            summary += (
                f" All records of that list are shown above, but the response"
                f" holds MORE outside '{output['tabular_path']}' that was NOT"
                f" inlined — if the answer may live outside the list, use"
                f" read_file(file_id='{file_id}') before answering."
            )
        else:
            summary += (
                " All of them are shown above — answer directly from them"
                " instead of re-reading the file."
            )
        summary += (
            f" To chart or aggregate the full set, use"
            f" create_data(source_file_ids=['{file_id}']);"
            f" use write_csv(source_file_ids=['{file_id}']) only if you need"
            " the table as a CSV file."
        )
        if output.get("candidate_paths"):
            summary += (
                " Other record lists in the same payload: "
                + ", ".join(output["candidate_paths"])
                + " — say so explicitly if you want one of those instead."
            )
    elif media == "text":
        summary += (
            f" → text saved as {output['file_name']}, file_id={file_id}."
            f" Read it with read_file(file_id='{file_id}') — page through it"
            " with offset/length. It has no table, so create_data and"
            " write_csv cannot load it unless it holds a regular,"
            " parseable pattern."
        )
    elif file_id and output.get("parse_skipped"):
        # Too big to analyze in-process, but the bytes are all on disk.
        # Say that plainly — an agent told only "no records found" will
        # assume the file is useless and go looking somewhere else.
        summary += (
            f" → saved as {output['file_name']}, file_id={file_id}."
            f" The response was {output.get('size_chars', 0):,} characters —"
            " too large to analyze here, so its structure was NOT inspected."
            " The file is complete JSON. To LOOK at it, use"
            f" read_file(file_id='{file_id}', offset=…) and page with the"
            " returned next_cursor. To analyze it, use"
            f" create_data(source_file_ids=['{file_id}']) or"
            f" write_csv(source_file_ids=['{file_id}']) and locate the"
            " record list yourself with"
            " pd.read_json(path, typ='series').to_dict(), or ask the tool"
            " for a narrower window / a page at a time."
        )
    elif file_id and output.get("preview") is not None and not output.get("preview_truncated"):
        # A small object (a write's receipt, one record): the preview IS the
        # response. Sending the agent to read_file invites a second look, and
        # for a write it read as "not confirmed" and the agent posted again.
        summary += (
            f" → saved as {output['file_name']} ({media}), file_id={file_id}."
            " The COMPLETE response is shown above — answer directly from it."
            f" Do not call '{tool_name}' again to check the result."
        )
    elif file_id:
        summary += (
            f" → saved as {output['file_name']} ({media}), file_id={file_id}."
            f" No record list was found in it. Inspect it with"
            f" read_file(file_id='{file_id}'), or extract a table with"
            f" write_csv(source_file_ids=['{file_id}']) if you can see one."
        )
    elif output.get("materialization_error"):
        # Never let a failed write look like "there was nothing to save".
        summary += (
            f" → the result could NOT be saved to a file"
            f" ({output['materialization_error']}). Only the truncated preview"
            " above is available; do not assume a file exists."
        )
    elif output.get("not_saved"):
        # Private content, deliberately not kept as a file: there is nothing
        # to re-read, so say where the rest is.
        summary += " → shown above, not saved as a file."
        if output.get("preview_truncated"):
            summary += (
                " The result was too large to show whole: call"
                f" '{tool_name}' again for a smaller part (a narrower window or"
                " the next offset) rather than answering from the cut."
            )
    elif output.get("row_count"):
        summary += f" → {output['row_count']} rows (inline)"
    else:
        summary += f" → {content_type} result"
    return summary + _files_summary(output)


def mcp_apps_enabled(organization_settings: Any) -> bool:
    """The org's MCP Apps switch (on unless an admin turned it off)."""
    if organization_settings is None:
        return True
    try:
        cfg = organization_settings.get_config("enable_mcp_apps")
    except Exception:
        return True
    value = getattr(cfg, "value", cfg)
    return value is not False


def _mcp_app_payload(organization_settings, connection, tool_record, tool_name,
                     arguments, raw_result, preview) -> Optional[Dict[str, Any]]:
    """What the chat needs to render a tool's MCP App, or None if it has none.

    ``tool_result`` is the CallToolResult verbatim. When it was too large to
    keep (see mcp_client.raw_call_tool_result) the app gets the same bounded
    text preview the chat shows, so it still receives a result.
    """
    if tool_record is None or not mcp_apps_enabled(organization_settings):
        return None
    from app.services.mcp_apps import tool_resource_uri
    uri = tool_resource_uri(getattr(tool_record, "metadata_json", None))
    if not uri:
        return None
    if raw_result is None:
        text = preview if isinstance(preview, str) else json.dumps(preview, default=str)
        raw_result = {
            "content": [{"type": "text", "text": text or ""}],
            "_meta": {"bagofwords/truncated": True},
        }
    return {
        "resource_uri": uri,
        "connection_id": str(connection.id),
        "tool_name": tool_name,
        "tool_input": arguments or {},
        "tool_result": raw_result,
    }


def _files_summary(output: Dict[str, Any]) -> str:
    """Tell the agent about files the tool returned, saved or not."""
    out = ""
    attached = output.get("attached_files") or []
    if attached:
        listed = ", ".join(
            f"{f['file_name']} ({f['mime_type']}, file_id={f['file_id']})" for f in attached
        )
        out += (
            f" The tool also returned {len(attached)} file(s), saved to this"
            f" session: {listed}. Open one with read_file(file_id=…) — images"
            " and PDFs are shown to you as pictures."
        )
    dropped = output.get("dropped_files") or []
    if dropped:
        listed = ", ".join(
            f"{d['mime_type']}{' ' + d['uri'] if d.get('uri') else ''} ({d['reason']})" for d in dropped
        )
        out += f" {len(dropped)} returned file(s) could NOT be saved: {listed}."
    return out


class ExecuteMCPTool(Tool):
    """Execute a tool on an MCP server or custom API endpoint."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="execute_mcp",
            description="""
            Purpose:
Execute a tool on a connected MCP server or custom API endpoint.
Returns the tool's output. EVERY successful call saves the FULL result to a file
and returns its `file_id` — tabular results as CSV, everything else as JSON or
text. As much of the result as fits the inline budget is returned in `preview`.
Read `preview_truncated` before deciding what to do next:
    - false → every detected record is above; when `preview_is_full_payload` is
      true the `preview` is the ENTIRE response verbatim. Answer from it
      directly; do not spend another call re-reading what you already have.
      (If `tabular_path` is set without `preview_is_full_payload`, the response
      carried more OUTSIDE that list — read_file if the answer may live there.)
    - true → `preview` holds the first `preview_row_count` of `row_count`
      records. Never answer from a partial list, and never rebuild the data
      from it — get the rest first.
Pick the next step by what you need, not by the result's type:
    - READ more records → read_file(file_id=…, offset=…), paging with the
      returned next_cursor. Byte-offset windows may start mid-record.
    - records this call never fetched → if the observation carries
      `result_metadata` with a cursor, call this tool again with it
    - chart or aggregate → create_data(source_file_ids=[file_id])
    - need it as a CSV → write_csv(source_file_ids=[file_id])
Never try to call this connection from generated Python — generated code has no
access to it.

Use when:
    - You need to fetch data from an external tool (Notion, Jira, Datadog, etc.)
    - You need to invoke an API endpoint to retrieve or submit data
    - The model never sees this tool: native mcp__ tools and call_tool are
      rewritten into it, so this description documents the shared path.

Argument typing — `arguments` is validated against the tool's real schema
before the call goes out, so match declared types exactly:
    - An arg typed "string" takes a STRING even when its content is JSON —
      serialize the JSON (vendors like monday and Jira use this shape for
      column/field maps).
    - An arg typed "integer" takes a NUMBER — a unix epoch is 1740787200,
      not "2026-03-01". An arg with enum= takes exactly one listed value;
      integer enums are numbers, not labels.
    - Nested <arg> elements = an OBJECT of that shape; <item> = an ARRAY of
      objects, not an array of strings.
    - Omit optional arguments you have no value for — never pass null or "".

Do not use when:
    - You need to query a SQL database (use create_data instead)
    - You need to read uploaded files (use inspect_data instead)
            """,
            category="both",
            version="1.0.0",
            input_schema=ExecuteMCPInput.model_json_schema(),
            output_schema=ExecuteMCPOutput.model_json_schema(),
            tags=["mcp", "tools", "api", "execution"],
            timeout_seconds=60,
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ExecuteMCPInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ExecuteMCPOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        runtime_ctx.pop("_mcp_policy_approval", None)
        runtime_ctx.pop("_remote_shell_authorized", None)
        runtime_ctx.pop("_mcp_via_agent", None)
        runtime_ctx.pop("_side_effect_dispatched", None)
        data = ExecuteMCPInput(**tool_input)
        organization_settings = runtime_ctx.get("settings")

        yield ToolStartEvent(type="tool.start", payload={
            "title": f"Executing {data.tool_name}",
            "connection_id": data.connection_id,
        })

        db = runtime_ctx.get("db")
        report = runtime_ctx.get("report")
        organization = runtime_ctx.get("organization")
        # The run's user — needed so per-user OAuth connections (custom_api /
        # mcp with auth_policy=user_required) resolve THIS user's access token
        # instead of falling back to the connection's system credentials (which,
        # for an oauth_app connection, carry no user token → the call goes out
        # unauthenticated and X returns 401).
        user = runtime_ctx.get("user") or runtime_ctx.get("current_user")
        if not db or not organization:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {"success": False, "error_message": "Missing database session or organization context."},
                    "observation": {"summary": "Missing context", "success": False},
                },
            )
            return

        # Validate connection belongs to org and tool is enabled
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "resolving_connection"})
        from sqlalchemy import select
        from app.models.connection import Connection
        from app.models.connection_tool import ConnectionTool
        from app.services.connection_service import ConnectionService
        from app.data_sources.clients.connector_actions import CALLABLE_TOOL_CONNECTION_TYPES

        # Resolve connection — only allow MCP/API connections on the agents
        # this run executes against. The run's agents are the scope when the
        # agent loop supplies them: an Auto report has no attachments, so
        # scoping by the report alone left every connection in the org
        # callable by id. Other callers fall back to the report's agents.
        from sqlalchemy import or_
        report = runtime_ctx.get("report")
        allowed_conn_ids = set()
        run_agent_ids = runtime_ctx.get("run_agent_ids")
        enforce_scope = run_agent_ids is not None
        if enforce_scope:
            if run_agent_ids:
                from app.models.domain_connection import domain_connection
                rows = await db.execute(
                    select(domain_connection.c.connection_id)
                    .where(domain_connection.c.data_source_id.in_([str(i) for i in run_agent_ids]))
                )
                allowed_conn_ids = {str(r[0]) for r in rows.all()}
        elif report:
            for ds in (report.data_sources or []):
                for conn in (ds.connections or []):
                    if conn.type in CALLABLE_TOOL_CONNECTION_TYPES:
                        allowed_conn_ids.add(str(conn.id))
            enforce_scope = bool(allowed_conn_ids)

        conn_result = await db.execute(
            select(Connection).where(
                or_(
                    Connection.id == data.connection_id,
                    Connection.name == data.connection_id,
                ),
                Connection.organization_id == str(organization.id),
                Connection.type.in_(list(CALLABLE_TOOL_CONNECTION_TYPES)),
            )
        )
        connection = conn_result.scalars().first()

        # Verify connection is on one of the agents in scope
        if connection and enforce_scope and str(connection.id) not in allowed_conn_ids:
            connection = None
        if not connection:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {"success": False, "error_message": f"Connection '{data.connection_id}' not found.",
                               "failure_kind": "connection_unavailable"},
                    "observation": {
                        "summary": (f"Connection '{data.connection_id}' not found: it does not exist, was removed, "
                                    "or is not on an agent this conversation can use. Do not retry; tell the user "
                                    "the connection is unavailable here."),
                        "success": False, "failure_kind": "connection_unavailable",
                    },
                },
            )
            return

        # Feature gate: the org's "MCP & Custom API Tools" switch governs
        # external tool providers only. Built-in connector actions (Outlook,
        # Teams, Exchange, GitLab) and remote servers follow their own
        # connection settings and policy (app/services/tool_availability.py).
        from app.services.tool_availability import connection_type_enabled
        if not connection_type_enabled(connection.type, organization_settings):
            await log_tool_audit(
                runtime_ctx,
                action="tool.access_blocked_by_policy",
                resource_type="report",
                resource_id=str(runtime_ctx.get("report").id) if runtime_ctx.get("report") else None,
                details={"tool": "execute_mcp", "policy": "enable_mcp_tools",
                         "tool_name": data.tool_name, "connection_id": str(connection.id)},
            )
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {"success": False, "error_message": "MCP tools are disabled for this organization.",
                               "blocked_by_policy": "org_mcp_disabled", "failure_kind": "feature_disabled"},
                    "observation": {
                        "summary": "execute_mcp blocked: enable_mcp_tools is disabled. An organization admin "
                                   "turned off MCP and custom API tools (Settings > AI). Tell the user; do not retry.",
                        "success": False, "failure_kind": "feature_disabled",
                    },
                },
            )
            return

        # Persist display identity on authorized execution paths, including failures.
        # Never expose credentials or the full connection configuration.
        connection_info = {"connection_id": str(connection.id), "connection_name": connection.name,
                           "connection_type": connection.type}
        if connection.type in ("remote_ssh", "remote_smb"):
            import json
            config = json.loads(connection.config) if isinstance(connection.config, str) else connection.config
            connection_info["execution_target"] = {"server": config.get("host"), "port": config.get("port", 22)}

        if connection.type in ("remote_ssh", "remote_smb"):
            from app.services.remote_server_access import remote_run_access
            remote_agent_ids = run_agent_ids if run_agent_ids is not None else [str(ds.id) for ds in (getattr(report, "data_sources", None) or [])]
            if not await remote_run_access(db, connection, user, remote_agent_ids):
                yield self._policy_end_event(data.tool_name, "Remote connection is not accessible through this run's agents.", blocked_by="deny",
                                             extra_output={"failure_kind": "connection_unavailable"})
                return

        # Emit connection name so the UI can show it during streaming
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "connection_resolved", **connection_info})

        # The tool must be in this connection's catalog. A name that isn't is
        # refused here, before context forwarding (which may resolve credentials
        # over the network), the policy checks and the call itself.
        tool_result = await db.execute(
            select(ConnectionTool).where(
                ConnectionTool.connection_id == str(connection.id),
                ConnectionTool.name == data.tool_name,
            )
        )
        tool_record = tool_result.scalar_one_or_none()
        if tool_record is None:
            logger.info(f"execute_mcp: refused unlisted tool {data.tool_name!r} on connection {connection.id}")
            ev = self._policy_end_event(
                data.tool_name,
                f"Tool '{data.tool_name}' is not in this connection's tool list. Refresh the tool list and try again.",
                blocked_by="unknown_tool",
            )
            ev.payload["output"].update(connection_info)
            yield ev
            return

        # Resolve per-user context forwarding (identity/membership → headers +
        # custom_metadata). Locked metadata fields clobber the model's values;
        # ai fields fill only where the model left a gap. Done here — before the
        # policy confirmation and the call — so the audited/confirmed payload is
        # exactly what the MCP server receives.
        from app.services.mcp_context_injection import (
            resolve_mcp_context,
            apply_metadata_injection,
        )
        from app.utils.request_metadata import completion_request_metadata
        forward_ctx = None
        try:
            # The question's prompt.metadata feeds the connection's Dynamic params.
            forward_ctx = await resolve_mcp_context(
                db, connection, user, organization,
                request_metadata=completion_request_metadata(runtime_ctx.get("head_completion")),
            )
        except Exception as e:
            logger.warning(f"execute_mcp: context forwarding resolve failed: {e}")
        if forward_ctx is not None:
            if forward_ctx.blocking_missing:
                missing = ", ".join(forward_ctx.blocking_missing)
                yield ToolEndEvent(
                    type="tool.end",
                    payload={
                        "output": {"success": False, "error_message": f"Missing required user context: {missing}."},
                        "observation": {"summary": f"Blocked: missing required user context ({missing})", "success": False},
                    },
                )
                return
            if data.arguments is None:
                data.arguments = {}
            apply_metadata_injection(data.arguments, forward_ctx)

        # Capture the tool's declared input schema up front so that, on any
        # downstream failure, we can hand the agent the *correct* argument shape
        # in the observation. Without this the agent only learns what was wrong
        # (e.g. "invalid search field") and keeps re-guessing argument names.
        tool_input_schema = getattr(tool_record, "input_schema", None)
        # Hide admin-locked metadata fields from the schema echoed back on failure,
        # so the agent never sees (and never re-guesses) server-injected fields.
        if tool_input_schema:
            try:
                import json as _json
                from app.services.mcp_context_injection import filter_locked_from_schema
                _cfg = connection.config
                if isinstance(_cfg, str):
                    _cfg = _json.loads(_cfg)
                tool_input_schema = filter_locked_from_schema(tool_input_schema, _cfg or {})
            except Exception:
                pass
        # MCP Apps: a tool whose _meta.ui.visibility leaves out "model" exists
        # only for its app's UI (e.g. a refresh button). The spec makes hiding
        # it from the agent a MUST; it is filtered out of every catalog the
        # model sees, and a call by name is refused here as well.
        from app.services.mcp_apps import model_visible
        if not model_visible(getattr(tool_record, "metadata_json", None)):
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {**connection_info, "success": False,
                               "error_message": f"Tool '{data.tool_name}' can only be called from its app UI."},
                    "observation": {"summary": f"Tool '{data.tool_name}' is app-only; the agent cannot call it.",
                                    "success": False},
                },
            )
            return
        if not tool_record.is_enabled:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {**connection_info, "success": False, "error_message": f"Tool '{data.tool_name}' is disabled.",
                               "blocked_by_policy": "disabled", "failure_kind": "tool_disabled",
                               "disabled_at": "connection"},
                    "observation": {
                        "summary": (f"Tool '{data.tool_name}' is disabled by admin on the connection "
                                    f"'{connection.name}'. Do not retry; tell the user a connection admin can "
                                    "turn it on in the connection's Tools tab."),
                        "success": False, "failure_kind": "tool_disabled",
                    },
                },
            )
            return

        # Enforce the effective tool policy (user pref > agent overlay > default).
        # deny blocks, ask pauses the run for user approval, auto delegates the
        # decision to a small-model judge. A tool missing from the catalog was
        # refused above, so every call reaching here has its ConnectionTool row.
        policy_gate = self._enforce_policy(
            db, connection, tool_record, data, runtime_ctx, report
        )
        async for ev in policy_gate:
            if isinstance(ev, ToolEndEvent):
                ev.payload["output"].update(connection_info)
                yield ev
                return
            yield ev

        # Validate arguments against the tool's own schema BEFORE going to the
        # network. We already hold the schema locally, so a shape error costs
        # nothing to catch here — whereas the remote equivalent costs a full
        # round trip and comes back as a vendor string that usually doesn't name
        # the offending field. The failure payload carries the schema, so the
        # agent gets the mismatch and the correct shape in one observation.
        if tool_input_schema:
            from app.ai.tools.mcp_schema import validate_arguments

            ok, arg_errors = validate_arguments(data.arguments, tool_input_schema)
            if not ok:
                logger.info(
                    "execute_mcp: local schema validation rejected %s: %s",
                    data.tool_name, "; ".join(arg_errors),
                )
                yield ToolEndEvent(
                    type="tool.end",
                    payload=self._failure_payload(
                        data.tool_name,
                        "Arguments do not match the tool's input schema — "
                        + "; ".join(arg_errors),
                        tool_input_schema,
                        extra_output=connection_info,
                    ),
                )
                return

        from app.services import mcp_cooldown
        cooldown_key = (str(organization.id), str(getattr(user, "id", "system")), str(connection.id))
        remaining = mcp_cooldown.remaining(cooldown_key)
        if remaining:
            yield ToolEndEvent(type="tool.end", payload=self._failure_payload(
                data.tool_name, f"Rate limit: retry after {remaining} seconds", tool_input_schema,
                extra_output=connection_info))
            return

        # Construct client and call tool
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "calling_tool"})
        stop = runtime_ctx.get("sigkill_event")
        if stop is not None and stop.is_set():
            approval = {**(runtime_ctx.get("_mcp_policy_approval") or {}), "cancelled": True, "timed_out": False}
            yield self._policy_end_event(
                data.tool_name, "Cancelled before execution.", blocked_by="ask",
                guidance="The user stopped the run. Do not execute this call.",
                extra_output={**connection_info, "approval": approval,
                              "outcome": "cancelled", "execution_state": "not_started"},
            )
            return

        from app.services import unconfirmed_writes
        is_write = self._is_write(tool_record, connection, data.tool_name)
        delivery_key = self._delivery_key(runtime_ctx, connection, data, report)
        try:
            # A configured MCP/API connection is ALWAYS called over its own wire.
            # We deliberately do NOT substitute a same-named BOW built-in tool for
            # the connection's call — that would run the wrong tool for an external
            # server (e.g. a Tableau or other-instance `create_report`) and skip
            # identity forwarding. Pass the run's user so per-user OAuth creds
            # resolve to their token (system creds carry none for oauth_app).
            service = ConnectionService()
            # Forward resolved identity headers (static + per-user injected).
            header_overrides = (
                {"headers": forward_ctx.headers}
                if forward_ctx is not None and forward_ctx.has_headers
                else None
            )
            # Clients that rank the user's identity above the request's other
            # headers (Custom API) take it apart from the static ones; the
            # rest never see this key (construct_client narrows to the
            # constructor's parameters).
            from app.services.mcp_context_injection import identity_header_overrides
            identity_headers = identity_header_overrides(forward_ctx)
            if identity_headers:
                header_overrides = {**(header_overrides or {}), "identity_headers": identity_headers}
            client = await service.construct_client(
                db, connection, user, config_overrides=header_overrides
            )
            server_url = getattr(client, "server_url", "") or ""
            # Loopback connection (this instance's own /api/mcp): the HTTP
            # self-call re-enters the app and would deadlock SQLite's single
            # writer while we hold the agent session. Release our transaction
            # first — expire_on_commit=False keeps ORM objects usable afterwards.
            if _is_loopback_url(server_url):
                await self._release_db(db)
            logger.info(f"execute_mcp: Calling remote MCP: {server_url or '?'}")
            from app.data_sources.clients.mcp_client import McpClient, is_read_only_tool
            if is_write:
                # From here the request may reach the provider. It is sent at
                # most once: the runner must not re-run this tool after a
                # timeout or an error (ToolRunner honours the flag), and until
                # an answer arrives the call counts as unconfirmed.
                runtime_ctx["_side_effect_dispatched"] = True
                unconfirmed_writes.begin(delivery_key)
            if isinstance(client, McpClient):
                # Read-only tools may be retried after a dropped connection.
                result = await client.acall_tool(
                    data.tool_name, data.arguments,
                    read_only=is_read_only_tool(getattr(tool_record, "metadata_json", None)),
                )
            else:
                from app.data_sources.clients.remote_server_client import RemoteServerClient
                if isinstance(client, RemoteServerClient) and data.tool_name == "execute_shell":
                    approval = runtime_ctx.get("_mcp_policy_approval") or {}
                    if not (approval.get("approved") or runtime_ctx.pop("_remote_shell_authorized", False)):
                        raise PermissionError("Remote shell requires policy authorization")
                    result = await client.acall_authorized(data.tool_name, data.arguments)
                else:
                    result = await client.acall_tool(data.tool_name, data.arguments)
            logger.info(f"execute_mcp: Remote call returned success={result.get('success')}, error={result.get('error')}")
        except BaseException as e:
            # Whether the provider got the request decides everything after:
            # a lost answer to a write is "unknown", never "failed, try again".
            dispatched = bool(runtime_ctx.get("_side_effect_dispatched"))
            lost_answer = is_write and dispatched and unconfirmed_writes.delivery_unknown(e)
            if lost_answer:
                unconfirmed_writes.mark_unknown(delivery_key)
            elif not isinstance(e, Exception):
                # Cancelled mid-flight (the runner's watchdog, a stop): the
                # entry stays "in flight", which blocks an automatic repeat.
                raise
            else:
                unconfirmed_writes.settle(delivery_key)
            if not isinstance(e, Exception):
                raise
            mcp_cooldown.record(cooldown_key, str(e))
            logger.error(f"execute_mcp: Tool call failed: {e}", exc_info=True)
            from app.errors.capability import classify_exception
            yield ToolEndEvent(
                type="tool.end",
                payload=self._failure_payload(data.tool_name, str(e), tool_input_schema,
                    outcome=("delivery_unknown" if lost_answer
                             else "execution_timed_out" if isinstance(e, TimeoutError) else "failed"),
                    failure_kind=None if lost_answer else classify_exception(e),
                    extra_output={**connection_info, "approval": runtime_ctx.get("_mcp_policy_approval")}),
            )
            return

        if not result.get("success"):
            error_code = result.get("error_code", "failed")
            # "No answer" in either spelling: a provider client's lost reply,
            # or a remote command that timed out and may still be running.
            if error_code in ("delivery_unknown", "execution_timed_out") and is_write:
                unconfirmed_writes.mark_unknown(delivery_key)
            else:
                # The provider answered: nothing is pending for this call.
                unconfirmed_writes.settle(delivery_key)
            mcp_cooldown.record(cooldown_key, result.get("error", ""))
            from app.errors.capability import classify_result
            yield ToolEndEvent(
                type="tool.end",
                payload=self._failure_payload(data.tool_name, result.get("error", "Unknown error"), tool_input_schema,
                    outcome=error_code,
                    failure_kind=classify_result(result),
                    extra_output={**connection_info, "approval": runtime_ctx.get("_mcp_policy_approval"),
                                  **({"missing_scopes": result["missing_scopes"]} if result.get("missing_scopes") else {}),
                                  **({"execution_result": result.get("data")} if data.tool_name == "execute_shell" else {})}),
            )
            return
        unconfirmed_writes.settle(delivery_key)

        # Handle result based on content type
        content_type = result.get("content_type", "json")
        result_data = result.get("data")

        output = {
            "success": True,
            "content_type": content_type,
            "connection_name": connection.name,
            "file_id": None,
            "file_name": None,
            "row_count": None,
            "preview": None,
            "error_message": None,
        }
        output.update(connection_info)
        # Persist policy outcomes with the result so the UI (after rehydration)
        # and the planner's conversation digest can see them.
        policy_verdict = runtime_ctx.pop("_mcp_policy_verdict", None)
        if policy_verdict:
            output["policy_verdict"] = policy_verdict
        via_agent = runtime_ctx.pop("_mcp_via_agent", None)
        if via_agent:
            output["via_agent"] = via_agent
        approval = runtime_ctx.pop("_mcp_policy_approval", None)
        if approval:
            output["approval"] = approval

        # Providers hand back a bare array, an envelope-wrapped table
        # ({"data": [...], "pages": {...}}), or a payload they simply labelled
        # "json" — so locate the rows ourselves instead of trusting the label.
        # Without this a wrapped table is saved as an opaque .json blob and the
        # rows never reach the analysis stack.
        table_rows, table_path = (None, "")
        if content_type in ("tabular", "json"):
            table_rows, table_path = find_table(result_data)
        elif content_type == "text":
            # A provider that labels its output "text" may still be handing back
            # CSV, NDJSON, or JSON its own parse missed. Reading it as prose
            # loses a real table, so sniff before believing the label.
            kind, sniffed_rows = parse_text_payload(result_data)
            if sniffed_rows:
                table_rows, table_path = sniffed_rows, ""
                output["parsed_from_text"] = kind

        # Invariant: a successful call leaves exactly ONE durable artifact plus a
        # pointer to it, and that artifact is the payload AS RECEIVED.
        #
        # It used to be a derived CSV whenever rows were spotted, which put a
        # heuristic on the critical path: whatever `find_table` picked was the
        # only thing that survived to disk, and everything it didn't pick — the
        # envelope's cursors, sibling lists, nested objects (pandas writes those
        # as Python reprs, which don't even parse back) — was gone. Saving the
        # response verbatim makes the detector advisory: `tabular_path` and
        # `candidate_paths` tell the consumer where the rows are, and a wrong
        # guess costs one key lookup instead of the data. A CSV is still one
        # write_csv call away for anyone who wants the file.
        inline_budget = _inline_budget(
            organization_settings,
            getattr(runtime_ctx.get("model"), "context_window_tokens", None),
        )

        if table_rows is not None:
            content_type = "tabular"
            output["content_type"] = content_type
            output["row_count"] = len(table_rows)
            preview, shown, rows_truncated, is_full = _inline_preview(
                result_data, table_rows, table_path, inline_budget
            )
            output["preview"] = preview
            output["preview_row_count"] = shown
            # State the cut explicitly. A silently-shortened list reads as the
            # complete result, and an agent that believes it has all 40 records
            # will answer from the 12 it can see.
            output["preview_truncated"] = rows_truncated
            if is_full:
                output["preview_is_full_payload"] = True
            if table_path:
                output["tabular_path"] = table_path
                # Keep the envelope's cursors/totals — they're how the agent
                # knows whether it has the whole result set.
                metadata = envelope_metadata(result_data, table_path)
                if metadata:
                    output["result_metadata"] = metadata
            # Runner-up row lists, so a wrong pick is visible and correctable
            # rather than silent.
            others = [p for p, _ in table_candidates(result_data) if p != table_path]
            if others:
                output["candidate_paths"] = others[:5]
            output["record_shape"] = _record_shape(table_rows)
        elif content_type == "text":
            text = result_data if isinstance(result_data, str) else str(result_data)
            limit = inline_budget or 3000
            if len(text) > limit:
                output["preview"] = text[:limit] + f"… [truncated, {len(text)} total chars]"
                output["preview_truncated"] = True
            else:
                output["preview"] = text
        else:
            import json
            limit = inline_budget or 3000
            try:
                preview_str = json.dumps(result_data, default=str)
                if len(preview_str) <= limit:
                    output["preview"] = result_data
                else:
                    # Truncated preview so the model can see the structure
                    output["preview"] = preview_str[:limit] + f"… [truncated, {len(preview_str)} total chars]"
                    output["preview_truncated"] = True
            except Exception:
                output["preview"] = str(result_data)[:limit]

        # A response too large to parse comes back as an unparsed string. It is
        # still JSON, and saying otherwise is worse than not checking at all:
        # the artifact lands as .txt, the consumer is told to read prose, and it
        # never finds records that are plainly in the file.
        if result.get("parse_skipped"):
            output["parse_skipped"] = True
            output["size_chars"] = result.get("size_chars")
            artifact_kind, artifact_payload = "json_text", result_data
        elif isinstance(result_data, str):
            artifact_kind, artifact_payload = "text", result_data
        else:
            artifact_kind, artifact_payload = "json", result_data
        # A built-in read of the user's own private content (a meeting
        # transcript read with their token) declares keep_copy=False: the agent
        # sees the result, but no file is left with the report for anyone it is
        # shared with to open.
        keep_copy = (getattr(tool_record, "metadata_json", None) or {}).get("keep_copy", True) is not False
        if not keep_copy:
            output["media"] = "none"
            output["not_saved"] = True
        else:
            yield ToolProgressEvent(
                type="tool.progress",
                payload={"stage": f"materializing_{artifact_kind}"},
            )
            try:
                if artifact_kind == "text":
                    file_record = await self._materialize_to_text(
                        artifact_payload, data.tool_name, runtime_ctx
                    )
                elif artifact_kind == "json_text":
                    # Already-serialized JSON: write the bytes through untouched
                    # rather than round-tripping 8 MB through json.dump.
                    file_record = await self._materialize_to_text(
                        artifact_payload, data.tool_name, runtime_ctx, extension="json",
                        content_type="application/json",
                    )
                else:
                    file_record = await self._materialize_to_json(
                        artifact_payload, data.tool_name, runtime_ctx
                    )
                output["file_id"] = str(file_record.id)
                output["file_name"] = file_record.filename
                output["media"] = "json" if artifact_kind == "json_text" else artifact_kind
            except Exception as e:
                # Do NOT swallow this. An empty file_id reads exactly like "there
                # was nothing to save", so the agent moves on believing the data is
                # somewhere it isn't.
                logger.warning(f"execute_mcp: {artifact_kind} materialization failed: {e}")
                output["media"] = "none"
                output["materialization_error"] = str(e)
                if table_rows is not None and not output.get("preview_is_full_payload"):
                    # The inline copy is now the ONLY copy, so spend the full budget
                    # on it rather than the 10 rows this used to salvage. (A preview
                    # already holding the whole payload is left alone — re-fitting
                    # would swap the complete response for a subset of it.)
                    fitted, rows_truncated = _fit_rows(table_rows, inline_budget or _MAX_INLINE_CHARS)
                    output["preview"] = fitted
                    output["preview_row_count"] = len(fitted)
                    output["preview_truncated"] = rows_truncated

        # If the tool returned a file blob (e.g. a Drive download), materialize
        # it into a session File so the analysis stack can use it — same path as
        # read_mcp_resource / uploaded files. Sets session_file_id for the agent
        # to pass to inspect_data / create_data.
        # Every file is attached, alongside the data artifact above — a tool
        # that returns text AND a file (GitHub's "downloaded" note + the file
        # body) must not lose the file because the text already took file_id.
        binaries = result.get("binaries") or []
        if binaries:
            import base64
            from ._file_tool_common import attach_drive_file_to_session, ext_for_mime
            attached: list = []
            dropped: list = []
            for idx, b in enumerate(binaries):
                mime = b.get("mime_type") or "application/octet-stream"
                uri = b.get("uri")
                if len(attached) >= _MAX_ATTACHED_FILES:
                    dropped.append({"mime_type": mime, "uri": uri, "reason": "too many files in one result"})
                    continue
                try:
                    raw = base64.b64decode(b.get("blob_b64") or "", validate=False)
                except Exception:
                    dropped.append({"mime_type": mime, "uri": uri, "reason": "invalid base64"})
                    continue
                if not ext_for_mime(mime):
                    dropped.append({"mime_type": mime, "uri": uri, "bytes": len(raw),
                                    "reason": "file type cannot be opened here"})
                    continue
                base = (str(uri or "").rstrip("/").split("/")[-1]) or data.tool_name
                name = base if uri or len(binaries) == 1 else f"{base}_{idx + 1}"
                sid = await attach_drive_file_to_session(
                    runtime_ctx, filename=name, content_bytes=raw, mime_type=mime,
                )
                if sid:
                    attached.append({"file_id": sid, "file_name": name, "mime_type": mime})
                else:
                    dropped.append({"mime_type": mime, "uri": uri, "bytes": len(raw),
                                    "reason": "could not be saved (empty or over the size cap)"})
            if attached:
                output["attached_files"] = attached
                output["session_file_id"] = attached[0]["file_id"]
            if dropped:
                output["dropped_files"] = dropped

        # MCP Apps: the tool renders into a ui:// app. The chat shows it next to
        # this call and hands it the arguments and the result as the server
        # sent them. UI-only — nothing here reaches the model's observation.
        mcp_app = _mcp_app_payload(
            organization_settings, connection, tool_record, data.tool_name,
            data.arguments, result.get("raw_result"), output.get("preview"),
        )
        if mcp_app:
            output["mcp_app"] = mcp_app

        # Audit
        await log_tool_audit(
            runtime_ctx,
            action="tool.mcp_executed",
            resource_type="report",
            resource_id=str(report.id) if report else None,
            details={
                "tool": "execute_mcp",
                "connection_id": data.connection_id,
                "tool_name": data.tool_name,
                "content_type": content_type,
                "file_id": output.get("file_id"),
                # The agent whose rule authorized the call (an 'allow' call
                # has no separate decision event).
                "via_agent": output.get("via_agent"),
            },
        )

        summary = _result_summary(data.tool_name, content_type, output)

        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": output,
                "observation": {
                    "summary": summary,
                    "content_type": content_type,
                    "file_id": output.get("file_id"),
                    # The artifact descriptor travels on the observation too, so
                    # it survives the planner's past-observation compaction —
                    # a later turn still knows what the file holds and how to
                    # read it without re-running the call.
                    "media": output.get("media"),
                    "file_name": output.get("file_name"),
                    "attached_files": output.get("attached_files"),
                    "dropped_files": output.get("dropped_files"),
                    "tabular_path": output.get("tabular_path"),
                    "candidate_paths": output.get("candidate_paths"),
                    "record_shape": output.get("record_shape"),
                    # Absence of tabular_path means "unknown", not "flat", when
                    # the payload was never parsed — the consumer must be told
                    # which it is or it will pick the wrong reader.
                    "parse_skipped": output.get("parse_skipped"),
                    "size_chars": output.get("size_chars"),
                    "materialization_error": output.get("materialization_error"),
                    "preview": output.get("preview"),
                    # Whether `preview` is the whole result or a leading slice.
                    # Without it the agent cannot tell a complete 12-record
                    # answer from the first 12 of 4,000.
                    "preview_truncated": output.get("preview_truncated"),
                    "preview_row_count": output.get("preview_row_count"),
                    # True when `preview` is the response verbatim (envelope
                    # included), not just the detected record list.
                    "preview_is_full_payload": output.get("preview_is_full_payload"),
                    "row_count": output.get("row_count"),
                    "success": True,
                },
            },
        )

    async def _enforce_policy(
        self, db, connection, tool_record, data, runtime_ctx: Dict[str, Any], report
    ) -> AsyncIterator[ToolEvent]:
        """Yield policy events for one call; a ToolEndEvent means 'blocked'.

        Completing without a ToolEndEvent means the call is approved and the
        caller proceeds to execute the tool.
        """
        import asyncio
        import json
        from uuid import uuid4
        from app.services.tool_policy_service import (
            ToolPolicyService,
            TOOL_POLICY_ALLOW,
            TOOL_POLICY_ASK,
            TOOL_POLICY_DENY,
        )
        from app.ai.tools.schemas import ToolConfirmationEvent

        runtime_ctx.pop("_mcp_policy_approval", None)
        user = runtime_ctx.get("user") or runtime_ctx.get("current_user")
        # Agents in this run that own the connection — their overlay applies.
        # The run's agents when known (an Auto report has none attached, which
        # silently skipped per-agent overrides such as a disabled tool).
        run_agent_ids = runtime_ctx.get("run_agent_ids")
        if run_agent_ids is not None:
            from sqlalchemy import select
            from app.models.domain_connection import domain_connection
            ds_ids = [str(r[0]) for r in (await db.execute(
                select(domain_connection.c.data_source_id).where(
                    domain_connection.c.connection_id == str(connection.id),
                    domain_connection.c.data_source_id.in_([str(i) for i in run_agent_ids] or [""]),
                )
            )).all()]
        else:
            ds_ids = [
                str(ds.id)
                for ds in (getattr(report, "data_sources", None) or [])
                if any(str(c.id) == str(connection.id) for c in (ds.connections or []))
            ]
        policy_svc = ToolPolicyService()
        resolution = await policy_svc.resolve_for_run(
            db, tool=tool_record, data_source_ids=ds_ids, user=user
        )

        # The agent this call goes through: its rule applied above. Shown on
        # the approval card, the tool result and the audit trail.
        via_agent = None
        if resolution.via_agent_id:
            from app.models.data_source import DataSource
            ds = await db.get(DataSource, resolution.via_agent_id)
            via_agent = {"id": resolution.via_agent_id, "name": getattr(ds, "name", None)}
        runtime_ctx["_mcp_via_agent"] = via_agent

        if not resolution.is_enabled:
            yield self._policy_end_event(
                data.tool_name,
                f"Tool '{data.tool_name}' is disabled for this agent.",
                blocked_by="disabled",
                guidance="Do not retry; tell the user the agent's owner can turn it on in the agent's Tools panel.",
                extra_output={"failure_kind": "tool_disabled", "disabled_at": "agent"},
            )
            return

        effective = resolution.effective
        remote_shell = connection.type == "remote_ssh" and data.tool_name == "execute_shell"
        if remote_shell:
            from app.services.remote_shell_policy import effective_shell_policy
            effective = await effective_shell_policy(db, connection, tool_record, resolution, user, data.arguments, getattr(report, "id", None) if ToolPolicyService.report_grants_apply(runtime_ctx) else None)

        # Run-level permission mode (Auto / Ask / Allow all) — see
        # app/services/tool_permission_mode.py. Resolved here so every audit
        # record below can name it.
        from app.services import tool_permission_mode as pm
        # watched: a person can answer a card for this run. grants: the
        # report's grants (its "for this report" answers and Allow all) apply,
        # also to a hidden sub-agent turn that cannot show a card.
        watched = ToolPolicyService.is_interactive_run(runtime_ctx)
        grants = ToolPolicyService.report_grants_apply(runtime_ctx)
        pm_settings = await self._current_permission_settings(db, runtime_ctx)
        run_user_is_owner = bool(
            user is not None and report is not None
            and str(getattr(report, "user_id", "") or "") == str(user.id)
        )
        # The cap is the strictest across every agent in the run, not only the
        # agents that own this connection.
        run_agents = (
            [str(i) for i in run_agent_ids] if run_agent_ids is not None
            else [str(ds.id) for ds in (getattr(report, "data_sources", None) or [])]
        )
        mode = pm.effective_mode(
            await self._current_report_mode(db, report), pm_settings,
            agent_caps=await self._agent_mode_caps(db, run_agents),
            allow_all_permitted=grants and run_user_is_owner,
        )
        # Every decision record carries the same explanation: the policy that
        # applied and where it came from. Never the arguments or the task.
        effect = getattr(tool_record, "effect", None)
        locked = bool(getattr(tool_record, "policy_locked", False))
        audit_base = {
            "tool": "execute_mcp", "tool_name": data.tool_name,
            "connection_id": str(connection.id), "permission_mode": mode,
            "policy": effective, "admin_policy": resolution.admin_policy,
            "user_policy": resolution.user_policy, "effect": effect,
            "policy_locked": locked, "via_agent": via_agent,
        }

        # Built-in blocklist: checked before the per-tool setting, so neither a
        # mode nor a per-tool 'allow' can run a catastrophic call.
        # The check is CPU-bound (sqlglot), so it runs off the event loop, and the
        # session is committed first so no transaction or SQLite writer lock is
        # held across it (as before the judge call below).
        from app.services.tool_blocklist import block_reason
        await self._release_db(db)
        blocked = await asyncio.to_thread(
            block_reason, tool_name=data.tool_name, arguments=data.arguments, remote_shell=remote_shell,
            input_schema=getattr(tool_record, "input_schema", None))
        if blocked:
            await log_tool_audit(
                runtime_ctx, action="tool.auto_policy_decision", resource_type="report",
                resource_id=str(report.id) if report else None,
                details={**audit_base, "approved": False, "reason": blocked, "decided_by": pm.BY_BLOCKLIST,
                         "verdict": pm.VERDICT_REFUSE},
            )
            yield self._policy_end_event(
                data.tool_name,
                f"Tool '{data.tool_name}' was refused by the built-in safety blocklist ({blocked}).",
                blocked_by="blocklist",
                guidance="This action is never run automatically. Do not retry it; "
                         "if it is really needed, tell the user to do it themselves.",
                extra_output={"policy_reason": blocked, "failure_kind": "policy_denied"},
            )
            return

        # An earlier identical call left without a confirmed answer (a
        # timeout after the request went out): the provider may already have
        # acted. It is never sent again automatically, whatever the policy,
        # 'allow' included; a person decides (app/services/unconfirmed_writes.py).
        unconfirmed = effective != TOOL_POLICY_DENY and self._unconfirmed_delivery(
            runtime_ctx, connection, tool_record, data, report) is not None

        if effective == TOOL_POLICY_ALLOW and not unconfirmed:
            if remote_shell:
                runtime_ctx["_remote_shell_authorized"] = True
            return

        if effective == TOOL_POLICY_DENY:
            await log_tool_audit(
                runtime_ctx,
                action="tool.access_blocked_by_policy",
                resource_type="report",
                resource_id=str(report.id) if report else None,
                details={**audit_base, "policy": "deny", "decided_by": pm.BY_POLICY,
                         "verdict": pm.VERDICT_REFUSE},
            )
            yield self._policy_end_event(
                data.tool_name,
                f"Tool '{data.tool_name}' is denied by policy and cannot be executed.",
                blocked_by="deny",
                guidance="Continue the task without it.",
                extra_output={"failure_kind": "policy_denied",
                              "denied_by": "user" if resolution.user_policy == TOOL_POLICY_DENY
                              and resolution.admin_policy != TOOL_POLICY_DENY else "admin"},
            )
            return

        # From here the per-tool setting is 'ask' or 'auto' (or an unconfirmed
        # repeat); the mode decides what happens: run, refuse or ask the user.
        # Mandatory ask: nothing below turns it into a run without a person.
        #   - a strict shell, or an admin 'ask' rule that matches the command;
        #   - a policy the connection admin LOCKED on 'ask' (agents and users
        #     may tighten it, and neither Auto nor Allow all loosens it);
        #   - an unconfirmed repeat (above).
        shell_mandatory = remote_shell and effective == TOOL_POLICY_ASK and (
            self._shell_strict(connection) or self._shell_admin_ask(connection, data))
        locked_ask = (not remote_shell and locked and effective == TOOL_POLICY_ASK
                      and resolution.admin_policy == TOOL_POLICY_ASK)
        mandatory = pm.BY_UNCONFIRMED if unconfirmed else pm.BY_POLICY if shell_mandatory \
            else pm.BY_LOCKED if locked_ask else None
        judged = effective == "auto" or mode == pm.MODE_AUTO
        if judged and not mandatory:
            yield ToolProgressEvent(type="tool.progress", payload={
                "stage": "auto_policy_review", "tool_name": data.tool_name,
            })
        # This call's own notes for its audit entry: never a slot on the
        # runtime context, which every tool call of the run shares.
        audit_notes: dict = {}
        action, decided_by, mode_reason = await self._permission_mode_action(
            db, connection, tool_record, data, runtime_ctx, report,
            mode=mode, effective=effective, resolution=resolution, remote_shell=remote_shell,
            shell_mandatory=shell_mandatory, watched=watched, grants=grants, settings=pm_settings, user=user,
            audit_notes=audit_notes, mandatory=mandatory,
        )
        asked_because = audit_notes.get("asked_because")
        review = audit_notes.get("review")  # ReviewOutcome when a judge ran
        review_audit = review.audit() if review is not None else {}
        if action in ("allow", "refuse"):
            approved = action == "allow"
            await log_tool_audit(
                runtime_ctx, action="tool.auto_policy_decision", resource_type="report",
                resource_id=str(report.id) if report else None,
                details={**audit_base, **review_audit, "approved": approved, "reason": mode_reason,
                         "decided_by": decided_by,
                         "verdict": pm.VERDICT_ALLOW if approved else pm.VERDICT_REFUSE,
                         **({"asked_because": asked_because} if asked_because else {})},
            )
            yield ToolProgressEvent(type="tool.progress", payload={
                "stage": "auto_policy_decided", "approved": approved,
                "reason": mode_reason, "decided_by": decided_by, "timing": False,
            })
            verdict_payload = {
                "approved": approved, "reason": mode_reason or "", "decided_by": decided_by,
                "permission_mode": mode, "policy": effective,
                **({"judge_model": review.model} if review is not None and review.model else {}),
            }
            runtime_ctx["_mcp_policy_verdict"] = verdict_payload
            if approved:
                if remote_shell:
                    runtime_ctx["_remote_shell_authorized"] = True
                return
            by_judge = decided_by in (pm.BY_DECISION_MODEL, pm.BY_SMALL_MODEL)
            yield self._policy_end_event(
                data.tool_name,
                (f"Automatic policy review declined this call: {mode_reason or 'not approved'}." if by_judge
                 else f"Tool '{data.tool_name}' was not run: {mode_reason or 'refused by the permission mode'}."),
                blocked_by="unattended" if decided_by == pm.BY_UNATTENDED else "auto",
                guidance="You may ask the user to run it manually or continue without it.",
                extra_output={
                    "policy_reason": mode_reason,
                    "policy_verdict": verdict_payload,
                    "failure_kind": "policy_denied",
                },
            )
            return

        if action == "prompt":
            if not watched:
                await log_tool_audit(
                    runtime_ctx,
                    action="tool.access_blocked_by_policy",
                    resource_type="report",
                    resource_id=str(report.id) if report else None,
                    details={
                        **audit_base, **review_audit,
                        "reason": "non_interactive_run", "decided_by": pm.BY_UNATTENDED,
                        "verdict": pm.VERDICT_REFUSE,
                        **({"asked_because": asked_because or decided_by}
                           if (asked_because or decided_by) != pm.BY_UNATTENDED else {}),
                    },
                )
                yield self._policy_end_event(
                    data.tool_name,
                    f"Tool '{data.tool_name}' requires user approval, which is not "
                    "available in this context (scheduled/background run).",
                    blocked_by="ask",
                    guidance=("An earlier identical call may already have been carried out. Do not call it again; "
                              "report that its outcome is unconfirmed." if mandatory == pm.BY_UNCONFIRMED
                              else "Continue without it."),
                    extra_output={"failure_kind": "approval_unavailable"},
                )
                return

            from app.ai.tools.confirmation import (
                register_confirmation,
                discard_confirmation,
            )
            from app.services.tool_confirmation_service import ToolConfirmationService

            from app.data_sources.clients.remote_server_client import action_digest
            approval_snapshot = None
            confirmation_arguments = dict(data.arguments or {})
            # Card-only context, kept out of the arguments so the card shows
            # every argument the tool receives: the agent the call goes
            # through, and for built-in actions a one-line preview and the
            # effect group ("External, visible to others").
            confirmation_display: Dict[str, Any] = {}
            if via_agent:
                confirmation_display["via_agent"] = via_agent
            if getattr(tool_record, "effect", None):
                # Lets the card withhold choices the effect forbids
                # ("Always allow" on a destructive tool).
                confirmation_display["effect"] = tool_record.effect
            if getattr(tool_record, "policy_locked", False):
                # A locked policy cannot be loosened by a preference, so the
                # card does not offer "Always allow".
                confirmation_display["locked"] = True
            # The lasting choices this card may offer, from the same rules
            # every settings page uses (policy_options): "Always allow" only
            # where 'allow' is a policy this user may pick for this tool.
            from app.services.tool_policy_service import policy_options
            confirmation_display["allowed_policies"] = policy_options(
                tool_record, connection,
                min_strictness=resolution.admin_policy if locked else None,
            )
            # Why a person is asked when a rule or a judge could have decided.
            if mandatory == pm.BY_UNCONFIRMED:
                confirmation_display["unconfirmed_repeat"] = True
            if review is not None:
                confirmation_display["review"] = {
                    "verdict": review.verdict, "reason": review.reason or "",
                    "decided_by": review.decided_by,
                    **({"limited_by_effect": review.limited_by_effect} if review.limited_by_effect else {}),
                }
            from app.data_sources.clients.connector_actions import NATIVE_ACTION_TYPES, actions_for_type
            if connection.type in NATIVE_ACTION_TYPES:
                action = next((a for a in actions_for_type(connection.type) if a.name == data.tool_name), None)
                if action is not None:
                    try:
                        confirmation_display["preview"] = action.preview(dict(data.arguments or {}))
                    except Exception:
                        pass
                    confirmation_display["effect"] = action.effect
            if connection.type == "remote_ssh":
                from app.services.connection_service import ConnectionService
                remote_credentials = await ConnectionService().resolve_credentials(db, connection, user)
                approval_snapshot = action_digest({"arguments": data.arguments, "config": connection.config, "credentials": remote_credentials})
                remote_config = json.loads(connection.config) if isinstance(connection.config, str) else connection.config
                confirmation_arguments["_execution_target"] = {
                    "server": remote_config.get("host"), "port": remote_config.get("port", 22),
                    "username": remote_credentials.get("username"),
                    "mandatory_approval": data.tool_name == "execute_shell" and remote_config.get("shell_policy") == "strict",
                    "shell_permissions": data.tool_name == "execute_shell",
                    "shell": "powershell" if remote_config.get("operating_system") == "windows" else remote_config.get("linux_shell", "bash"),
                    "session_permissions": bool(report),
                    "timeout_seconds": remote_config.get("timeout_seconds", 30),
                }
            confirmation_id = str(uuid4())
            head = runtime_ctx.get("head_completion")
            system = runtime_ctx.get("system_completion")
            # In-process future: a same-worker click wakes the run immediately.
            # It is only a fast path — the DB row below is the source of truth,
            # because the approval POST is load-balanced across uvicorn workers
            # and usually lands on a worker that has no such future.
            future = register_confirmation(confirmation_id, meta={
                "kind": "mcp_tool_policy",
                "user_id": str(user.id) if user else None,
                "connection_tool_id": str(tool_record.id),
                "completion_ids": [
                    str(c.id) for c in (head, system) if c is not None
                ],
                "tool_name": data.tool_name,
            })
            confirmations = ToolConfirmationService()
            await confirmations.create(
                db,
                confirmation_id=confirmation_id,
                organization_id=getattr(runtime_ctx.get("organization"), "id", None),
                report_id=str(report.id) if report else None,
                system_completion_id=str(system.id) if system is not None else None,
                head_completion_id=str(head.id) if head is not None else None,
                tool_execution_id=runtime_ctx.get("tool_call_id"),
                user_id=str(user.id) if user else None,
                connection_id=str(connection.id),
                connection_tool_id=str(tool_record.id),
                tool_name=data.tool_name,
                arguments=confirmation_arguments,
                display=confirmation_display,
                timeout_seconds=self._ASK_TIMEOUT_S,
            )
            # Release the session's transaction before blocking on the user —
            # the approval endpoint needs the DB writer (to persist a
            # remembered preference), and on SQLite an open transaction here
            # would deadlock it into a 500. Mirrors _release_db_between_steps.
            await self._release_db(db)
            response: Dict[str, Any] | None = None
            confirmation_event = {
                "kind": "mcp_tool_policy",
                "confirmation_id": confirmation_id,
                "tool_name": data.tool_name,
                "connection_id": str(connection.id),
                "connection_name": connection.name,
                "connection_tool_id": str(tool_record.id),
                "arguments": confirmation_arguments,
                "display": confirmation_display,
                "timeout_seconds": self._ASK_TIMEOUT_S,
            }
            try:
                yield ToolConfirmationEvent(type="tool.confirmation", payload=confirmation_event)
                sigkill = runtime_ctx.get("sigkill_event")
                waited = 0.0
                while waited < self._ASK_TIMEOUT_S:
                    if sigkill is not None and sigkill.is_set():
                        break
                    try:
                        response = await asyncio.wait_for(
                            asyncio.shield(future), timeout=self._ASK_POLL_S
                        )
                        break
                    except asyncio.TimeoutError:
                        # The click may have been answered on another worker —
                        # its decision is only visible in the DB.
                        response = await confirmations.poll_decision(confirmation_id)
                        if response is not None:
                            break
                        waited += self._ASK_POLL_S
                        # Keepalive so the ToolRunner idle watchdog doesn't kill
                        # the run while we wait for the user (timing=False keeps
                        # it out of the stage timings). Emitted on the original
                        # cadence, not on every (shorter) poll.
                        if waited % self._ASK_KEEPALIVE_S < self._ASK_POLL_S:
                            # Carries the card too: the tool.confirmation event is
                            # sent once, and a client that missed it (reconnect,
                            # reload, event routed to another block) otherwise
                            # showed "waiting for your approval" with no buttons.
                            yield ToolProgressEvent(type="tool.progress", payload={
                                "stage": "awaiting_approval", "timing": False,
                                "remaining_seconds": max(0, int(self._ASK_TIMEOUT_S - waited)),
                                "confirmation": confirmation_event,
                            })
            finally:
                discard_confirmation(confirmation_id)
                if response is None:
                    # One last read: a click that landed inside the final poll
                    # window is already recorded, and honoring it beats telling
                    # the user their approval timed out.
                    response = await confirmations.poll_decision(confirmation_id)
                if response is None:
                    # Nothing decided (timeout or sigkill): stop advertising the
                    # row as answerable so a late click gets a clear 'expired'.
                    await confirmations.expire(db, confirmation_id)

            # Stop wins even if an approval landed in the final poll window.
            sigkill = runtime_ctx.get("sigkill_event")
            cancelled = bool(sigkill is not None and sigkill.is_set())
            approved = bool(response and response.get("approved")) and not cancelled
            if approved and approval_snapshot is not None:
                await db.refresh(connection)
                await db.refresh(tool_record)
                remote_credentials = await ConnectionService().resolve_credentials(db, connection, user)
                current = action_digest({"arguments": data.arguments, "config": connection.config, "credentials": remote_credentials})
                latest_policy = await policy_svc.resolve_for_run(db, tool=tool_record, data_source_ids=ds_ids, user=user)
                from app.services.remote_server_access import remote_run_access
                still_authorized = await remote_run_access(db, connection, user, ds_ids)
                latest_effective = latest_policy.effective
                if remote_shell:
                    latest_effective = await effective_shell_policy(db, connection, tool_record, latest_policy, user, data.arguments, getattr(report, "id", None) if ToolPolicyService.report_grants_apply(runtime_ctx) else None)
                if current != approval_snapshot or not latest_policy.is_enabled or latest_effective == TOOL_POLICY_DENY or not still_authorized:
                    approved = False
            # Who decided. The DB-poll path only carries the resolver's id, but
            # may_respond restricts responding to the run's own user, so their
            # name is the correct display fallback whenever a decision exists.
            resolved_by_name = None
            if response is not None:
                resolved_by_name = response.get("resolved_by_name") or (
                    getattr(user, "name", None) if user else None
                )
            # Persist the user's decision on the tool output so the planner's
            # conversation digest (and the rehydrated UI) can see what the
            # user chose, not just that the call failed.
            runtime_ctx["_mcp_policy_approval"] = {
                "approved": approved,
                "remember": bool(response and response.get("remember")),
                "scope": (response or {}).get("scope") or "once",
                "timed_out": response is None and not cancelled,
                "cancelled": cancelled,
                "resolved_by_name": resolved_by_name,
            }
            await log_tool_audit(
                runtime_ctx,
                action="tool.approval_decision",
                resource_type="report",
                resource_id=str(report.id) if report else None,
                details={
                    **audit_base,
                    "approved": approved,
                    "remembered": bool(response and response.get("remember")),
                    "scope": (response or {}).get("scope") or "once",
                    "timed_out": response is None and not cancelled,
                    "cancelled": cancelled,
                    # A timeout or a stop is not a person's decision.
                    "decided_by": pm.BY_USER if response is not None and not cancelled else "timeout" if not cancelled else "cancelled",
                    "asked_because": decided_by,
                    "verdict": pm.VERDICT_ALLOW if approved else pm.VERDICT_REFUSE,
                    # The judge that escalated to the user, when one did.
                    **({"review": {**review_audit, "reason": review.reason or ""}} if review is not None else {}),
                },
            )
            if approved and mandatory == pm.BY_UNCONFIRMED:
                # A person chose to send it again: the earlier attempt no
                # longer blocks this call (the call itself re-registers).
                self._settle_unconfirmed(runtime_ctx, connection, data, report)
            if not approved:
                outcome = "cancelled" if cancelled else "approval_expired" if response is None else "denied"
                message = {
                    "cancelled": "Cancelled before execution.",
                    "approval_expired": "Approval expired before execution.",
                    "denied": "Execution was denied.",
                }[outcome]
                remembered = bool(response and response.get("remember"))
                if remembered:
                    guidance = "The user saved 'always deny' for this tool — do not retry it."
                elif (response or {}).get("scope") == "report":
                    guidance = "The user denied this tool for this report — do not retry it here."
                else:
                    # Deny once / timeout is scoped to this turn: a later
                    # explicit user request should retry (and re-prompt).
                    guidance = (
                        "Do not retry the same call in this turn; continue the "
                        "task without it or adjust your approach. If the user "
                        "explicitly asks for it again later, call it — they "
                        "will be prompted to approve."
                    )
                yield self._policy_end_event(
                    data.tool_name,
                    message,
                    blocked_by="ask",
                    guidance="The user stopped the run. Do not execute this call." if cancelled else guidance,
                    extra_output={"approval": runtime_ctx.get("_mcp_policy_approval"), "outcome": outcome,
                                  "execution_state": "not_started"},
                )
                return
            yield ToolProgressEvent(type="tool.progress", payload={
                "stage": "approval_granted", "timing": False,
            })
            return

    # ── permission mode helpers ──────────────────────────────────────────

    @staticmethod
    async def _current_report_mode(db, report):
        """The report's mode as stored now. The report object in the run's
        context was loaded when the run started (expire_on_commit=False), so a
        switch to Ask from the banner mid-run would otherwise be missed."""
        if report is None:
            return None
        try:
            from sqlalchemy import select
            from app.models.report import Report
            # A savepoint, so a failed read leaves the session usable for the
            # reads after it (the agent caps).
            async with db.begin_nested():
                return (await db.execute(
                    select(Report.permission_mode).where(Report.id == str(report.id))
                )).scalar_one_or_none()
        except Exception as e:
            logger.warning(f"execute_mcp: reading the report's permission mode failed: {e!r}")
            return "ask"  # fail closed: the org default could be wider than the report's choice

    @staticmethod
    async def _current_permission_settings(db, runtime_ctx):
        """The org's permission-mode settings as stored now. The run's
        organization settings were loaded when it started
        (expire_on_commit=False), so Allow all turned off mid-run would
        otherwise still apply. If the read fails, Allow all counts as off."""
        import dataclasses
        from app.services import tool_permission_mode as pm
        loaded = runtime_ctx.get("settings")
        org_id = getattr(runtime_ctx.get("organization"), "id", None) or getattr(loaded, "organization_id", None)
        try:
            if org_id is None:
                raise LookupError("no organization in the run context")
            from sqlalchemy import select
            from app.models.organization_settings import OrganizationSettings
            async with db.begin_nested():
                config = (await db.execute(
                    select(OrganizationSettings.config).where(OrganizationSettings.organization_id == str(org_id))
                )).scalar_one_or_none()
        except Exception as e:
            logger.warning(f"execute_mcp: reading the org's permission mode failed, Allow all counts as off: {e!r}")
            return dataclasses.replace(pm.permission_settings(loaded), allow_all_enabled=False)
        return pm.permission_settings(OrganizationSettings(config=config or {}))

    @staticmethod
    def _shell_strict(connection) -> bool:
        """The server's shell policy demands a person approve every command;
        no mode, rule or unattended setting may relax it."""
        from app.services.remote_shell_policy import config_dict
        return config_dict(connection.config).get("shell_policy") == "strict"

    @staticmethod
    def _shell_admin_ask(connection, data) -> bool:
        """An admin 'ask' shell rule matches this command (shell policy
        'policy' or unset). "Some ask rule matches" is stricter than
        resolve_shell_policy's last match on purpose: it only matters when the
        resolved policy is already 'ask', and then it fails closed."""
        from app.services.remote_shell_policy import config_dict, rule_matches
        cfg = config_dict(connection.config)
        if cfg.get("shell_policy", "policy") != "policy":
            return False
        args = data.arguments or {}
        command, cwd = args.get("command", ""), args.get("working_directory")
        return any(r.get("action") == "ask" and rule_matches(r, command, cwd) for r in cfg.get("shell_rules") or [])

    @staticmethod
    async def _agent_mode_caps(db, ds_ids) -> list:
        """Each run agent's cap on the permission mode (strictest applies).
        Read in a savepoint; if the read fails, the cap is Ask (fail closed)."""
        if not ds_ids:
            return []
        from sqlalchemy import select
        from app.models.data_source import DataSource
        try:
            async with db.begin_nested():
                rows = (await db.execute(
                    select(DataSource.max_permission_mode).where(DataSource.id.in_([str(i) for i in ds_ids]))
                )).all()
        except Exception as e:
            logger.warning(f"execute_mcp: reading the agents' permission-mode caps failed, capping at Ask: {e!r}")
            return ["ask"]
        return [r[0] for r in rows if r[0]]

    @staticmethod
    def _clearly_read_only(connection, tool_record, data, resolution, remote_shell: bool) -> bool:
        """Auto mode's fixed allow rule. Never applies where an admin chose
        'ask' on purpose (a tool set to ask, a strict shell, a matching 'ask'
        shell rule): there the judge still decides."""
        from app.services.tool_policy_service import TOOL_POLICY_ASK
        from app.services import tool_permission_mode as pm
        args = data.arguments or {}
        # Remote shell's catalog row always starts on 'ask'; the admin's intent
        # there is the shell policy and its rules, checked below.
        if not remote_shell and resolution.admin_policy == TOOL_POLICY_ASK:
            return False
        if remote_shell:
            from app.services.remote_shell_policy import config_dict
            cfg = config_dict(connection.config)
            if cfg.get("shell_policy") == "strict":
                return False
            if ExecuteMCPTool._shell_admin_ask(connection, data):
                return False
            return pm.is_read_only_shell_command(args.get("command", ""), windows=cfg.get("operating_system") == "windows")
        from app.data_sources.clients.mcp_client import is_read_only_tool
        return is_read_only_tool(getattr(tool_record, "metadata_json", None))

    async def _review_call(self, db, connection, tool_record, data, runtime_ctx, report, settings):
        """The one judge for an 'auto' decision, whether 'auto' is the tool's
        own policy or the report's mode → ReviewOutcome (allow / ask / refuse,
        who decided, the model and the fallback trail). See
        app/services/tool_call_review.py for the resolution order."""
        from app.services import tool_call_review as review

        ctx = await review.context_from_run(db, connection, tool_record, data, runtime_ctx, report)
        # Built once per call: the small-model judge reads the same view.
        runtime_ctx["_judge_review_state"] = review.render_review_state(ctx)

        async def _small(_ctx):
            return await self._auto_judge(db, connection, tool_record, data, runtime_ctx, report)

        async def _release():
            await self._release_db(db)

        return await review.review_tool_call(
            db,
            organization=runtime_ctx.get("organization"),
            org_settings=runtime_ctx.get("settings"),
            user=runtime_ctx.get("user") or runtime_ctx.get("current_user"),
            settings=settings, ctx=ctx, small_judge=_small, release_db=_release,
        )

    async def _mode_judge(self, db, connection, tool_record, data, runtime_ctx, report, settings):
        """→ (allow | ask | refuse, decided_by, reason, raw). Kept for callers
        that want the plain tuple; ``_review_call`` returns the full outcome."""
        outcome = await self._review_call(db, connection, tool_record, data, runtime_ctx, report, settings)
        return outcome.verdict, outcome.decided_by, outcome.reason, outcome.raw

    @staticmethod
    def _judge_state(connection, tool_record, data, runtime_ctx, report) -> str:
        """The judge's view of a call, from what is in memory (no DB read)."""
        from app.services import tool_call_review as review
        prompt = getattr(runtime_ctx.get("head_completion"), "prompt", None)
        content = prompt.get("content") if isinstance(prompt, dict) else None
        return review.render_review_state(review.ReviewContext(
            tool_name=data.tool_name, arguments=dict(data.arguments or {}),
            tool_description=getattr(tool_record, "description", None),
            connection_name=getattr(connection, "name", None),
            effect=getattr(tool_record, "effect", None),
            report_title=getattr(report, "title", None),
            user_messages=[str(content)] if content else [],
            prior_calls=review.prior_calls_from_observations(runtime_ctx.get("observation_context")),
        ))

    async def _permission_mode_action(
        self, db, connection, tool_record, data, runtime_ctx, report, *,
        mode, effective, resolution, remote_shell, shell_mandatory, watched, grants, settings, user,
        audit_notes: dict, mandatory=None,
    ):
        """What to do with a call whose per-tool setting is 'ask' or 'auto'.

        Returns (action, decided_by, reason) with action one of ``allow``,
        ``refuse`` or ``prompt`` (ask the user; for an unwatched run the
        caller turns it into the refusal for runs nobody can answer).
        ``grants``: the report's "for this report" answers apply (a watched
        run, or a hidden sub-agent turn of one).
        ``mandatory``: why a person must decide whatever the mode says (a
        strict shell or admin 'ask' rule, a locked 'ask', an unconfirmed
        repeat), else None.
        ``audit_notes``: this call's own dict; ``asked_because`` is set in it
        when the audit entry should say why a judge decided, and ``review``
        holds the judge's outcome when one ran.
        Callers have already applied the disabled check, the blocklist and
        every 'deny', so nothing here can loosen those.

        One judge decides every 'auto', whether it is the tool's policy or the
        report's mode: fixed rule first (clearly read-only → run), then
        ``_review_call`` with three outcomes (run / ask the user / refuse).
        """
        from app.services import tool_permission_mode as pm
        from app.services.tool_policy_service import TOOL_POLICY_AUTO, is_policy_locked

        nobody = "it needs a person's approval and nobody is watching this run"
        if shell_mandatory and mandatory is None:
            mandatory = pm.BY_POLICY
        if mandatory:
            # Mandatory approval: no mode, read-only rule, remembered answer or
            # unattended setting applies.
            # Unwatched, "prompt" reaches the refusal below the mode layer.
            return "prompt", (mandatory if watched else pm.BY_UNATTENDED), ("" if watched else nobody)

        if grants and not remote_shell and report is not None and user is not None:
            from app.services.tool_confirmation_service import ToolConfirmationService
            remembered = await ToolConfirmationService().report_decision(
                db, report_id=str(report.id), user_id=str(user.id),
                connection_tool_id=str(tool_record.id),
            )
            if remembered is not None:
                return (
                    ("allow", pm.BY_REMEMBERED_REPORT, "the user allowed this tool for this report")
                    if remembered else
                    ("refuse", pm.BY_REMEMBERED_REPORT, "the user denied this tool for this report")
                )

        # A policy the connection admin locked on 'auto' is reviewed in every
        # mode: Allow all does not skip the judge the admin required.
        locked_auto = (not remote_shell and is_policy_locked(tool_record)
                       and resolution.admin_policy == TOOL_POLICY_AUTO and effective == TOOL_POLICY_AUTO)
        if mode == pm.MODE_ALLOW_ALL and not locked_auto:
            return "allow", pm.BY_ALLOW_ALL, "Allow all mode"

        outcome = None
        if mode == pm.MODE_AUTO or effective == TOOL_POLICY_AUTO:
            if self._clearly_read_only(connection, tool_record, data, resolution, remote_shell):
                return "allow", pm.BY_READ_ONLY, "read-only call"
            outcome = await self._review_call(db, connection, tool_record, data, runtime_ctx, report, settings)
            audit_notes["review"] = outcome
            action = {pm.VERDICT_ALLOW: "allow", pm.VERDICT_REFUSE: "refuse"}.get(outcome.verdict, "prompt")
            by, reason = outcome.decided_by, outcome.reason
        else:
            action, by, reason = "prompt", pm.BY_POLICY, ""

        if action == "prompt" and not watched:
            # 'allow' covers runs no person started. A Slack or artifact-chat
            # user can't answer the card either, but a person is there, so
            # their prompts are refused rather than run.
            from app.services.tool_policy_service import ToolPolicyService
            # What a judge escalated because of the action's effect (a
            # destructive call it may not approve) never runs unattended.
            effect_limited = outcome is not None and bool(outcome.limited_by_effect)
            if outcome is not None:
                audit_notes["asked_because"] = by
            if (settings.unattended == pm.UNATTENDED_ALLOW and ToolPolicyService.is_machine_run(runtime_ctx)
                    and not effect_limited):
                return "allow", pm.BY_UNATTENDED, "allowed by the organization's setting for unattended runs"
            if (settings.unattended == pm.UNATTENDED_SETTINGS and effective == TOOL_POLICY_AUTO
                    and not effect_limited):
                small_verdict = outcome.raw if outcome is not None else None
                if by == pm.BY_SMALL_MODEL and small_verdict is not None:
                    # "Use the tool's own setting": an unsure small-model
                    # judge is not asked twice; its plain yes / no decides,
                    # unless it said "ask" itself (then nobody can answer).
                    audit_notes["asked_because"] = pm.BY_UNATTENDED
                    approved = bool(small_verdict.approve) and getattr(small_verdict, "decision", None) != "ask"
                    return ("allow" if approved else "refuse"), pm.BY_SMALL_MODEL, small_verdict.reason or ""
                return "refuse", pm.BY_UNATTENDED, reason or nobody
            if settings.unattended == pm.UNATTENDED_REFUSE:
                # The default: today's refusal path (tool.access_blocked_by_policy,
                # blocked_by 'ask'), unchanged for orgs that never set a mode.
                return "prompt", pm.BY_UNATTENDED, nobody
            return "refuse", pm.BY_UNATTENDED, nobody
        return action, by, reason

    # ── unconfirmed deliveries (never re-send automatically) ─────────────

    @staticmethod
    def _delivery_key(runtime_ctx, connection, data, report) -> str:
        from app.services import unconfirmed_writes
        scope = getattr(report, "id", None) or runtime_ctx.get("agent_execution_id")
        return unconfirmed_writes.call_key(
            getattr(runtime_ctx.get("organization"), "id", None), scope,
            connection.id, data.tool_name, data.arguments,
        )

    @staticmethod
    def _is_write(tool_record, connection=None, tool_name: Optional[str] = None) -> bool:
        """A call known to change something, so it is sent at most once: a
        declared non-read effect (a built-in action, an MCP tool's hints) or a
        remote shell command. A tool whose effect is undeclared keeps the
        ordinary failure handling: most are reads, and treating every one of
        their timeouts as "may have happened" would be wrong far more often
        than right."""
        from app.data_sources.clients.connector_actions import EFFECT_READ, effect_from_hints
        effect = getattr(tool_record, "effect", None) or effect_from_hints(getattr(tool_record, "metadata_json", None))
        if effect:
            return effect != EFFECT_READ
        return (getattr(connection, "type", None) == "remote_ssh"
                and (tool_name or getattr(tool_record, "name", None)) == "execute_shell")

    def _unconfirmed_delivery(self, runtime_ctx, connection, tool_record, data, report):
        if not self._is_write(tool_record, connection, data.tool_name):
            return None
        from app.services import unconfirmed_writes
        return unconfirmed_writes.pending(self._delivery_key(runtime_ctx, connection, data, report))

    def _settle_unconfirmed(self, runtime_ctx, connection, data, report) -> None:
        from app.services import unconfirmed_writes
        unconfirmed_writes.settle(self._delivery_key(runtime_ctx, connection, data, report))

    _NO_JUDGE_REASON = "no LLM model available for automatic policy review"  # == tool_call_review.NO_JUDGE_REASON

    _ASK_TIMEOUT_S: float = 240.0
    _ASK_KEEPALIVE_S: float = 15.0
    # How often the waiting run re-reads the confirmation row. Sets the worst-case
    # lag between the user's click and the run resuming when the approval POST is
    # handled by another worker (the same-worker future resolves instantly).
    _ASK_POLL_S: float = 3.0

    @staticmethod
    async def _release_db(db) -> None:
        """Commit the shared agent session so its connection (and SQLite's
        writer lock) is released while this tool blocks on a long await.
        expire_on_commit=False keeps loaded ORM objects usable afterwards."""
        try:
            await db.commit()
        except Exception as e:
            logger.warning(f"execute_mcp: releasing db before policy wait failed: {e!r}")

    async def _auto_judge(self, db, connection, tool_record, data, runtime_ctx, report):
        """The small default model's verdict on a call (the last judge in the
        resolution order; see ``_review_call``)."""
        from app.ai.classifiers.tool_call_judge import ToolCallJudge, ToolCallVerdict

        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user") or runtime_ctx.get("current_user")
        try:
            from app.services.llm_service import LLMService

            small_model = await LLMService().get_default_model(
                db, organization, user, is_small=True
            )
        except Exception as e:
            logger.error(f"execute_mcp: failed to resolve small model for auto policy: {e}")
            small_model = None
        if small_model is None:
            return ToolCallVerdict(
                approve=False, confidence=0.0,
                reason=self._NO_JUDGE_REASON,
            )

        task_context = None
        try:
            head = runtime_ctx.get("head_completion")
            prompt = getattr(head, "prompt", None)
            content = prompt.get("content") if isinstance(prompt, dict) else None
            title = getattr(report, "title", None)
            parts = [p for p in (title, content) if p]
            task_context = "\n".join(str(p) for p in parts) or None
        except Exception:
            pass

        from app.dependencies import async_session_maker
        from app.services import tool_call_review as review

        try:
            review_state = runtime_ctx.pop("_judge_review_state", None) or review.render_review_state(
                await review.context_from_run(db, connection, tool_record, data, runtime_ctx, report))
            # The reads above opened a transaction; don't hold it through the call.
            await self._release_db(db)
        except Exception as e:
            logger.warning(f"execute_mcp: building the judge's context failed, using the task only: {e!r}")
            review_state = None
        # Usage is recorded (llm_usage_records, scope tool_call_judge), so it
        # is visible which model judged.
        judge = ToolCallJudge(small_model, usage_session_maker=async_session_maker)
        verdict = await judge.judge(
            tool_name=data.tool_name,
            tool_description=tool_record.description,
            connection_name=connection.name,
            arguments=data.arguments or {},
            task_context=task_context,
            review_state=review_state,
        )
        try:
            verdict.model_id = getattr(small_model, "model_id", None)
        except Exception:
            pass
        return verdict

    @staticmethod
    def _policy_end_event(tool_name: str, message: str, *, blocked_by: str,
                          extra_output: Dict[str, Any] | None = None,
                          guidance: str = "") -> ToolEndEvent:
        output = {
            "success": False,
            "error_message": message,
            "blocked_by_policy": blocked_by,
        }
        if extra_output:
            output.update(extra_output)
        return ToolEndEvent(
            type="tool.end",
            payload={
                "output": output,
                "observation": {
                    "summary": " ".join(filter(None, [message, guidance])),
                    "success": False,
                    "blocked_by_policy": blocked_by,
                    **({"failure_kind": output["failure_kind"]} if output.get("failure_kind") else {}),
                },
            },
        )

    @staticmethod
    def _failure_payload(tool_name: str, error: str, input_schema: Any, *,
                         outcome: str = "failed", extra_output: Dict[str, Any] | None = None,
                         failure_kind: Optional[str] = None) -> Dict[str, Any]:
        """Build a tool.end payload for a failed MCP call that includes the
        tool's declared input schema.

        The schema is carried as a structured field on both the output and the
        observation (so it survives planner past-observation compaction) and is
        summarized in prose so the agent sees, in one round-trip, exactly which
        arguments the tool accepts instead of re-guessing.
        """
        err = error or "Unknown error"
        summary = f"Tool '{tool_name}' failed: {err}"
        if outcome == "delivery_unknown":
            # The request left and no answer came back. No schema and no
            # "retry" here: the one wrong move is sending it again.
            return {
                "output": {**(extra_output or {}), "success": False, "error_message": err,
                           "outcome": outcome, "execution_state": "unknown",
                           "failure_kind": "delivery_unknown"},
                "observation": {
                    "summary": (
                        f"Tool '{tool_name}' got no answer from the provider: {err} "
                        "The request MAY ALREADY HAVE BEEN CARRIED OUT (the message sent, the item changed). "
                        "Do NOT call it again: a second call can do it twice. Tell the user the outcome is "
                        "unconfirmed and how to check it; if they ask for it again, they will be asked to confirm."
                    ),
                    "success": False, "outcome": outcome, "failure_kind": "delivery_unknown",
                },
            }
        if failure_kind:
            # A capability failure (a missing permission, a sign-in, an
            # unreachable connection): retrying with other arguments cannot
            # fix it, so say what would, and leave the schema out.
            from app.errors.capability import guidance_for
            return {
                "output": {**(extra_output or {}), "success": False, "error_message": err,
                           "outcome": outcome, "failure_kind": failure_kind},
                "observation": {"summary": f"{summary} {guidance_for(failure_kind)}".strip(),
                                "success": False, "outcome": outcome, "failure_kind": failure_kind},
            }
        if outcome == "execution_timed_out":
            return {
                "output": {**(extra_output or {}), "success": False, "error_message": err,
                           "outcome": outcome, "execution_state": "unknown"},
                "observation": {"summary": summary + " Check remote state before retrying; do not assume the process stopped.",
                                "success": False, "outcome": outcome},
            }
        from app.services.mcp_cooldown import retry_after
        delay = retry_after(err)
        if delay is not None:
            return {
                "output": {**(extra_output or {}), "success": False, "error_message": err, "outcome": outcome, "retry_after_seconds": delay},
                "observation": {"success": False, "retry_after_seconds": delay,
                    "summary": summary + f". Wait at least {delay} seconds before retrying this connection. Use wait; do not fan out retries or change valid arguments to solve a rate limit."},
            }
        resolved = input_schema
        if input_schema:
            # Render the FULL shape, not one flat level: nested objects, array
            # item shape and enums are exactly where the agent goes wrong, and a
            # flattened "columnValues:string" hint tells it nothing about what
            # belongs inside. $refs are inlined first, since a bare
            # {"$ref": "#/$defs/X"} is unreadable at the point of use.
            try:
                from app.ai.tools.mcp_schema import resolve_refs, render_schema_xml

                resolved = resolve_refs(input_schema)
                args_xml = render_schema_xml(resolved)
                if args_xml:
                    summary += (
                        f". The full argument schema for '{tool_name}' is:\n{args_xml}\n"
                        "Retry with arguments matching these names and types exactly."
                    )
            except Exception:
                resolved = input_schema
        return {
            "output": {**(extra_output or {}), "success": False, "error_message": err, "outcome": outcome, "input_schema": resolved},
            "observation": {"summary": summary, "success": False, "input_schema": resolved},
        }

    async def _materialize_to_text(
        self,
        text: str,
        tool_name: str,
        runtime_ctx: dict,
        extension: str = "txt",
        content_type: str = "text/plain",
    ):
        """Save a text result as a file.

        Text used to be the one branch that produced no artifact at all: the
        first 3000 characters became the preview and the rest was dropped on the
        floor. A long log, transcript or report is exactly the kind of result a
        follow-up tool needs in full, so it goes to disk like everything else.
        """
        safe_name = tool_name.replace("/", "_").replace(" ", "_")
        return await save_text_artifact(
            runtime_ctx, f"{safe_name}.{extension}", text, content_type=content_type,
        )

    async def _materialize_to_json(self, data: Any, tool_name: str, runtime_ctx: dict):
        """Save a JSON result as a file so write_csv / create_data can read it."""
        import json
        from uuid import uuid4
        from app.models.file import File

        db = runtime_ctx.get("db")
        report = runtime_ctx.get("report")
        organization = runtime_ctx.get("organization")
        # The agent loop puts the acting user under "user"; only some callers
        # set "current_user". Reading just the latter left user_id NULL, and
        # files.user_id is NOT NULL — so every materialization inside an agent
        # run died on the insert (CSV silently fell back to an inline preview,
        # JSON produced no file at all).
        user = runtime_ctx.get("user") or runtime_ctx.get("current_user")

        safe_name = tool_name.replace("/", "_").replace(" ", "_")
        unique_name = f"{uuid4()}_{safe_name}.json"
        path = _upload_path(unique_name)

        with open(path, "w") as f:
            json.dump(data, f, default=str)
        from app.services import storage
        await storage.apersist(path, "application/json")

        file = File(
            filename=f"{safe_name}.json",
            path=path,
            content_type="application/json",
            source_kind="artifact",
            user_id=str(user.id) if user else None,
            organization_id=str(organization.id) if organization else None,
        )

        # Same as the CSV path: without a preview the coder sees only a
        # filename and has to guess the file's shape (and its reader).
        try:
            from app.services.file_preview import generate_file_preview
            file.preview = generate_file_preview(file)
        except Exception:
            pass

        # Persist within a savepoint so a failure here rolls back cleanly
        # instead of poisoning the shared agent-execution transaction.
        async with db.begin_nested():
            db.add(file)
            # Flush first so file.id is populated before we link the association
            # (the id is assigned by a Python-side default at flush time).
            await db.flush()

            if report:
                from app.models.report_file_association import report_file_association
                from sqlalchemy import insert
                await db.execute(
                    insert(report_file_association).values(
                        report_id=str(report.id),
                        file_id=str(file.id),
                    )
                )

        _register_same_turn(file, runtime_ctx, report)
        return file

