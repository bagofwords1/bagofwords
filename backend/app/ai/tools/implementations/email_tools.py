"""Provider-neutral, mail-named agent tools for Gmail, Outlook and Exchange Server mailboxes.

Native mail clients expose ``list_files`` / ``read_file`` / ``search_files``
methods that return message-shaped results. Rather than expose the *file* tools
on a mailbox — which
made the planner reason about "files" and pick the wrong verb (e.g. loop
``search_files`` instead of opening a message) — we expose a distinct mail
vocabulary: ``list_emails`` / ``read_email`` / ``search_email``.

``read_email`` is a thin subclass of ``read_file`` (same resolution and
session-file materialization). ``list_emails`` / ``search_email`` have their
own run loop over the mail clients' ``list_messages`` / ``search_messages``:
a mailbox is browsed by folder, read state and received window, and must page
to completion rather than stop at the first page. All three gate on the mail
capabilities (``LIST_EMAILS`` / ``READ_EMAIL`` / ``SEARCH_EMAILS``).
Because mail clients advertise only the mail capabilities, a mailbox agent
sees ONLY these tools; a drive/SharePoint agent still sees the file tools; a
mixed agent sees both, each scoped to its own connection.
"""
from __future__ import annotations

from typing import Any, AsyncIterator, Dict, Optional, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEndEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.email_tools import (
    ListEmailsInput,
    ListEmailsOutput,
    MailFolderEntry,
    SearchEmailsInput,
    SearchEmailsOutput,
)
from app.ai.tools.schemas.file_tools import (
    FileEntry,
    ReadFileInput,
    ReadFileOutput,
)
from app.data_sources.clients.base import Capability

from .read_file import ReadFileTool

#: Preview characters rendered per row in the observation. Graph's bodyPreview
#: is 255 chars; this keeps a full page of rows inside one observation.
_OBS_PREVIEW_CHARS = 180
#: Places a search-index hit names per message in the observation.
_OBS_MATCHES = 4


def _email_row(e: dict) -> str:
    from app.ai.tools.implementations._file_tool_common import email_inventory_row
    row = email_inventory_row(e)
    extras = []
    if e.get("is_read") is False:
        extras.append("UNREAD")
    if e.get("folder"):
        extras.append(f"in {e['folder']}")
    if extras:
        row += " (" + ", ".join(extras) + ")"
    preview = " ".join(str(e.get("preview") or "").split())
    if preview:
        if len(preview) > _OBS_PREVIEW_CHARS:
            preview = preview[: _OBS_PREVIEW_CHARS - 1] + "…"
        row += f"\n    {preview}"
    if e.get("matches"):
        # A hit from the search index: where the words are. An attachment
        # match carries the id that opens that file.
        from app.data_sources.clients.mail_index import match_label
        labels = list(dict.fromkeys(match_label(m) for m in e["matches"]))
        row += "\n    matched in: " + "; ".join(labels[:_OBS_MATCHES])
    return row


def _folder_entry(row: Optional[dict]) -> Optional[dict]:
    if not row or not row.get("id"):
        return None
    return MailFolderEntry(
        id=str(row["id"]), name=str(row.get("name") or row["id"]),
        path=str(row.get("path") or row.get("name") or row["id"]),
        unread_count=row.get("unread_count"), total_count=row.get("total_count"),
    ).model_dump()


class _MailboxTool(Tool):
    """Shared run loop for list_emails / search_email.

    Every returned row is rendered into the observation (the planner reads the
    observation, not the output), and an incomplete result says so with the
    cursor to continue — the previous tools silently stopped at 25 messages,
    so a "summarise everything since yesterday" run reported a partial mailbox
    as if it were complete.
    """

    _required_capability: Capability
    _operation_name: str

    def _call(self, client, data, runtime_ctx) -> Any:  # pragma: no cover - overridden
        raise NotImplementedError

    def _scope(self, data, folder: Optional[dict]) -> str:
        bits = []
        if folder:
            bits.append(f"in {folder['path']}")
        if getattr(data, "unread_only", False):
            bits.append("unread")
        if getattr(data, "received_after", None):
            bits.append(f"received ≥ {data.received_after}")
        if getattr(data, "received_before", None):
            bits.append(f"received < {data.received_before}")
        return (" " + ", ".join(bits)) if bits else ""

    def _fail(self, data, msg: str) -> ToolEndEvent:
        out = {"success": False, "connection_id": data.connection_id, "error": msg}
        if getattr(data, "query", None) is not None:
            out["query"] = data.query
        return ToolEndEvent(type="tool.end", payload={
            "output": out, "observation": {"summary": msg, "success": False},
        })

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        from ._file_tool_common import friendly_tool_error, resolve_file_client

        data = self.input_model(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={
            "title": self._start_title(data),
            "connection_id": data.connection_id,
        })
        client, err = await resolve_file_client(runtime_ctx, data.connection_id, self._required_capability)
        if err:
            yield self._fail(data, err)
            return
        try:
            result = await self._call(client, data, runtime_ctx)
        except Exception as e:
            cname = getattr(getattr(client, "_bow_connection", None), "name", "") or ""
            yield self._fail(data, friendly_tool_error(self._operation_name, cname, e))
            return
        yield self._end(data, result)

    def _end(self, data, result: Dict[str, Any]) -> ToolEndEvent:
        if "folders" in result:
            folders = [f for f in (_folder_entry(r) for r in result["folders"]) if f]
            rows = []
            for f in folders:
                counts = []
                if f.get("unread_count") is not None:
                    counts.append(f"{f['unread_count']} unread")
                if f.get("total_count") is not None:
                    counts.append(f"{f['total_count']} total")
                rows.append(f"{f['path']}" + (f" ({', '.join(counts)})" if counts else "") + f" [id={f['id']}]")
            return ToolEndEvent(type="tool.end", payload={
                "output": {"success": True, "connection_id": data.connection_id,
                           "file_count": 0, "files": [], "folders": folders},
                "observation": {
                    "summary": f"Mailbox has {len(folders)} folder(s). Pass a path or id as folder_id."
                               + (f" {result['note']}" if result.get("note") else ""),
                    "details": "\n".join(rows),
                    "success": True,
                },
            })

        entries = [FileEntry(
            id=f.get("id"), name=f.get("name") or "(no subject)",
            path=f.get("path") if isinstance(f.get("path"), str) else None,
            mime_type=f.get("mime_type"), size=f.get("size"),
            modified_at=f.get("modified_at"),
            sender=f.get("sender") or f.get("from"),
            web_url=f.get("web_url"),
            preview=f.get("preview"), is_read=f.get("is_read"), folder=f.get("folder"),
            matches=f.get("matches"), index_status=f.get("index_status"),
        ).model_dump() for f in result.get("items") or []]
        folder = _folder_entry(result.get("folder"))
        cursor = result.get("next_cursor")
        summary = f"{self._verb(data)} {len(entries)} email(s){self._scope(data, folder)}"
        if folder and folder.get("total_count") is not None:
            summary += (
                f" — folder holds {folder['total_count']} message(s)"
                + (f", {folder['unread_count']} unread" if folder.get("unread_count") is not None else "")
            )
        if cursor:
            summary += (
                f". INCOMPLETE: more messages match. Call {self._operation_name} again with "
                f'cursor="{cursor}" (keep going until no cursor is returned) before '
                "concluding anything about the whole set."
            )
        elif result.get("partial"):
            # The source could not cover its whole scope: an exhausted cursor is
            # the end of what was read, not of what exists.
            summary += ". No more messages in the part that was read."
        elif result.get("ranked"):
            # A ranked index answer is the best matches, never "all of them".
            summary += "."
        else:
            summary += ". Complete: these are all the matching messages."
        if result.get("note"):
            # What the listing covered, when that is not a single folder.
            summary += f" {result['note']}"
        observation: Dict[str, Any] = {"summary": summary, "success": True}
        if entries:
            observation["details"] = "\n".join(_email_row(e) for e in entries)
        output: Dict[str, Any] = {
            "success": True,
            "connection_id": data.connection_id,
            "file_count": len(entries),
            "files": entries,
            "truncated": bool(cursor),
            "next_cursor": cursor,
            "folder": folder,
        }
        if getattr(data, "query", None) is not None:
            output["query"] = data.query
        if result.get("source"):
            output["source"] = result["source"]
            output["indexed_at"] = result.get("indexed_at")
        return ToolEndEvent(type="tool.end", payload={"output": output, "observation": observation})


class ListEmailsTool(_MailboxTool):
    """List messages in a Gmail or Outlook mailbox (or its folders)."""

    _required_capability = Capability.LIST_EMAILS
    _operation_name = "list_emails"

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="list_emails",
            description=(
                "List emails in a Gmail, Outlook / Microsoft 365 or Exchange Server "
                "mailbox, newest first. Filter server-side with folder_id (e.g. 'Ops', "
                "'Inbox/Telex In'), unread_only, received_after / received_before "
                "(ISO-8601). An Exchange Server connection can hold several "
                "mailboxes: with no folder_id it lists the default Inbox, and a "
                "shared mailbox's folders carry its address as a prefix. "
                "Each row has id, subject, sender, received time, "
                "read state, folder and a body preview — usually enough to triage "
                "without opening the message. Results are paged: when the summary "
                "says INCOMPLETE, call again with the given cursor until no cursor "
                "is returned — never summarise a window you have not fully listed. "
                "list_folders=true returns the folder tree with unread counts. "
                "Open a message with `read_email`; find by keyword with `search_email`."
            ),
            category="research",
            input_schema=ListEmailsInput.model_json_schema(),
            output_schema=ListEmailsOutput.model_json_schema(),
            idempotent=True,
            timeout_seconds=90,
            tags=["email", "gmail", "outlook", "exchange", "mail", "inbox", "list", "folder", "unread"],
            requires_capability="list_emails",
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ListEmailsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ListEmailsOutput

    def _start_title(self, data) -> str:
        return "Listing mail folders" if data.list_folders else "Listing emails"

    def _verb(self, data) -> str:
        return "Listed"

    async def _call(self, client, data, runtime_ctx) -> Dict[str, Any]:
        import asyncio
        if data.list_folders:
            folders = await asyncio.to_thread(client.list_mail_folders)
            # A connection spanning several mailboxes says which ones it could not open.
            note = getattr(client, "folders_note", None)
            return {"folders": folders, "note": await asyncio.to_thread(note) if note else None}
        return await asyncio.to_thread(
            client.list_messages,
            folder=data.folder_id, unread_only=data.unread_only,
            received_after=data.received_after, received_before=data.received_before,
            max_results=data.max_results, cursor=data.cursor,
        )


class ReadEmailTool(ReadFileTool):
    """Read a full email/message from a Gmail or Outlook mailbox by its id."""

    _required_capability = Capability.READ_EMAIL
    _start_noun = "email"
    _operation_name = "read_email"
    # Read live, shown to the agent, never kept as a report file (see ReadFileTool).
    _keep_session_copy = False

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="read_email",
            description=(
                "Read a full email from a Gmail, Outlook / Microsoft 365 or Exchange "
                "Server mailbox and "
                "attach it to the conversation. Pass the message id (from "
                "`list_emails` or `search_email`) as `file_id`, and the mailbox "
                "connection as `connection_id`. Returns the message headers "
                "(subject, from, to, date, and a `Link:` line with the message's "
                "URL in Gmail or Outlook on the web, when the mailbox serves one) plus the body as plain "
                "text, so you can quote and analyse it directly — cite the "
                "`Link:` URL when pointing the user at the message, never the "
                "opaque id. USE THIS — not read_file — to open a message "
                "surfaced by list_emails / search_email. An Outlook or Exchange "
                "message with attached files lists them with a file_id each "
                "(`<message id>#att:<n>:<name>`): pass that file_id here to read "
                "the attachment itself (PDF, Word, Excel, ... — `page_range` and "
                "`sheet` work as in read_file)."
            ),
            category="research",
            input_schema=ReadFileInput.model_json_schema(),
            output_schema=ReadFileOutput.model_json_schema(),
            idempotent=True,
            timeout_seconds=60,
            tags=["email", "gmail", "outlook", "exchange", "mail", "message", "read"],
            requires_capability="read_email",
        )


class SearchEmailsTool(_MailboxTool):
    """Search a Gmail or Outlook mailbox using its provider-native query."""

    _required_capability = Capability.SEARCH_EMAILS
    _operation_name = "search_email"

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="search_email",
            description=(
                "Search a Gmail, Outlook / Microsoft 365 or Exchange Server mailbox "
                "with a provider-native query. Outlook and Exchange Server take "
                "keywords over subject, body and sender (`from:`, `subject:`, `OR`, "
                "quoted phrases); Gmail takes inbox syntax (`from:`, "
                "`has:attachment`). Narrow with folder_id, "
                "unread_only and received_after / received_before rather than "
                "query terms. Rows carry sender, received time, read state and a "
                "body preview. Paged like list_emails: follow the cursor until none "
                "is returned. To cover EVERY message in a window, prefer "
                "list_emails with received_after — keyword searches miss messages "
                "that don't use the keyword. Open one with `read_email`. "
                "When the connection keeps a SEARCH INDEX (its schema entry says so), "
                "the default `source=auto` answers from it for PLAIN WORDS and quoted "
                "phrases: they are matched against every message and, where indexed, the "
                "text inside attached files (PDF, Word, Excel, ...), ranked, and each hit "
                "says where it matched — for an attachment, with the file_id to pass to "
                "`read_email`. A query with operators (`from:`, `subject:`, AND, OR, NOT) "
                "is answered by the mail server instead, which enforces them. "
                "Use source=\"live\" to ask the mail server instead, source=\"index\" "
                "for the index alone."
            ),
            category="research",
            input_schema=SearchEmailsInput.model_json_schema(),
            output_schema=SearchEmailsOutput.model_json_schema(),
            idempotent=True,
            timeout_seconds=90,
            tags=["email", "gmail", "outlook", "exchange", "mail", "message", "search"],
            requires_capability="search_emails",
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return SearchEmailsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return SearchEmailsOutput

    def _start_title(self, data) -> str:
        return f"Searching emails: {data.query!r}"

    def _verb(self, data) -> str:
        return f"Search {data.query!r} found"

    async def _live(self, client, data, **overrides) -> Dict[str, Any]:
        import asyncio
        kwargs = dict(
            folder=data.folder_id, unread_only=data.unread_only,
            received_after=data.received_after, received_before=data.received_before,
            max_results=data.max_results, cursor=data.cursor,
        )
        kwargs.update(overrides)
        return await asyncio.to_thread(client.search_messages, data.query, **kwargs)

    async def _call(self, client, data, runtime_ctx) -> Dict[str, Any]:
        """Answer from the connection's search index, the mail server, or both.

        The index is used only for mail the caller can open right now (the
        client is asked), and never for what it does not hold: read state, a
        continued live page, provider operators.
        """
        from app.schemas.data_source_registry import has_shared_mail_index

        conn = getattr(client, "_bow_connection", None)
        indexed = conn is not None and has_shared_mail_index(conn)
        if data.source == "index":
            if not indexed:
                raise ValueError(
                    "This mailbox connection has no search index. Search it live: leave `source` out.")
            if data.unread_only:
                raise ValueError(
                    "The search index does not record whether a message was read. "
                    "Use source=\"live\" with unread_only.")
        if not indexed or data.source == "live" or data.cursor or data.unread_only:
            result = await self._live(client, data)
            return {**result, "source": "live"} if indexed else result

        found, why_not = await self._index_search(client, conn, data, runtime_ctx)
        if found is None:
            if data.source == "index":
                raise ValueError(why_not)
            result = await self._live(client, data)
            return {**result, "source": "live",
                    "note": " ".join(x for x in (result.get("note"), f"Searched live: {why_not}") if x)}
        if data.source == "index":
            if found.pop("unindexed_scopes", None):
                found["note"] += (" A person's own mailbox is not in the index: leave `source` out "
                                  "to search it as well.")
            return found

        # auto: the index knows nothing newer than its last run. Ask the mail
        # server for that stretch only and put what it finds first.
        fresh: list = []
        newer_failed = False
        known = {e.get("id") for e in found["items"]}
        if found.get("indexed_at"):
            try:
                live = await self._live(client, data, received_after=_later(found["indexed_at"], data.received_after),
                                        cursor=None)
                fresh = [e for e in (live.get("items") or []) if e.get("id") not in known]
            except Exception:
                newer_failed = True
        # Mailboxes the index does not hold (a person's own mailbox next to
        # indexed shared ones) are searched live over the whole range asked
        # for: the index timestamp says nothing about them.
        elsewhere: list = []
        elsewhere_failed = False
        for scope in found.pop("unindexed_scopes", []):
            try:
                live = await self._live(client, data, folder=scope, cursor=None)
                seen = known | {e.get("id") for e in fresh + elsewhere}
                elsewhere += [e for e in (live.get("items") or []) if e.get("id") not in seen]
            except Exception:
                elsewhere_failed = True
        if not found["items"] and not fresh and not elsewhere:
            # Nothing in the index: a keyword index can miss what the server's
            # own search finds (other word forms, mail older than the index).
            result = await self._live(client, data)
            return {**result, "source": "live",
                    "note": " ".join(x for x in (result.get("note"),
                                                 "The search index had no match; these are the mail server's results.") if x)}
        note = found["note"]
        if fresh:
            note += f" {len(fresh)} message(s) newer than the index were found live and are listed first."
        elif newer_failed:
            note += " Mail newer than the index could not be checked live."
        if elsewhere:
            note += (f" {len(elsewhere)} message(s) from mailboxes the index does not hold were found live "
                     "and are mixed in.")
        elif elsewhere_failed:
            note += " Mailboxes the index does not hold could not be searched live."
        items = (fresh + _interleave(found["items"], elsewhere))[: data.max_results]
        return {**found, "items": items, "note": note, "source": "index+live" if fresh or elsewhere else "index"}

    async def _index_search(self, client, conn, data, runtime_ctx):
        """(result, None) from the search index, or (None, why it cannot answer)."""
        import asyncio

        from app.data_sources.clients import mail_index
        from app.data_sources.clients._fulltext import parse_query
        from app.data_sources.clients.mail_common import parse_mail_datetime
        from app.services.file_index_store import FileIndexStore, SearchFilter

        words = mail_index.index_query(data.query)
        if words is None:
            return None, mail_index.INDEX_QUERY_REFUSAL
        db = runtime_ctx.get("db")
        if db is None:
            return None, "the search index is not reachable from here."
        store = FileIndexStore(db)
        stats = await store.stats(str(conn.id))
        if not stats.get("files"):
            return None, "the search index has not been built yet (an admin can press Reindex on the connection)."
        if hasattr(client, "index_own_mailbox"):
            client.index_own_mailbox = getattr(conn, "auth_policy", None) == "system_only"
        readable = await asyncio.to_thread(client.indexed_mailboxes_readable)
        if not readable:
            return None, "this account cannot open the indexed mailbox."

        folder_row = None
        only_mailbox = None
        unindexed_scopes: list = []
        if data.folder_id:
            folder_row = await asyncio.to_thread(client.resolve_mail_folder, data.folder_id)
            folder_mailbox = (client.mailbox_key_of_folder(folder_row)
                              if hasattr(client, "mailbox_key_of_folder") else None)
            if folder_mailbox is not None and folder_mailbox not in readable:
                return None, "this folder is in a mailbox the search index does not hold."
            if folder_row.get("whole_mailbox"):
                only_mailbox = folder_mailbox
        elif hasattr(client, "unindexed_mailbox_scopes"):
            unindexed_scopes = list(client.unindexed_mailbox_scopes())
        after, before = parse_mail_datetime(data.received_after), parse_mail_datetime(data.received_before)
        bounds = SearchFilter(
            date_from=after.replace(tzinfo=None) if after else None,
            date_to=before.replace(tzinfo=None) if before else None,
        )
        # Folder and mailbox are checked on the hits, so ask for more than is wanted.
        hits = await store.search(str(conn.id), parse_query(words), limit=min(data.max_results * 4, 200), where=bounds)

        def in_scope(meta: dict) -> bool:
            box = str(meta.get("mailbox") or "").lower()
            if box not in readable or (only_mailbox and box != only_mailbox):
                return False
            if folder_row is not None and not folder_row.get("whole_mailbox"):
                want = str(folder_row.get("path") or "").lower()
                have = str(meta.get("folder") or "").lower()
                return bool(want) and (have == want or have.startswith(want + "/"))
            return True

        # The index may have been built by an identity that sees more of a
        # mailbox than the caller (access is granted folder by folder). Every
        # hit is asked for under the caller's own identity before anything
        # about it is returned; when the server cannot say, search live.
        candidates = [h for h in hits if in_scope(h.meta or {})]
        probe = getattr(client, "readable_message_ids", None)
        if candidates and probe is None:
            return None, "access to the indexed messages could not be confirmed for this account."
        kept: list = []
        for start in range(0, len(candidates), data.max_results):
            if len(kept) >= data.max_results:
                break
            chunk = candidates[start:start + data.max_results]
            try:
                allowed = await asyncio.to_thread(probe, [h.file_id for h in chunk])
            except Exception:
                return None, "access to the indexed messages could not be confirmed for this account."
            kept += [h for h in chunk if h.file_id in allowed]
        items = [
            mail_index.entry_from_hit(h.file_id, h.meta, [(x.kind, x.loc) for x in h.sections], h.status)
            for h in kept
        ][: data.max_results]
        last = await _index_updated_at(db, str(conn.id)) or stats.get("last_indexed_at")
        indexed_at = last.replace(microsecond=0).isoformat() + "Z" if last is not None else None
        note = (
            f"From the search index ({stats['files']} message(s) indexed"
            + (f", last updated {indexed_at}" if indexed_at else "") + "): best matches first, "
            "not every message that mentions a word. An attachment match is opened with read_email "
            "and the attachment's file_id."
        )
        return {
            "items": items, "next_cursor": None, "folder": folder_row, "note": note,
            "partial": False, "ranked": True, "source": "index", "indexed_at": indexed_at,
            "unindexed_scopes": unindexed_scopes,
        }, None


async def _index_updated_at(db, connection_id: str):
    """When the last run that brought the search index up to date started
    (naive UTC), or None. Mail received after it may not be indexed; a run
    that could not open the mailbox does not count."""
    from sqlalchemy import select

    from app.models.connection_indexing import ConnectionIndexing, ConnectionIndexingStatus
    rows = (await db.execute(
        select(ConnectionIndexing.started_at, ConnectionIndexing.created_at, ConnectionIndexing.stats_json).where(
            ConnectionIndexing.connection_id == connection_id,
            ConnectionIndexing.user_id.is_(None),
            ConnectionIndexing.status == ConnectionIndexingStatus.COMPLETED.value,
        ).order_by(ConnectionIndexing.finished_at.desc()).limit(10)
    )).all()
    for started, created, stats in rows:
        if isinstance(stats, dict) and stats.get("fulltext"):
            return started or created
    return None


def _interleave(first: list, second: list) -> list:
    """Both lists in turn, so cutting the result short drops neither source."""
    out: list = []
    for i in range(max(len(first), len(second))):
        out += first[i:i + 1] + second[i:i + 1]
    return out


def _later(indexed_at: str, received_after: Optional[str]) -> str:
    """The later of the index's last update and the caller's own lower bound."""
    from app.data_sources.clients.mail_common import parse_mail_datetime
    try:
        floor = parse_mail_datetime(received_after)
    except ValueError:
        floor = None
    index_time = parse_mail_datetime(indexed_at)
    moment = max(floor, index_time) if floor else index_time
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
