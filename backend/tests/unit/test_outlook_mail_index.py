"""Outlook Mail: a named shared mailbox and its search index.

Only Microsoft Graph is simulated, at the HTTP boundary: the fake answers by
path and query, so a test passes only when the connector asked for the right
mailbox and the right thing. The index sink is a recorder with the sink's
interface; what the real one stores is covered end to end in
``tests/e2e/test_mail_search_index.py``.
"""
from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import httpx
import pytest

from app.data_sources.clients import mail_index
from app.data_sources.clients._fulltext import parse_query
from app.data_sources.clients.graph_mail_client import GraphMailClient, planner_scope_note
from app.schemas.data_source_registry import has_shared_mail_index_for
from app.schemas.data_sources.configs import ExchangeOnpremConfig, OutlookMailConfig

SHARED = "Support@Example.com"
NOW = datetime.now(timezone.utc)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mime(subject: str, body: str, files=None) -> bytes:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, "Dana <dana@example.com>", "Team <support@example.com>"
    msg.set_content(body)
    for name, text in (files or {}).items():
        msg.add_attachment(text.encode(), maintype="text", subtype="plain", filename=name)
    return msg.as_bytes()


class FakeGraph:
    """One mailbox served under ``/users/<address>`` (and, for its owner, ``/me``)."""

    FOLDERS = [("f-inbox", "Inbox", "inbox"), ("f-sent", "Sent Items", "sentitems"),
               ("f-deleted", "Deleted Items", "deleteditems"), ("f-junk", "Junk Email", "junkemail"),
               ("f-drafts", "Drafts", "drafts")]

    def __init__(self, address: str = SHARED):
        self.address = address.lower()
        self.messages: list[dict] = []
        self.paths: list[str] = []
        #: Graph's answer to any request for this mailbox, when not None.
        self.refuse: int | None = None
        #: Folder roles the caller cannot see (folder-level sharing).
        self.hidden: set = set()
        #: Answer a read of one message with a server error.
        self.unwell = False

    def add(self, mid, subject, body, *, folder="f-inbox", days_ago=1.0, files=None):
        self.messages.append({"id": mid, "subject": subject, "body": body, "parentFolderId": folder,
                              "receivedDateTime": _iso(days_ago), "files": dict(files or {})})

    def _row(self, m):
        return {
            "id": m["id"], "subject": m["subject"], "receivedDateTime": m["receivedDateTime"],
            "parentFolderId": m["parentFolderId"], "hasAttachments": bool(m["files"]),
            "webLink": f"https://outlook.example/{m['id']}",
            "from": {"emailAddress": {"address": "dana@example.com"}},
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = urllib.parse.unquote(request.url.path.split("/v1.0", 1)[1])
        self.paths.append(path)
        q = dict(urllib.parse.parse_qsl(request.url.query.decode()))
        root = f"/users/{self.address}"
        if not path.lower().startswith(root):
            return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
        if self.refuse:
            return httpx.Response(self.refuse, json={"error": {"code": "ErrorAccessDenied"}})
        rest = path[len(root):]
        if rest == "/mailFolders":
            return httpx.Response(200, json={"value": [
                {"id": fid, "displayName": name, "parentFolderId": "root", "childFolderCount": 0}
                for fid, name, role in self.FOLDERS if role not in self.hidden]})
        m = re.fullmatch(r"/mailFolders/([^/]+)", rest)
        if m:
            fid = next((fid for fid, _n, role in self.FOLDERS
                        if m.group(1) in (fid, role) and role not in self.hidden), None)
            return (httpx.Response(200, json={"id": fid}) if fid
                    else httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}}))
        if rest == "/messages":
            rows = sorted(self.messages, key=lambda r: r["receivedDateTime"], reverse=True)
            bound = re.fullmatch(r"receivedDateTime ge (\S+)", q.get("$filter", ""))
            if bound:
                rows = [r for r in rows if r["receivedDateTime"] >= bound.group(1)]
            return httpx.Response(200, json={"value": [self._row(r) for r in rows]})
        m = re.fullmatch(r"/messages/([^/]+)(/\$value|/attachments)?", rest)
        if m:
            row = next((r for r in self.messages if r["id"] == m.group(1)), None)
            if row is None:
                return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
            role = next(role for fid, _n, role in self.FOLDERS if fid == row["parentFolderId"])
            if role in self.hidden:
                return httpx.Response(403, json={"error": {"code": "ErrorAccessDenied"}})
            if self.unwell:
                return httpx.Response(500, json={"error": {"code": "InternalServerError"}})
            if m.group(2) == "/$value":
                return httpx.Response(200, content=_mime(row["subject"], row["body"], row["files"]))
            if m.group(2) == "/attachments":
                return httpx.Response(200, json={"value": [{"name": n, "isInline": False} for n in row["files"]]})
            return httpx.Response(200, json={
                **self._row(row), "body": {"contentType": "text", "content": row["body"]},
                "toRecipients": [{"emailAddress": {"address": "support@example.com"}}], "ccRecipients": [],
            })
        return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})


class Sink:
    """Records what a crawl hands to the index."""

    def __init__(self, current=()):
        self.current = dict(current)
        self.entries: dict = {}
        self.walk_truncated = False

    def is_current(self, file_id, version):
        return self.current.get(file_id) == version

    def write(self, file_id, path, version, doc, meta=None, doc_date=None):
        self.entries[file_id] = {"path": path, "version": version, "doc": doc, "meta": meta, "date": doc_date}

    def flush(self):
        pass

    def finds(self, word: str) -> set:
        """Ids of the recorded entries whose indexed terms contain ``word``."""
        want = {form for term in parse_query(word).terms for form in term.forms}
        return {fid for fid, entry in self.entries.items()
                if any(want & {t.base for t in section.terms} for section in entry["doc"].sections)}


def _client(fake: FakeGraph, **config) -> GraphMailClient:
    client = GraphMailClient(access_token="delegated-test-token", **config)
    client._http = httpx.Client(transport=httpx.MockTransport(fake))
    return client


@pytest.fixture
def graph():
    fake = FakeGraph()
    fake.add("m1", "Signed agreement", "The countersigned copy is attached.",
             files={"agreement.txt": "Termination requires zephyrquartz notice."})
    fake.add("m2", "Lunch", "Shall we try the marigoldfen place?", days_ago=2)
    fake.add("m3", "Binned", "discardedsparrow", folder="f-deleted")
    fake.add("m4", "Spam", "discardedsparrow", folder="f-junk")
    fake.add("m5", "Unsent", "discardedsparrow", folder="f-drafts")
    fake.add("m6", "Our reply", "sentwagtail confirmed", folder="f-sent")
    return fake


# ------------------------------------------------------------ whose mailbox


def test_a_named_mailbox_is_the_one_every_read_goes_to(graph):
    client = _client(graph, mailbox=SHARED)
    listed = client.list_messages()["items"]
    assert {i["id"] for i in listed} >= {"m1", "m2"}
    assert "countersigned" in client.read_file("m1")
    assert graph.paths and all(p.lower().startswith(f"/users/{SHARED.lower()}") for p in graph.paths)


def test_without_a_named_mailbox_nothing_is_indexed_whatever_the_setting(graph):
    client = GraphMailClient(access_token="delegated-test-token", mail_index="attachments")
    client._http = httpx.Client(transport=httpx.MockTransport(graph))
    sink = Sink()
    assert client.get_schemas(section_sink=sink) == []
    assert sink.entries == {} and graph.paths == [], "a personal mailbox must never reach the shared index"


def test_reading_a_message_names_its_attachments_by_id_and_the_id_resolves(graph):
    from app.data_sources.clients._email_text import extract_email_attachment, split_attachment_id

    client = _client(graph, mailbox=SHARED)
    text = client.read_file("m1")
    attachment_id = re.search(r"file_id: (\S+)", text).group(1)
    parent, chain = split_attachment_id(attachment_id)
    assert parent == "m1"
    content, name, _mime_type = client.read_message_bytes(parent)
    data, leaf, _ = extract_email_attachment(content, name, chain)
    assert leaf == "agreement.txt" and b"zephyrquartz" in data
    # A message without files says nothing about attachments.
    assert "file_id:" not in client.read_file("m2")


# --------------------------------------------------------------------- crawl


def test_attachments_setting_indexes_the_text_inside_attached_files(graph):
    sink = Sink()
    _client(graph, mailbox=SHARED, mail_index="attachments").get_schemas(section_sink=sink)
    assert sink.finds("zephyrquartz") == {"m1"}
    located = [s.loc for s in sink.entries["m1"]["doc"].sections if s.kind == mail_index.KIND_ATTACHMENT]
    assert located and all(loc["attachment"] == "agreement.txt" for loc in located)
    assert sink.entries["m1"]["meta"]["mailbox"] == SHARED.lower()
    assert sink.entries["m1"]["date"] is not None


def test_emails_setting_never_downloads_or_indexes_attachment_content(graph):
    sink = Sink()
    _client(graph, mailbox=SHARED, mail_index="emails").get_schemas(section_sink=sink)
    assert sink.finds("zephyrquartz") == set()
    assert sink.finds("countersigned") == {"m1"}
    assert sink.finds("agreement") == {"m1"}, "the attachment's name is part of the message"
    assert not any(p.endswith("/$value") for p in graph.paths)


def test_sent_mail_is_indexed_and_discarded_or_unsent_mail_is_not(graph):
    sink = Sink()
    _client(graph, mailbox=SHARED, mail_index="emails").get_schemas(section_sink=sink)
    assert set(sink.entries) == {"m1", "m2", "m6"}
    assert sink.finds("discardedsparrow") == set()


def test_mail_outside_the_window_or_the_named_folders_is_left_out(graph):
    graph.add("old", "Last year", "ancientdunlin", days_ago=200)
    sink = Sink()
    _client(graph, mailbox=SHARED, mail_index="emails", index_lookback_days=30).get_schemas(section_sink=sink)
    assert "old" not in sink.entries and "m1" in sink.entries

    only_sent = Sink()
    _client(graph, mailbox=SHARED, mail_index="emails", index_folders="Sent Items").get_schemas(section_sink=only_sent)
    assert set(only_sent.entries) == {"m6"}


def test_an_unchanged_message_is_not_fetched_again(graph):
    first = Sink()
    _client(graph, mailbox=SHARED, mail_index="attachments").get_schemas(section_sink=first)
    graph.paths.clear()
    second = Sink(current={fid: entry["version"] for fid, entry in first.entries.items()})
    _client(graph, mailbox=SHARED, mail_index="attachments").get_schemas(section_sink=second)
    assert second.entries == {}
    assert not any(re.search(r"/messages/[^/]+", p) for p in graph.paths), "only the listing may be read"

    # Changing what is indexed makes every stored entry stale.
    third = Sink(current={fid: entry["version"] for fid, entry in first.entries.items()})
    _client(graph, mailbox=SHARED, mail_index="emails").get_schemas(section_sink=third)
    assert set(third.entries) == set(first.entries)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_an_identity_that_may_not_open_the_mailbox_leaves_the_index_alone(graph, status):
    graph.refuse = status
    client = _client(graph, mailbox=SHARED, mail_index="emails")
    sink = Sink()
    assert client.get_schemas(section_sink=sink) == []
    assert client.catalog_identity_available is False and sink.entries == {}
    assert client.indexed_mailboxes_readable() == set()


def test_someone_who_sees_only_some_folders_adds_but_never_removes(graph):
    graph.hidden = {"sentitems"}
    sink = Sink()
    _client(graph, mailbox=SHARED, mail_index="emails").get_schemas(section_sink=sink)
    assert "m1" in sink.entries
    assert sink.walk_truncated is True, "a partial view of the mailbox must not prune the index"


def test_each_hit_is_checked_under_the_callers_identity_folder_by_folder(graph):
    """Opening the mailbox's Inbox says nothing about a message in another
    folder: someone given the Inbox only must not be told Sent Items mail is
    theirs to read, even though the mailbox itself still counts as readable."""
    full = _client(graph, mailbox=SHARED, mail_index="emails")
    assert full.readable_message_ids(["m1", "m2", "m6", "gone"]) == {"m1", "m2", "m6"}

    graph.hidden = {"sentitems"}
    delegate = _client(graph, mailbox=SHARED, mail_index="emails")
    assert delegate.indexed_mailboxes_readable() == {SHARED.lower()}
    assert delegate.readable_message_ids(["m1", "m2", "m6"]) == {"m1", "m2"}
    assert delegate.readable_message_ids([]) == set()


def test_an_answer_that_is_neither_yes_nor_no_is_not_taken_as_yes(graph):
    graph.unwell = True
    client = _client(graph, mailbox=SHARED, mail_index="emails")
    with pytest.raises(ValueError):
        client.readable_message_ids(["m1"])


def test_a_full_view_of_the_mailbox_may_prune(graph):
    client = _client(graph, mailbox=SHARED, mail_index="emails")
    sink = Sink()
    client.get_schemas(section_sink=sink)
    assert sink.walk_truncated is False and client.fulltext_scope_is_shared is True
    assert client.indexed_mailboxes_readable() == {SHARED.lower()}


# -------------------------------------------------------------------- config


@pytest.mark.parametrize("mode", ["emails", "attachments"])
def test_an_index_needs_a_named_mailbox(mode):
    with pytest.raises(ValueError):
        OutlookMailConfig(mail_index=mode)
    assert OutlookMailConfig(mail_index=mode, mailbox=SHARED).mail_index == mode
    assert OutlookMailConfig().mail_index == "none"


@pytest.mark.parametrize("config_cls,base", [
    (OutlookMailConfig, {"mailbox": SHARED}),
    (ExchangeOnpremConfig, {"ews_url": "https://mail.example.com"}),
])
def test_the_index_setting_takes_only_its_three_values(config_cls, base):
    for good in ("none", "emails", "attachments"):
        assert config_cls(**base, mail_index=good).mail_index == good
    with pytest.raises(ValueError):
        config_cls(**base, mail_index="everything")


def test_a_malformed_mailbox_address_is_refused():
    with pytest.raises(ValueError):
        OutlookMailConfig(mailbox="support at example")


def test_which_connections_keep_a_shared_index():
    assert has_shared_mail_index_for("outlook_mail", {"mailbox": SHARED, "mail_index": "emails"})
    assert not has_shared_mail_index_for("outlook_mail", {"mail_index": "emails"})
    assert not has_shared_mail_index_for("outlook_mail", {"mailbox": SHARED, "mail_index": "none"})
    assert has_shared_mail_index_for("exchange_onprem", '{"mail_index": "attachments"}')
    assert not has_shared_mail_index_for("exchange_onprem", {})
    assert not has_shared_mail_index_for("onedrive", {"mail_index": "emails"})


def test_the_planner_is_told_a_named_mailbox_is_not_the_users_own():
    assert planner_scope_note({}) == ""
    note = planner_scope_note({"mailbox": SHARED, "mail_index": "attachments"})
    assert SHARED in note and "attachment" in note.lower()


def test_sign_in_asks_for_shared_mailbox_permission_only_when_one_is_named():
    from types import SimpleNamespace

    from app.services.connection_oauth_service import get_oauth_params

    def scopes(config):
        conn = SimpleNamespace(
            type="outlook_mail", config=config, id="c1",
            decrypt_credentials=lambda: {"tenant_id": "t", "client_id": "c", "client_secret": "s"},
        )
        return set(get_oauth_params(conn)["scopes"].split())

    assert "Mail.Read.Shared" not in scopes({})
    shared = scopes({"mailbox": SHARED, "action_scopes": ["Mail.Send"]})
    assert {"Mail.Read", "Mail.Read.Shared", "Mail.Send", "Mail.Send.Shared"} <= shared


# ------------------------------------------------------------ text and query


@pytest.mark.parametrize("marker", [
    "On Mon, 3 Mar 2025 at 10:12, Dana Levi <dana@example.com> wrote:",
    "-----Original Message-----",
    "From: Dana Levi <dana@example.com>\nSent: Monday, March 3, 2025 10:12\nTo: Team",
])
def test_a_reply_is_indexed_without_the_mail_it_quotes(marker):
    text = f"Agreed, go ahead.\n\n{marker}\nThe earlier proposal mentions cedarpipit."
    kept = mail_index.strip_quoted_reply(text, "RE: Proposal")
    assert "Agreed" in kept and "cedarpipit" not in kept
    # A forward carries content that may exist nowhere else: it is kept whole.
    assert "cedarpipit" in mail_index.strip_quoted_reply(text, "FW: Proposal")


def test_quote_stripping_never_empties_a_message():
    text = "> all of this\n> is quoted"
    assert mail_index.strip_quoted_reply(text, "RE: x").strip()


@pytest.mark.parametrize("query,expected", [
    ("PO-48213", "PO-48213"),
    ('"main engine" breakdown', '"main engine" breakdown'),
    ("(pallet delivery)", "pallet delivery"),
    # Ordinary text that only looks like an operator.
    ("see https://example.com/a at 12:30", "see https://example.com/a at 12:30"),
    ("re-order form", "re-order form"),
    ("or and not", "or and not"),
])
def test_plain_words_and_phrases_are_the_index_query(query, expected):
    assert mail_index.index_query(query) == expected


@pytest.mark.parametrize("query", [
    # The index matches words anywhere in a message: it cannot promise who
    # sent it or where the word stands, nor either-or.
    "from:alice subject:report", "from:dana invoice", 'subject:"main engine" breakdown', "to:ops budget",
    "alice AND report", "invoice OR receipt", "(invoice OR receipt) acme",
    "is:unread budget", "hasattachments:true", "budget NOT draft", "NOT draft", "budget -draft",
])
def test_a_query_with_operators_is_left_to_the_server(query):
    assert mail_index.index_query(query) is None


def test_the_version_follows_content_setting_and_folder():
    base = mail_index.message_version("2026-01-05T10:00:00Z", 10, "emails", "Inbox")
    assert base == mail_index.message_version("2026-01-05T10:00:00Z", 10, "emails", "Inbox")
    assert base != mail_index.message_version("2026-01-05T10:00:00Z", 10, "attachments", "Inbox")
    assert base != mail_index.message_version("2026-01-05T10:00:00Z", 10, "emails", "Archive")
    assert base != mail_index.message_version("2026-01-05T10:00:01Z", 10, "emails", "Inbox")
