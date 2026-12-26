"""Exchange Server mail connector contract; only the remote HTTP boundary is faked.

The provider behind these tests (``tests/fixtures/fake_exchange.py``) evaluates
each request against a mailbox model, so a test passes only when the connector
asked Exchange for the right thing — not when it happens to echo a canned reply.
"""
from datetime import datetime, timedelta, timezone

import pytest
import requests

from app.data_sources.clients import _exchange_ews
from app.data_sources.clients._exchange_ews import ExchangeError
from app.data_sources.clients.exchange_onprem_client import ExchangeOnpremClient
from app.schemas.data_sources.configs import ExchangeOnpremConfig
from tests.fixtures.fake_exchange import READ_OPERATIONS, FakeExchange, Message

URL = "https://mail.example.com/EWS/Exchange.asmx"
SUPPORT = "support@example.com"
SALES = "sales@example.com"
T0 = datetime(2026, 10, 5, 6, 0, tzinfo=timezone.utc)


def stamp(hours_ago: float) -> str:
    return (T0 - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def msg(subject, hours_ago, *, sender=("Dana Levi", "dana@example.com"), body="", read=True, **kw):
    return Message(subject=subject, sender_name=sender[0], sender_email=sender[1],
                   received=stamp(hours_ago), body=body, is_read=read, **kw)


class _Response:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body = status, body
        self.headers = headers or {"Content-Length": str(len(body))}

    def iter_content(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def exchange(monkeypatch):
    """A small Exchange organization served at the HTTP boundary."""
    _exchange_ews.forget_rejected_credentials()
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    server = FakeExchange()
    server.own.add_folder("Projects", parent="Inbox")
    server.own.add_folder("Apollo", parent="Inbox/Projects")
    server.own.add_folder("Archive 2025")
    server.own.add("Inbox", msg("Quarterly revenue report", 1, body="Revenue grew twenty percent.", read=False))
    server.own.add("Inbox", msg("Lunch on Thursday?", 5, sender=("Noa Cohen", "noa@example.com")))
    server.own.add("Inbox", msg("Vendor contract renewal", 30, body="The contract renews in March."))
    server.own.add("Inbox/Projects/Apollo", msg("Apollo launch checklist", 3, body="Launch readiness review.", read=False))
    server.own.add("Archive 2025", msg("Revenue forecast 2025", 400, body="Old revenue numbers."))
    server.own.add("Deleted Items", msg("Revenue spam offer", 2, body="Discarded revenue newsletter."))
    server.own.add("Junk Email", msg("You won revenue", 2))
    support = server.add_shared(SUPPORT)
    support.add_folder("Escalations", parent="Inbox")
    support.add("Inbox", msg("Customer cannot log in", 2, sender=("Acme Buyer", "buyer@acme.example"),
                             body="Login fails after the revenue dashboard update.", read=False))
    support.add("Inbox/Escalations", msg("Outage in billing", 4, body="Billing is down."))
    server.add_shared(SALES).add("Inbox", msg("Renewal quote", 6, body="Quote attached."))

    state = {"status": None, "raw": None, "posts": 0, "identities": [], "fail_network": 0, "verify": True}

    def post(session, url, data=None, **kw):
        state["posts"] += 1
        # The session rules every on-premises connector must follow.
        assert kw["allow_redirects"] is False
        assert session.verify == state["verify"]
        assert session.trust_env is False
        assert url == URL
        if state["fail_network"]:
            state["fail_network"] -= 1
            raise requests.ConnectionError("connection reset")
        state["identities"].append(getattr(session.auth, "username", None))
        if state["status"]:
            return _Response(state["status"], b"<html>denied</html>")
        if state["raw"] is not None:
            return _Response(200, state["raw"])
        status, body = server.handle(data)
        return _Response(status, body)

    monkeypatch.setattr(requests.Session, "post", post)
    monkeypatch.setattr(_exchange_ews.time, "sleep", lambda seconds: state.setdefault("slept", []).append(seconds))
    server.state = state
    return server


def client(**overrides):
    params = {"ews_url": "https://mail.example.com", "username": "CORP\\dana", "password": "secret",
              "shared_mailboxes": f"{SUPPORT}, {SALES}"}
    params.update(overrides)
    return ExchangeOnpremClient(**params)


def subjects(result):
    return [item["name"] for item in result["items"]]


# ------------------------------------------------------------------ registration


@pytest.mark.parametrize("bad", [
    "http://mail.example.com",                 # plain HTTP without the lab switch
    "https://user:pw@mail.example.com",        # credentials in the URL
    "https://mail.example.com/EWS?x=1",        # query string
    "ftp://mail.example.com",
    "mail.example.com",
])
def test_unsafe_server_urls_are_refused_by_schema_and_client(bad):
    with pytest.raises(ValueError):
        client(ews_url=bad)
    with pytest.raises(ValueError):
        ExchangeOnpremConfig(ews_url=bad)


def test_a_connection_needs_at_least_one_mailbox():
    with pytest.raises(ValueError):
        client(shared_mailboxes="", include_own_mailbox=False)
    with pytest.raises(ValueError):
        ExchangeOnpremConfig(ews_url="https://mail.example.com", include_own_mailbox=False)


# ----------------------------------------------------------------------- folders


def test_a_shared_mailbox_without_access_is_skipped_and_reported(exchange):
    exchange.denied.add(SALES)
    c = client()
    paths = [f["path"] for f in c.list_mail_folders()]
    assert not any(p.startswith(SALES) for p in paths)
    assert f"{SUPPORT}/Inbox" in paths
    outcome = c.test_connection()
    assert outcome["success"] is True and SALES in outcome["message"]


def test_an_unreachable_mailbox_is_named_wherever_it_would_be_silently_missing(exchange):
    """The agent must never conclude it read a mailbox it could not open."""
    exchange.denied.add(SALES)
    c = client()
    assert SALES in c.unreachable_note() and SUPPORT not in c.unreachable_note()
    assert SALES in c.list_messages()["note"]
    assert SALES in c.search_messages("revenue")["note"]
    # A search scoped to one reachable place is not narrower than asked.
    assert c.search_messages("revenue", folder="Inbox")["note"] is None
    for call in (lambda: c.list_messages(folder=SALES), lambda: c.search_messages("x", folder=SALES)):
        with pytest.raises(ValueError) as error:
            call()
        assert "cannot be opened with this account" in str(error.value)
    assert client(shared_mailboxes=SUPPORT).unreachable_note() is None


def test_no_reachable_mailbox_is_an_error_not_an_empty_mailbox(exchange):
    exchange.denied.update({SUPPORT, SALES})
    c = client(include_own_mailbox=False)
    with pytest.raises(ExchangeError):
        c.list_mail_folders()
    assert c.test_connection()["success"] is False


def test_folder_level_sharing_exposes_the_inbox_subtree(exchange):
    """A colleague who shared only their Inbox: the top of the mailbox is not
    visible, but the Inbox and what is under it must still be reachable."""
    exchange.inbox_only.add(SUPPORT)
    c = client()
    paths = [f["path"] for f in c.list_mail_folders() if f["path"].startswith(SUPPORT)]
    assert paths == [f"{SUPPORT}/Inbox", f"{SUPPORT}/Inbox/Escalations"]
    assert subjects(c.list_messages(folder=SUPPORT)) == ["Customer cannot log in", "Outage in billing"]


def test_a_folder_tree_past_the_limit_is_reported_as_partly_read(exchange):
    """Folders beyond the limit were never read. A result over the folders
    that were must not be presented as the whole mailbox."""
    for i in range(510):
        exchange.own.add_folder(f"Folder {i:03d}")
    hidden = exchange.own.add("Folder 509", msg("needle beyond the limit", 1))
    c = client(shared_mailboxes="")
    assert len(c.list_mail_folders()) == 500
    assert "NOT COMPLETE" in c.folders_note()

    listed = c.list_messages()
    assert hidden.id not in [i["id"] for i in listed["items"]]
    assert listed["partial"] is True and "NOT COMPLETE" in listed["note"]

    found = c.search_messages("needle")
    assert found["items"] == [] and found["partial"] is True and "NOT COMPLETE" in found["note"]

    # One named folder that was read is a complete answer about that folder.
    assert c.list_messages(folder="Inbox")["partial"] is False
    assert c.search_messages("needle", folder="Inbox")["partial"] is False
    assert "500 mail folders" in c.test_connection()["message"]


def test_a_mailbox_left_unread_by_the_limit_is_not_called_inaccessible(exchange):
    for i in range(520):
        exchange.own.add_folder(f"Folder {i:03d}")
    c = client()
    assert not any(f["mailbox"] for f in c.list_mail_folders()), "the limit was used up by the first mailbox"
    note = c.coverage_note()
    assert SUPPORT in note and SALES in note and "Not read at all" in note
    assert c.unreachable_note() is None, "an unread mailbox is not an inaccessible one"
    with pytest.raises(ValueError) as error:
        c.list_messages(folder=SUPPORT)
    assert "was not read" in str(error.value) and "cannot be opened" not in str(error.value)
    assert c.search_messages("revenue")["partial"] is True


def test_a_tree_within_the_limit_is_not_flagged(exchange):
    c = client()
    assert c.coverage_note() is None and c.folders_note() is None
    assert c.list_messages()["partial"] is False and c.search_messages("revenue")["partial"] is False


@pytest.mark.parametrize("given, expected", [
    ("Inbox/Projects/Apollo", "Inbox/Projects/Apollo"),
    ("inbox/projects/apollo", "Inbox/Projects/Apollo"),     # case-insensitive path
    ("/Inbox/Projects/", "Inbox/Projects"),                  # tolerant of slashes
    ("Apollo", "Inbox/Projects/Apollo"),                     # unique display name
    ("sent", "Sent Items"),                                  # well-known alias
    ("junk", "Junk Email"),
    (f"{SUPPORT}/Inbox/Escalations", f"{SUPPORT}/Inbox/Escalations"),
])
def test_folders_resolve_by_path_name_or_alias(exchange, given, expected):
    assert client().resolve_mail_folder(given)["path"] == expected


def test_folder_ids_resolve_to_themselves(exchange):
    c = client()
    for row in c.list_mail_folders():
        assert c.resolve_mail_folder(row["id"])["path"] == row["path"]


def test_unknown_or_ambiguous_folder_names_list_the_real_ones(exchange):
    c = client()
    with pytest.raises(ValueError) as unknown:
        c.resolve_mail_folder("No Such Folder")
    assert "Inbox/Projects/Apollo" in str(unknown.value)
    # "Inbox" exists in three mailboxes: the default one wins through its role,
    # but a plain duplicate display name must not be guessed.
    exchange.own.add_folder("Escalations", parent="Inbox")
    with pytest.raises(ValueError) as ambiguous:
        client().resolve_mail_folder("Escalations")
    assert f"{SUPPORT}/Inbox/Escalations" in str(ambiguous.value)


# ----------------------------------------------------------------------- listing


def test_the_end_is_never_reported_while_a_folder_has_more(exchange, monkeypatch):
    """If one call cannot get past a run of same-second messages it says so;
    it must not hand back "no cursor", which the agent reads as complete."""
    from app.data_sources.clients import exchange_onprem_client as module
    monkeypatch.setattr(module, "_MAX_REQUESTS", 2)
    exchange.max_page = 1
    for folder in exchange.own.folders.values():
        folder.messages.clear()
    for i in range(12):
        exchange.own.add("Inbox", msg(f"burst {i}", 5.0))
    c = client(shared_mailboxes="")
    cursor, seen = None, []
    with pytest.raises(ValueError) as stuck:
        for _ in range(20):
            result = c.list_messages(max_results=1, cursor=cursor)
            seen += result["items"]
            cursor = result["next_cursor"]
            assert cursor, "reported complete with messages still unread"
    assert "Name a folder" in str(stuck.value) and 0 < len(seen) < 12


def test_whole_mailbox_cursor_belongs_to_its_mailbox(exchange):
    cursor = client().list_messages(max_results=1)["next_cursor"]
    assert cursor
    with pytest.raises(ValueError):
        client().list_messages(folder=SUPPORT, cursor=cursor)
    with pytest.raises(ValueError):
        client().list_messages(folder="Inbox", cursor=cursor)


def test_a_mailbox_with_too_many_folders_degrades_to_its_inbox_and_says_so(exchange):
    exchange.reject_multi_folder_search = True   # one folder per request
    for i in range(40):
        exchange.own.add_folder(f"Team {i:02d}")
        exchange.own.add(f"Team {i:02d}", msg(f"team mail {i}", 50 + i))
    c = client(shared_mailboxes="")
    c.search_messages("revenue")                 # the client learns the server's limit
    before = exchange.state["posts"]
    result = c.list_messages()
    assert subjects(result) == ["Quarterly revenue report", "Lunch on Thursday?", "Vendor contract renewal"]
    assert "only its Inbox" in result["note"]
    assert result["partial"] is True, "an Inbox-only answer is not the whole mailbox"
    assert exchange.state["posts"] - before <= 2


def test_listing_filters_are_applied_by_the_server(exchange):
    c = client()
    assert subjects(c.list_messages(folder="Inbox", unread_only=True)) == ["Quarterly revenue report"]
    window = c.list_messages(received_after=stamp(10), received_before=stamp(2))
    assert subjects(window) == ["Apollo launch checklist", "Lunch on Thursday?"]
    both = c.list_messages(unread_only=True, received_after=stamp(2))
    assert subjects(both) == ["Quarterly revenue report"]
    assert subjects(c.list_messages(received_after=stamp(0))) == []


def test_received_bounds_accept_plain_dates(exchange):
    assert subjects(client().list_messages(received_after="2026-10-05")) == [
        "Quarterly revenue report", "Apollo launch checklist", "Lunch on Thursday?",
    ]
    with pytest.raises(ValueError):
        client().list_messages(received_after="yesterday")


def test_a_cursor_only_continues_the_listing_it_came_from(exchange):
    exchange.own.add_folder("Bulk")
    for i in range(30):
        exchange.own.add("Bulk", msg(f"Bulk {i}", i))
    cursor = client().list_messages(folder="Bulk", max_results=10)["next_cursor"]
    with pytest.raises(ValueError):
        client().list_messages(folder="Inbox", cursor=cursor)
    with pytest.raises(ValueError):
        client().list_messages(folder="Bulk", cursor="not-a-cursor")


# ------------------------------------------------------------------------ search


def test_search_can_be_scoped_to_a_folder_or_a_whole_mailbox(exchange):
    c = client()
    assert subjects(c.search_messages("revenue", folder="Inbox")) == ["Quarterly revenue report"]
    in_support = c.search_messages("billing OR log", folder=SUPPORT)
    assert subjects(in_support) == ["Customer cannot log in", "Outage in billing"]
    assert in_support["folder"]["path"] == SUPPORT


def test_search_filters_narrow_the_results(exchange):
    c = client()
    assert subjects(c.search_messages("revenue", unread_only=True)) == [
        "Quarterly revenue report", "Customer cannot log in",
    ]
    assert subjects(c.search_messages("revenue", received_before=stamp(100))) == ["Revenue forecast 2025"]
    assert subjects(c.search_messages("revenue", received_after=stamp(1.5))) == ["Quarterly revenue report"]


def test_empty_search_is_refused(exchange):
    with pytest.raises(ValueError):
        client().search_messages("   ")


def test_a_search_cursor_resumes_mid_folder(exchange):
    exchange.own.add_folder("Bulk")
    for i in range(45):
        exchange.own.add("Bulk", msg(f"needle {i:02d}", i))
    c = client(shared_mailboxes="")
    first = c.search_messages("needle", folder="Bulk", max_results=20)
    second = c.search_messages("needle", folder="Bulk", max_results=20, cursor=first["next_cursor"])
    assert subjects(first) == [f"needle {i:02d}" for i in range(20)]
    assert subjects(second) == [f"needle {i:02d}" for i in range(20, 40)]
    with pytest.raises(ValueError):
        c.search_messages("needle", folder="Inbox", cursor=first["next_cursor"])


def test_a_folder_that_vanishes_mid_search_does_not_fail_it(exchange):
    c = client()
    c.list_mail_folders()
    exchange.hidden_folders.add(exchange.own.by_path("Archive 2025").id)
    assert subjects(c.search_messages("revenue")) == ["Quarterly revenue report", "Customer cannot log in"]


# ----------------------------------------------------------------------- reading

def test_reading_renders_headers_link_and_plain_text(exchange):
    exchange.own.add("Inbox", msg("Budget approval", 0.5, sender=("Dana Levi", "dana@example.com"),
                                  body="Approved.\nSee the attached sheet.",
                                  to=[("Finance Team", "finance@example.com"), ("", "cfo@example.com")],
                                  cc=[("Noa Cohen", "noa@example.com")], attachments=["budget.xlsx", "notes.pdf"]))
    c = client()
    text = c.read_file(c.list_messages()["items"][0]["id"])
    header, body = text.split("\n\n", 1)
    assert "Subject: Budget approval" in header
    assert "From: Dana Levi <dana@example.com>" in header
    assert "To: Finance Team <finance@example.com>, cfo@example.com" in header
    assert "Cc: Noa Cohen <noa@example.com>" in header
    # Each attached file is named with the id that opens it.
    for position, name in enumerate(["budget.xlsx", "notes.pdf"]):
        line = next(row for row in header.splitlines() if name in row)
        assert f"#att:{position}:{name}" in line
    assert "Link: https://" in header and f"Date: {stamp(0.5)}" in header
    assert body == "Approved.\nSee the attached sheet."


def test_html_only_bodies_are_reduced_to_text(exchange):
    exchange.own.add("Inbox", msg("Styled", 0.1, body="<p>Hello <b>team</b></p><p>Second&nbsp;line</p>", html=True))
    c = client()
    body = c.read_file(c.list_messages()["items"][0]["id"]).split("\n\n", 1)[1]
    assert "<" not in body and "Hello team" in body and "Second line" in body


# ------------------------------------------------------------ transport & safety

def test_only_read_operations_are_ever_sent(exchange):
    c = client()
    c.test_connection()
    c.list_mail_folders()
    items = c.list_messages()["items"]
    c.search_messages("revenue")
    c.read_file(items[0]["id"])
    assert exchange.operations and set(exchange.operations) <= READ_OPERATIONS


def test_rejection_is_forgotten_after_a_while(exchange, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(_exchange_ews.time, "monotonic", lambda: now[0])
    exchange.state["status"] = 401
    with pytest.raises(ExchangeError):
        client().list_messages()
    exchange.state["status"] = None
    with pytest.raises(ExchangeError):
        client().list_messages()
    now[0] += _exchange_ews.REJECTED_CREDENTIAL_TTL_SECONDS + 1
    assert subjects(client().list_messages())


def test_a_busy_server_is_retried_once_after_its_back_off(exchange):
    exchange.busy_requests = 1
    exchange.busy_back_off_ms = 700
    assert subjects(client().list_messages())
    assert exchange.state["slept"] == [0.7]


@pytest.mark.parametrize("status, code", [(302, "Redirected"), (404, "NotFound"), (403, "Forbidden"), (502, "HttpError")])
def test_http_failures_map_to_actionable_errors(exchange, status, code):
    exchange.state["status"] = status
    with pytest.raises(ExchangeError) as error:
        client().list_messages()
    assert error.value.code == code
    # Provider response bodies never reach the message.
    assert "denied" not in str(error.value)


@pytest.mark.parametrize("payload", [b"<html><body>Sign in</body></html>", b"not xml at all", b"<a/>"])
def test_a_url_that_is_not_the_mail_service_says_so(exchange, payload):
    exchange.state["raw"] = payload
    outcome = client().test_connection()
    assert outcome["success"] is False and "not an Exchange Web Services endpoint" in outcome["message"]


def test_an_oversized_response_is_refused_before_parsing(exchange, monkeypatch):
    monkeypatch.setattr(_exchange_ews, "MAX_RESPONSE_BYTES", 2048)
    exchange.own.add("Inbox", msg("Huge", 0.1, body="x" * 10_000))
    c = client()
    with pytest.raises(ExchangeError) as error:
        c.read_file(exchange.own.by_role("inbox").messages[-1].id)
    assert error.value.code == "TooLarge"


def test_older_servers_without_listing_extras_still_list_and_search(exchange):
    exchange.reject_listing_extras = True
    c = client()
    rows = c.list_messages()["items"]
    assert [r["name"] for r in rows][:1] == ["Quarterly revenue report"]
    assert rows[0]["preview"] is None and rows[0]["web_url"] is None
    assert subjects(c.search_messages("revenue"))[0] == "Quarterly revenue report"


# ------------------------------------------------------------- connection test


def test_the_generic_file_surface_maps_onto_mail(exchange):
    """Callers that predate the mail tools browse a mailbox as a file source."""
    c = client()
    assert [f["name"] for f in c.list_files(recursive=True)] == subjects(c.list_messages())
    assert [f["name"] for f in c.search_files("revenue", max_results=1)] == ["Quarterly revenue report"]
    assert c.get_schemas() == []


# ------------------------------------------- per-user connection without a shared account

class _ProbeResponse:
    def __init__(self, status, headers=None):
        self.status_code = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _probe(monkeypatch, status=None, headers=None, error=None):
    seen = {}

    def get(session, url, **kwargs):
        seen.update(url=url, auth=session.auth, trust_env=session.trust_env, verify=session.verify,
                    redirects=kwargs.get("allow_redirects"))
        if error is not None:
            raise error
        return _ProbeResponse(status, headers)

    def post(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("no EWS request may be sent without an identity")

    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(requests.Session, "post", post)
    return seen


def test_a_client_without_an_identity_can_be_built_but_reads_nothing(monkeypatch):
    _probe(monkeypatch, status=401)
    bare = client(username=None, password=None)
    assert bare.has_identity is False
    with pytest.raises(ExchangeError) as info:
        bare.list_mail_folders()
    assert "own Windows account" in str(info.value)


@pytest.mark.parametrize("status,headers,expected", [
    (404, {}, "not an Exchange Web Services endpoint"),
    (302, {"Location": "https://elsewhere"}, "redirected"),
    (401, {"WWW-Authenticate": "Basic realm=x"}, "does not use"),
    (200, {}, "did not ask for Windows sign-in"),
])
def test_test_without_an_identity_fails_when_the_url_is_not_exchange(monkeypatch, status, headers, expected):
    _probe(monkeypatch, status=status, headers=headers)
    result = client(username=None, password=None).test_connection()
    assert result["success"] is False and result["connectivity"] is False
    assert expected in result["message"]


def test_test_without_an_identity_reports_an_unreachable_server(monkeypatch):
    _probe(monkeypatch, error=requests.ConnectionError("refused"))
    result = client(username=None, password=None).test_connection()
    assert result["connectivity"] is False and "Cannot reach" in result["message"]


def test_test_without_an_identity_honours_verify_ssl(monkeypatch):
    seen = _probe(monkeypatch, status=401, headers={"WWW-Authenticate": "NTLM"})
    client(username=None, password=None, verify_ssl=False).test_connection()
    assert seen["verify"] is False
