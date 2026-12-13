"""E2E: the search index of a mail connection (`mail_index`).

Drives the real stack: POST /connections (kicks background indexing) →
ConnectionIndexingService → ConnectionService.refresh_schema → the mail
client's crawl → the full-text index → the `search_email` / `read_email`
agent tools. Only the Exchange server is simulated, at the HTTP boundary
(`tests/fixtures/fake_exchange.py`), and it evaluates every request against
its mailbox model.

What the index promises, one test per promise:

- "Emails and attachments" finds a message by words that only an attached
  file contains, says which attachment and where, and that attachment opens;
- "Emails" indexes messages and attachment names, never attachment text;
- "None" keeps the connection live only;
- the index follows the mailbox: a second run reads nothing that did not
  change, new mail is added, deleted mail disappears, mail older than the
  window and thrown-away mail is never in it;
- `source` chooses index, mail server, or both, and the default also finds
  mail that arrived after the last run;
- nobody is shown indexed mail they cannot open right now, mailbox by
  mailbox and folder by folder, and a person's own mailbox is never indexed
  but is still searched;
- a query with operators the index cannot enforce is answered by the server.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.file_search_corpus import write_pdf, write_xlsx
from tests.fixtures.fake_exchange import Message
from tests.unit.test_exchange_onprem_client import SALES, SUPPORT, URL, exchange  # noqa: F401  (fixture)

pytestmark = pytest.mark.e2e

# Far enough back that the fixture's fixed-date mail is always inside it.
ALL_MAIL = 3650


def _stamp(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mail(subject: str, *, days_ago: float = 1, body: str = "", attachments=(), files=None,
          sender=("Dana Levi", "dana@example.com")) -> Message:
    return Message(subject=subject, sender_name=sender[0], sender_email=sender[1], received=_stamp(days_ago),
                   body=body, attachments=list(attachments), files=dict(files or {}))


def _pdf(tmp_path: Path, pages) -> bytes:
    target = tmp_path / f"{uuid.uuid4().hex}.pdf"
    write_pdf(target, pages)
    return target.read_bytes()


def _xlsx(tmp_path: Path, sheets) -> bytes:
    target = tmp_path / f"{uuid.uuid4().hex}.xlsx"
    write_xlsx(target, sheets)
    return target.read_bytes()


def _poll_until_terminal(test_client, connection_id, headers, *, timeout_s: float = 30.0):
    deadline = time.perf_counter() + timeout_s
    last = None
    while time.perf_counter() < deadline:
        r = test_client.get(f"/api/connections/{connection_id}/indexing", headers=headers)
        if r.status_code == 404:
            time.sleep(0.05)
            continue
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.1)
    pytest.fail(f"Indexing did not reach a terminal state within {timeout_s}s; last={last!r}")


async def _run_tool(tool, org_id: str, arguments: dict) -> dict:
    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.organization import Organization

    async with async_session_maker() as db:
        org = (await db.execute(select(Organization).where(Organization.id == str(org_id)))).scalar_one()
        last = None
        async for event in tool.run_stream(arguments, {"db": db, "organization": org}):
            last = event
        return {**last.payload["output"], "observation": last.payload["observation"]}


async def _indexed(conn_id: str) -> dict:
    """What the index holds for a connection: ``{subject: mailbox}``."""
    import json

    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.file_index import FileIndexFile

    async with async_session_maker() as db:
        rows = (await db.execute(
            select(FileIndexFile.meta).where(FileIndexFile.connection_id == str(conn_id))
        )).scalars().all()
    out = {}
    for meta in rows:
        meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
        out[meta.get("subject")] = meta.get("mailbox")
    return out


@pytest.fixture
def mail(exchange, create_connection, test_client, create_user, login_user, whoami):  # noqa: F811
    """An org and a helper that connects the simulated Exchange server and
    waits for the first index run."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    class Mail:
        server = exchange

        def connect(self, mail_index: str = "attachments", auth_policy: str = "system_only", **config):
            conn = create_connection(
                name=f"Team mail {uuid.uuid4().hex[:6]}", type="exchange_onprem",
                config={"ews_url": URL, "shared_mailboxes": SUPPORT, "mail_index": mail_index,
                        "index_lookback_days": ALL_MAIL, **config},
                credentials={"username": "CORP\\svc-mail", "password": "service-secret"},
                auth_policy=auth_policy, user_token=token, org_id=org_id,
            )
            self.conn_id = conn["id"]
            return self.wait()

        def wait(self):
            run = _poll_until_terminal(test_client, self.conn_id, headers)
            assert run["status"] == "completed", run
            return run

        def reindex(self):
            r = test_client.post(f"/api/connections/{self.conn_id}/reindex", headers=headers)
            assert r.status_code == 200, r.text
            return self.wait()

        def set_config(self, **changes):
            r = test_client.get(f"/api/connections/{self.conn_id}", headers=headers)
            assert r.status_code == 200, r.text
            r = test_client.put(f"/api/connections/{self.conn_id}", headers=headers,
                                json={"config": {**(r.json().get("config") or {}), **changes}})
            assert r.status_code == 200, r.text
            return self.wait()

        def search(self, query: str, **kwargs) -> dict:
            from app.ai.tools.implementations.email_tools import SearchEmailsTool
            return asyncio.run(_run_tool(
                SearchEmailsTool(), org_id, {"connection_id": str(self.conn_id), "query": query, **kwargs}))

        def read(self, file_id: str, **kwargs) -> dict:
            from app.ai.tools.implementations.email_tools import ReadEmailTool
            return asyncio.run(_run_tool(
                ReadEmailTool(), org_id, {"connection_id": str(self.conn_id), "file_id": file_id, **kwargs}))

        def indexed(self) -> dict:
            return asyncio.run(_indexed(self.conn_id))

    return Mail()


def _subjects(out: dict) -> list:
    assert out.get("success"), out
    return [f["name"] for f in out["files"]]


def _fulltext(run: dict) -> dict:
    return (run.get("stats") or run.get("stats_json") or {}).get("fulltext") or {}


# ------------------------------------------------------- attachments are found


def test_words_inside_an_attachment_find_the_message_and_the_attachment_opens(mail, tmp_path):
    mail.server.shared[SUPPORT.lower()].add("Inbox", _mail(
        "Signed agreement", body="Please find the countersigned copy attached.",
        attachments=["agreement.pdf", "rates.xlsx"],
        files={
            "agreement.pdf": _pdf(tmp_path, [["Master services agreement"],
                                             ["Termination requires zephyrquartz notice of ninety days"]]),
            "rates.xlsx": _xlsx(tmp_path, {"Rates": [["tier", "price"], ["obsidianlark", 4120]]}),
        },
    ))
    mail.connect("attachments")

    for word, name, where in (("zephyrquartz", "agreement.pdf", ("page", 2)),
                              ("obsidianlark", "rates.xlsx", ("sheet", "Rates"))):
        out = mail.search(word, source="index")
        assert _subjects(out) == ["Signed agreement"], out
        match = next(m for m in out["files"][0]["matches"] if m.get("attachment") == name)
        assert match[where[0]] == where[1]
        # The match carries the id that opens that file, and the file holds the word.
        opened = mail.read(match["file_id"])
        assert opened.get("success"), opened
        assert word in str(opened), "the attachment's own text must come back"
        # The model reads the observation: it has to name the attachment too.
        assert name in out["observation"]["details"]


def test_reading_an_indexed_message_lists_its_attachments_with_ids(mail, tmp_path):
    mail.server.own.add("Inbox", _mail("Minutes", body="See file.", attachments=["minutes.pdf"],
                                       files={"minutes.pdf": _pdf(tmp_path, [["Agreed actions"]])}))
    mail.connect("attachments")
    hit = mail.search("minutes", source="index")["files"][0]
    text = str(mail.read(hit["id"]))
    assert "#att:0:minutes.pdf" in text


# ------------------------------------------------------------ the three modes


def test_emails_only_indexes_text_and_attachment_names_not_attachment_content(mail, tmp_path):
    mail.server.own.add("Inbox", _mail(
        "Signed agreement", body="The countersigned copy uses the marigoldfen clause.",
        attachments=["agreement.pdf"],
        files={"agreement.pdf": _pdf(tmp_path, [["Termination requires zephyrquartz notice"]])},
    ))
    mail.connect("emails")
    assert _subjects(mail.search("marigoldfen", source="index")) == ["Signed agreement"]
    assert _subjects(mail.search("agreement.pdf", source="index")) == ["Signed agreement"]
    assert _subjects(mail.search("zephyrquartz", source="index")) == []

    # Asking for attachments indexes what was left out, without a new message.
    mail.set_config(mail_index="attachments")
    assert _subjects(mail.search("zephyrquartz", source="index")) == ["Signed agreement"]


def test_no_index_means_live_only_and_asking_for_the_index_says_so(mail):
    mail.connect("none")
    assert mail.indexed() == {}
    assert "Quarterly revenue report" in _subjects(mail.search("revenue"))
    refused = mail.search("revenue", source="index")
    assert refused["success"] is False and "index" in refused["error"].lower()


def test_turning_the_index_off_removes_it(mail):
    mail.connect("emails")
    assert mail.indexed()
    mail.set_config(mail_index="none")
    assert mail.indexed() == {}


# ----------------------------------------------------- the index follows mail


def test_a_second_run_reads_nothing_and_changes_are_picked_up(mail):
    mail.server.own.add("Inbox", _mail("Going away", body="temporaryheron notice"))
    first = mail.connect("emails")
    count = len(mail.indexed())
    assert count > 0 and _fulltext(first).get("written") == count

    again = mail.reindex()
    assert _fulltext(again).get("written") == 0 and _fulltext(again).get("reused") == count, again

    inbox = mail.server.own.by_role("inbox")
    inbox.messages[:] = [m for m in inbox.messages if m.subject != "Going away"]
    mail.server.own.add("Inbox", _mail("Just arrived", body="freshkestrel update", days_ago=0.01))
    third = mail.reindex()
    assert _fulltext(third).get("written") == 1 and _fulltext(third).get("pruned") == 1, third
    assert _subjects(mail.search("freshkestrel", source="index")) == ["Just arrived"]
    assert _subjects(mail.search("temporaryheron", source="index")) == []


def test_discarded_and_old_mail_is_not_indexed(mail):
    mail.server.own.add("Inbox", _mail("Recent note", body="windowfinch", days_ago=3))
    mail.server.own.add("Inbox", _mail("Ancient note", body="windowfinch", days_ago=90))
    # Inside the window, so only the folder can keep them out.
    mail.server.own.add("Deleted Items", _mail("Thrown away", body="windowfinch", days_ago=2))
    mail.server.own.add("Junk Email", _mail("Unwanted offer", body="windowfinch", days_ago=2))
    mail.server.own.add("Drafts", _mail("Unsent reply", body="windowfinch", days_ago=2))
    mail.connect("emails", index_lookback_days=30)
    held = set(mail.indexed())
    assert "Recent note" in held and "Ancient note" not in held
    assert not held & {"Thrown away", "Unwanted offer", "Unsent reply"}


def test_only_the_named_folders_are_indexed(mail):
    mail.connect("emails", index_folders="Inbox/Projects")
    held = mail.indexed()
    assert "Apollo launch checklist" in held
    assert "Quarterly revenue report" not in held


# --------------------------------------------------------------------- source


def test_default_search_also_finds_mail_newer_than_the_index(mail):
    mail.server.own.add("Inbox", _mail("Indexed plan", body="cobaltwren roadmap", days_ago=2))
    mail.connect("emails")
    mail.server.own.add("Inbox", _mail("Late plan", body="cobaltwren addendum", days_ago=0))

    assert _subjects(mail.search("cobaltwren", source="index")) == ["Indexed plan"]
    both = mail.search("cobaltwren")
    assert set(_subjects(both)) == {"Indexed plan", "Late plan"}
    assert both["source"] == "index+live"
    live = mail.search("cobaltwren", source="live")
    assert set(_subjects(live)) == {"Indexed plan", "Late plan"} and live["source"] == "live"


def test_index_search_honours_dates_and_folders(mail):
    mail.server.own.add("Inbox", _mail("Old ledger", body="amberstoat totals", days_ago=40))
    mail.server.own.add("Inbox/Projects", _mail("New ledger", body="amberstoat totals", days_ago=2))
    mail.connect("emails")
    assert set(_subjects(mail.search("amberstoat", source="index"))) == {"Old ledger", "New ledger"}
    recent = mail.search("amberstoat", source="index", received_after=_stamp(10))
    assert _subjects(recent) == ["New ledger"]
    older = mail.search("amberstoat", source="index", received_before=_stamp(10))
    assert _subjects(older) == ["Old ledger"]
    filed = mail.search("amberstoat", source="index", folder_id="Inbox/Projects")
    assert _subjects(filed) == ["New ledger"]


def test_a_query_the_index_cannot_answer_goes_to_the_mail_server(mail):
    mail.connect("emails")
    refused = mail.search("is:unread revenue", source="index")
    assert refused["success"] is False
    assert mail.search("revenue", unread_only=True)["source"] == "live"


# --------------------------------------------------------------------- access


def test_indexed_mail_of_a_mailbox_the_identity_cannot_open_is_not_shown(mail):
    mail.connect("emails")
    assert "Customer cannot log in" in _subjects(mail.search("dashboard", source="index"))

    # The account loses its rights on the shared mailbox after the index was built.
    mail.server.denied.add(SUPPORT.lower())
    after = mail.search("dashboard")
    assert "Customer cannot log in" not in _subjects(after)


def test_a_delegate_with_one_folder_is_not_shown_indexed_mail_from_the_others(mail):
    """Exchange grants access folder by folder. The index is built by an
    identity that sees the whole shared mailbox; a caller who was only given
    its Inbox must get nothing about mail filed elsewhere in it."""
    support = mail.server.shared[SUPPORT.lower()]
    support.add_folder("Board")
    support.add("Board", _mail("Board minutes", body="tealheron acquisition price"))
    support.add("Inbox", _mail("Agenda for the call", body="tealheron call on Tuesday"))
    mail.connect("emails")
    assert set(_subjects(mail.search("tealheron", source="index"))) == {"Board minutes", "Agenda for the call"}

    # The same search by an identity that holds the Inbox only.
    mail.server.inbox_only.add(SUPPORT.lower())
    for source in ("index", "auto"):
        out = mail.search("tealheron", source=source)
        assert _subjects(out) == ["Agenda for the call"], source
        assert "acquisition" not in str(out)
        assert "Board minutes" not in str(out)


def test_a_folder_closed_after_the_index_run_is_not_shown(mail):
    support = mail.server.shared[SUPPORT.lower()]
    mail.connect("emails")
    assert "Outage in billing" in _subjects(mail.search("billing", source="index"))
    mail.server.hidden_folders.add(support.by_path("Inbox/Escalations").id)
    assert "Outage in billing" not in str(mail.search("billing", source="index"))
    assert "Outage in billing" not in str(mail.search("billing"))


def test_when_access_cannot_be_checked_the_search_goes_live(mail, monkeypatch):
    from app.data_sources.clients.exchange_onprem_client import ExchangeOnpremClient

    mail.connect("emails")

    def unsure(self, ids):
        raise ValueError("the server did not say")

    monkeypatch.setattr(ExchangeOnpremClient, "readable_message_ids", unsure)
    out = mail.search("dashboard")
    assert out["source"] == "live" and "Customer cannot log in" in _subjects(out)
    assert mail.search("dashboard", source="index")["success"] is False


def test_operators_are_answered_by_the_mail_server_not_the_index(mail):
    """`from:alice` must not return a message from someone else that only
    mentions Alice, which is what a plain-word index would do."""
    mail.server.own.add("Inbox", _mail("Report for the board", body="quillfinch report, thanks Alice",
                                       sender=("Bob Stone", "bob@example.com")))
    mail.server.own.add("Inbox", _mail("Quillfinch numbers", body="quillfinch report attached",
                                       sender=("Alice Reed", "alice@example.com")))
    mail.connect("emails")
    assert set(_subjects(mail.search("alice quillfinch", source="index"))) == {
        "Report for the board", "Quillfinch numbers"}

    out = mail.search("from:alice quillfinch")
    assert out["source"] == "live" and _subjects(out) == ["Quillfinch numbers"]
    for query in ("from:alice quillfinch", "alice AND quillfinch", "alice OR quillfinch"):
        refused = mail.search(query, source="index")
        assert refused["success"] is False, query
        assert mail.search(query)["source"] == "live", query


def test_older_mail_in_an_unindexed_mailbox_is_found_next_to_indexed_hits(mail):
    """With per-user sign-in the shared mailboxes are indexed and the
    person's own mailbox is searched live. A hit in the index must not cut
    the live search down to mail newer than the index."""
    support = mail.server.shared[SUPPORT.lower()]
    mail.server.own.add("Inbox", _mail("My own note", body="rosefinch budget draft", days_ago=20))
    support.add("Inbox", _mail("Team request", body="rosefinch budget request", days_ago=15))
    mail.connect("emails", auth_policy="user_required")
    assert "My own note" not in mail.indexed() and "Team request" in mail.indexed()

    out = mail.search("rosefinch")
    assert set(_subjects(out)) == {"My own note", "Team request"}
    assert out["source"] == "index+live"
    # Asking for the index alone says what it leaves out.
    only = mail.search("rosefinch", source="index")
    assert _subjects(only) == ["Team request"] and "own mailbox" in str(only)
    # A folder of the unindexed mailbox is searched live.
    mine = mail.search("rosefinch", folder_id="Inbox")
    assert _subjects(mine) == ["My own note"] and mine["source"] == "live"


def test_a_persons_own_mailbox_is_never_indexed(mail):
    """With per-user sign-in the default mailbox is each person's own: only
    the shared mailboxes may go in the index everyone searches."""
    mail.connect("emails", auth_policy="user_required", shared_mailboxes=f"{SUPPORT}, {SALES}")
    boxes = set(mail.indexed().values())
    assert boxes == {SUPPORT.lower(), SALES.lower()}


def test_a_service_account_connection_indexes_its_own_mailbox_too(mail):
    mail.connect("emails")
    held = mail.indexed()
    assert held.get("Quarterly revenue report") == "own"
    assert held.get("Customer cannot log in") == SUPPORT.lower()
