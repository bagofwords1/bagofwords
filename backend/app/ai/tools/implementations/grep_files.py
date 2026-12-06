"""grep_files agent tool — line-level content grep over a file-based data source.

The line-level sibling of search_files: search_files answers "which FILES
match" (fuzzy, keyword-index-accelerated); grep_files answers "which LINES
match" (deterministic regex over raw bytes) and returns the hits plus sweep
accounting, so a large log corpus is reduced at the source instead of being
paged into context. Capability-gated to sources that can scan raw bytes
(network_dir, s3) — provider-indexed sources (SharePoint/Drive) never see it.
"""
from __future__ import annotations

import re
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEndEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.file_tools import GrepFilesInput, GrepFilesOutput
from app.data_sources.clients.base import Capability
from app.data_sources.clients._file_source_common import GlobScopeError
from app.data_sources.clients._grep_common import (
    SKIP_ACCESS_DENIED,
    compile_pattern,
    render_matches_details,
)

from ._file_tool_common import audit_file_access_denied, resolve_file_client

# Self-terminate the sweep with a clean cursor safely inside the tool's hard
# timeout (120s) — a partial result with a resume token beats a killed run.
_SWEEP_TIME_BUDGET_SECONDS = 90.0


async def _grep_session_files(data, runtime_ctx: Dict[str, Any]):
    """Sweep the conversation's files (uploads / attach_file results, project
    files, the run agents' library files) with the shared grep engine.
    Returns None when there are no files (caller surfaces a routing hint).
    The candidate list IS the allow-list: only files in this conversation's
    file space, org-checked, are ever read."""
    import asyncio as _asyncio
    import fnmatch

    from app.ai.context.agent_files import merge_files
    from app.data_sources.clients._document_text import (
        RENDERED_GREP_EXTS,
        _ext as _doc_ext,
        extract_document_text,
    )
    from app.data_sources.clients._grep_common import DEFAULT_MAX_BYTES_PER_FILE, run_grep_sweep

    report = runtime_ctx.get("report")
    organization = runtime_ctx.get("organization")
    if not report:
        return None
    # Same file space read_file resolves: report uploads, project files and
    # the run agents' library files.
    files = merge_files(
        merge_files(getattr(report, "files", None) or [], runtime_ctx.get("project_files")),
        runtime_ctx.get("agent_files"),
    )
    if not files:
        return None

    wanted_ids = {str(x) for x in (data.file_ids or [])}
    pat = (data.name_pattern or "").strip().lower()
    candidates = []
    by_id = {}
    for f in files:
        f_org = getattr(f, "organization_id", None)
        if organization is not None and f_org is not None and str(f_org) != str(organization.id):
            continue
        fid = str(getattr(f, "id", ""))
        name = getattr(f, "filename", "") or fid
        if wanted_ids and fid not in wanted_ids and name not in wanted_ids:
            continue
        if pat and not fnmatch.fnmatch(name.lower(), pat):
            continue
        by_id[fid] = f
        entry = {"id": fid, "path": name}
        try:
            import os as _os
            from app.services import storage
            await storage.aensure_local(f.path)
            # A rendered file is gated on its text, not its source bytes (a
            # QVF's size is mostly data the outline leaves out).
            if _doc_ext(name) not in RENDERED_GREP_EXTS:
                entry["size"] = _os.path.getsize(f.path)
        except Exception:
            pass
        candidates.append(entry)

    def _read(entry):
        f = by_id[entry["id"]]
        name = getattr(f, "filename", "") or f.path
        if _doc_ext(name) in RENDERED_GREP_EXTS:
            # Emails and BI app files (qvf/tds/twb…) grep as the text
            # read_file returns: their raw bytes are MIME / zlib / XML.
            text = extract_document_text(f.path, name, max_chars=DEFAULT_MAX_BYTES_PER_FILE)
            return text.encode("utf-8")
        with open(f.path, "rb") as fh:
            return fh.read()

    scope_key = "|".join([
        "session", str(getattr(report, "id", "")),
        str(data.name_pattern or ""), ",".join(sorted(wanted_ids)),
        data.pattern, str(bool(data.is_regex)), str(bool(data.ignore_case)),
    ])
    return await _asyncio.to_thread(
        run_grep_sweep,
        candidates=candidates,
        read_bytes=_read,
        pattern=data.pattern,
        is_regex=data.is_regex,
        ignore_case=data.ignore_case,
        before=data.before,
        after=data.after,
        max_matches=data.max_matches,
        max_matches_per_file=data.max_matches_per_file,
        max_files=data.max_files,
        max_bytes_per_file=data.max_bytes_per_file,
        scope_key=scope_key,
        cursor=data.cursor,
        time_budget_seconds=_SWEEP_TIME_BUDGET_SECONDS,
    )


class GrepFilesTool(Tool):
    # Capability the resolved connection must expose, and the name used in
    # error copy. Overridden by GrepNotesTool so the same sweep path backs a
    # notebook (GREP_NOTES) with note vocabulary.
    _required_capability = Capability.GREP_FILES
    _operation_name = "grep_files"
    _item_plural = "files"

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="grep_files",
            description=(
                "Extract matching LINES (with line numbers and context) from "
                "text files — the files in this conversation's <files> block "
                "(uploads and the agent's own library files, e.g. catalogues, "
                "glossaries, YAML/TSV references; leave connection_id empty) or "
                "files on a Files & Directories / S3 connection (pass its "
                "connection_id). Deterministic regex over raw file bytes, like "
                "grep -n. THE way to look things up in a large text file: grep "
                "it for the keywords you need (pass file_ids to target specific "
                "files) instead of paging through it with read_file. Scans "
                "many files per call with explicit budgets and a resumable "
                "cursor, and reports the total match count — use it to reduce "
                "logs/text at the source instead of reading whole files. Any "
                "file whose content is text is scanned (.log, .txt, .csv, "
                ".ndjson, extensionless); binaries are skipped and reported. "
                "For finding WHICH documents are relevant (fuzzy/ranked), use "
                "search_files; for transforms/aggregation on data, use "
                "inspect_data / create_data."
            ),
            category="research",
            input_schema=GrepFilesInput.model_json_schema(),
            output_schema=GrepFilesOutput.model_json_schema(),
            idempotent=True,
            timeout_seconds=120,
            tags=["files", "grep", "logs", "lines", "search", "network_dir", "s3"],
            requires_capability="grep_files",
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return GrepFilesInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return GrepFilesOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        data = GrepFilesInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={
            "title": f"Grepping {self._item_plural} for {data.pattern!r}",
            "connection_id": data.connection_id,
        })

        def _fail(msg: str) -> ToolEndEvent:
            return ToolEndEvent(type="tool.end", payload={
                "output": {"success": False, "connection_id": data.connection_id,
                           "pattern": data.pattern, "error": msg},
                "observation": {"summary": msg, "success": False},
            })

        # Validate the pattern up front — a bad regex is a correctable input
        # error, not a sweep failure.
        try:
            compile_pattern(data.pattern, is_regex=data.is_regex, ignore_case=data.ignore_case)
        except (re.error, ValueError) as e:
            yield _fail(f"Invalid pattern: {e}")
            return

        # No connection named → sweep the report's OWN file space (uploads /
        # attachments). Same engine, same accounting; the space is the
        # allow-list, binary sniffing handles images.
        if not (data.connection_id or "").strip():
            try:
                sweep = await _grep_session_files(data, runtime_ctx)
            except (re.error, ValueError) as e:
                yield _fail(str(e))
                return
            except Exception as e:
                yield _fail(f"{self._operation_name} failed: {e}")
                return
            if sweep is None:
                yield _fail(
                    "No files are attached to this conversation to grep. Pass a "
                    "connection_id to grep a file source instead."
                )
                return
        else:
            client, err = await resolve_file_client(
                runtime_ctx, data.connection_id, self._required_capability
            )
            if err:
                yield _fail(err)
                return
            try:
                sweep = await client.agrep_files(
                    data.pattern,
                    is_regex=data.is_regex,
                    ignore_case=data.ignore_case,
                    file_ids=data.file_ids,
                    folder_id=data.folder_id,
                    name_pattern=data.name_pattern,
                    recursive=data.recursive,
                    before=data.before,
                    after=data.after,
                    max_matches=data.max_matches,
                    max_matches_per_file=data.max_matches_per_file,
                    max_files=data.max_files,
                    max_bytes_per_file=data.max_bytes_per_file,
                    cursor=data.cursor,
                    time_budget_seconds=_SWEEP_TIME_BUDGET_SECONDS,
                )
            except GlobScopeError as e:
                await audit_file_access_denied(
                    runtime_ctx, data.connection_id, data.folder_id or "", str(e)
                )
                yield _fail(str(e))
                return
            except NotImplementedError:
                yield _fail("This connection does not support line-level grep.")
                return
            except (re.error, ValueError) as e:
                yield _fail(str(e))
                return
            except Exception as e:
                yield _fail(f"{self._operation_name} failed: {e}")
                return

        # Per-file scope denials inside the sweep (explicit off-glob file_ids)
        # are reported as skips — audit each so the trail matches read_file's.
        for s in sweep.get("skipped_files", []):
            if s.get("reason") == SKIP_ACCESS_DENIED:
                await audit_file_access_denied(
                    runtime_ctx, data.connection_id, s.get("file_id", ""),
                    "grep_files: file is outside this connection's allowed patterns",
                )

        output = {
            "success": True,
            "connection_id": data.connection_id,
            "pattern": data.pattern,
            "matches": sweep.get("matches", []),
            "total_matches": sweep.get("total_matches", 0),
            "files_scanned": sweep.get("files_scanned", 0),
            "files_with_matches": sweep.get("files_with_matches", 0),
            "files_skipped": sweep.get("skipped_files", []),
            "truncated": sweep.get("truncated", False),
            "stop_reason": sweep.get("stop_reason", "complete"),
            "next_cursor": sweep.get("next_cursor"),
            "bytes_read": sweep.get("bytes_read", 0),
            "verification_bytes": sweep.get("verification_bytes", 0),
            "coverage_complete": sweep.get("coverage_complete", not (sweep.get("skipped_files") or sweep.get("truncated") or sweep.get("next_cursor"))),
        }

        # Observation carries the accounting even when the lines don't fit —
        # "1,240 matches, showing 100" is the reduction guarantee.
        bits = [
            f"{output['total_matches']} match(es) in "
            f"{output['files_with_matches']}/{output['files_scanned']} file(s) "
            f"for {data.pattern!r}"
        ]
        if len(output["matches"]) < output["total_matches"]:
            bits.append(f"showing {len(output['matches'])}")
        if output["files_skipped"]:
            reasons = ", ".join(sorted({s["reason"] for s in output["files_skipped"]}))
            bits.append(f"{len(output['files_skipped'])} file(s) skipped ({reasons})")
        if not output["coverage_complete"]:
            bits.append("coverage incomplete")
        if output["stop_reason"] != "complete":
            action = "continue with cursor" if output["next_cursor"] else "narrow the scope or inspect skipped files"
            bits.append(f"stopped: {output['stop_reason']} — {action}")
        observation: Dict[str, Any] = {"summary": " — ".join(bits), "success": True}
        # The planner reads the observation, not the raw output — ship the
        # matched lines themselves (grep-style, capped) or the whole sweep is
        # just a count to the model.
        if output["matches"]:
            observation["details"] = render_matches_details(
                output["matches"],
                has_more_pages=bool(output["next_cursor"]),
            )
        yield ToolEndEvent(type="tool.end", payload={
            "output": output,
            "observation": observation,
        })
