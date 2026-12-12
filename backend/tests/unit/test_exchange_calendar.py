"""Exchange Server calendar tools; only the remote HTTP boundary is faked.

``tests/fixtures/fake_exchange.py`` evaluates every request against a mailbox
model the way Exchange does: a CalendarView refuses bodies and attendee lists
and stops at MaxEntriesReturned, and GetUserAvailability answers in the zone
the request names (UTC only here) with one response per address.

Contracts:

- the connector only ever reads: every operation sent is a read operation;
- a listing expands what the server returns into rows in the agent's zone,
  and says when it was cut short;
- only the connection's own mailbox and its configured shared mailboxes can be
  read; anything else is refused before anything is sent;
- free time is what nobody checked is busy, tentative or away in, and an
  attendee whose free/busy cannot be read is named;
- the calendar tools are off by default.
"""
import pytest
import requests

from app.data_sources.clients import _exchange_ews
from app.data_sources.clients.connector_actions import EFFECT_READ, actions_for_type
from app.data_sources.clients.exchange_onprem_client import ExchangeOnpremClient
from tests.fixtures.fake_exchange import READ_OPERATIONS, CalendarEvent, FakeExchange, Message

pytestmark = pytest.mark.unit

SUPPORT = "support@example.com"
MONDAY = "2026-12-14"


class _Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.headers = {"Content-Length": str(len(body))}

    def iter_content(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _event(subject, start, end, **kw):
    return CalendarEvent(subject=subject, start=f"{start}Z", end=f"{end}Z", **kw)


@pytest.fixture
def exchange(monkeypatch):
    _exchange_ews.forget_rejected_credentials()
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    server = FakeExchange()
    own = server.own
    own.add_event(_event("Board prep", f"{MONDAY}T08:00:00", f"{MONDAY}T09:30:00", location="Room 1",
                         required=[("Noa Cohen", "noa@example.com", "Accept"),
                                   ("Avi Ben", "avi@example.com", "Decline")],
                         optional=[("Lior", "lior@example.com", "Tentative")],
                         body="Agenda: budget\n\n\n\nand hiring", online_url="https://meet.example.com/x"))
    own.add_event(_event("Lunch", f"{MONDAY}T11:00:00", f"{MONDAY}T12:00:00", free_busy="Tentative",
                         my_response="Tentative", organizer=("Noa Cohen", "noa@example.com")))
    own.add_event(_event("Cancelled sync", f"{MONDAY}T13:00:00", f"{MONDAY}T13:30:00", cancelled=True,
                         free_busy="Free"))
    own.add_event(_event("Hold", f"{MONDAY}T14:00:00", f"{MONDAY}T15:00:00", free_busy="Free"))
    # Created in UTC+2: midnight to midnight of Wednesday there.
    own.add_event(_event("Company holiday", "2026-12-15T22:00:00", "2026-12-16T22:00:00", all_day=True,
                         free_busy="Free"))
    for week in range(3):
        own.add_event(_event("Weekly 1:1", f"2026-12-{15 + 7 * week}T07:00:00",
                             f"2026-12-{15 + 7 * week}T07:30:00", item_type="Occurrence"))
    own.add("Inbox", Message(subject="Not an event", sender_name="Noa", sender_email="noa@example.com",
                             received="2026-12-10T08:00:00Z"))
    support = server.add_shared(SUPPORT)
    support.add_event(_event("Support rota", f"{MONDAY}T06:00:00", f"{MONDAY}T07:00:00"))
    server.add_shared("private@example.com").add_event(_event("Secret", f"{MONDAY}T06:00:00",
                                                              f"{MONDAY}T07:00:00"))
    server.directory["noa@example.com"] = [(f"{MONDAY}T10:00:00Z", f"{MONDAY}T10:30:00Z", "Busy"),
                                           (f"{MONDAY}T15:00:00Z", f"{MONDAY}T16:00:00Z", "OOF")]
    server.directory["avi@example.com"] = [(f"{MONDAY}T12:00:00Z", f"{MONDAY}T13:00:00Z", "Free")]
    server.no_free_busy_access.add("ceo@example.com")

    def post(session, url, data=None, **kw):
        status, body = server.handle(data)
        return _Response(status, body)

    monkeypatch.setattr(requests.Session, "post", post)
    monkeypatch.setattr(_exchange_ews.time, "sleep", lambda seconds: None)
    return server


def _client(**overrides):
    params = {"ews_url": "https://mail.example.com", "username": "CORP\\dana", "password": "secret",
              "shared_mailboxes": SUPPORT}
    params.update(overrides)
    return ExchangeOnpremClient(**params)


def _call(c, tool, **args):
    r = c.call_tool(tool, args)
    assert r["success"], r
    return r["data"]


def _rows(c, **args):
    return _call(c, "list_calendar_events", **args)["events"]


# ------------------------------------------------------------------ listing

def test_events_are_listed_in_the_agents_zone_earliest_first(exchange):
    rows = _rows(_client(), after=MONDAY, before="2026-12-15", time_zone="Asia/Jerusalem")
    assert [r["subject"] for r in rows] == ["Board prep", "Lunch", "Hold"]
    board = rows[0]
    assert (board["start"], board["end"]) == ("2026-12-14T10:00:00+02:00", "2026-12-14T11:30:00+02:00")
    assert board["day"] == "Mon 2026-12-14" and board["location"] == "Room 1"
    assert board["link"].startswith("https://mail.example.com/owa/")
    assert rows[1]["show_as"] == "tentative" and rows[1]["my_response"] == "tentative"


def test_a_bare_date_window_is_whole_days_where_the_user_is(exchange):
    # 07:00 UTC Tuesday is 02:00 Tuesday in New York but 23:00 Monday in Los Angeles.
    ny = [r["subject"] for r in _rows(_client(), after="2026-12-15", before="2026-12-16",
                                      time_zone="America/New_York")]
    la = [r["subject"] for r in _rows(_client(), after="2026-12-14", before="2026-12-15",
                                      time_zone="Pacific/Honolulu")]
    assert "Weekly 1:1" in ny
    assert "Weekly 1:1" in la  # 21:00 Monday in Honolulu


def test_all_day_events_keep_their_dates_and_cancelled_ones_are_opt_in(exchange):
    c = _client()
    rows = _rows(c, after=MONDAY, before="2026-12-21", time_zone="Asia/Jerusalem")
    holiday = next(r for r in rows if r["subject"] == "Company holiday")
    assert (holiday["all_day"], holiday["start"], holiday["end"]) == (True, "2026-12-16", "2026-12-17")
    assert "Cancelled sync" not in [r["subject"] for r in rows]
    assert [r["subject"] for r in rows].count("Weekly 1:1") == 1
    with_cancelled = _rows(c, after=MONDAY, before="2026-12-21", include_cancelled=True)
    assert "Cancelled sync" in [r["subject"] for r in with_cancelled]


def test_a_cut_listing_says_so(exchange):
    data = _call(_client(), "list_calendar_events", after=MONDAY, before="2027-01-10", max_results=3)
    assert len(data["events"]) == 3 and data["truncated"] is True
    assert "NOT COMPLETE" in data["note"]


def test_query_matches_subject_location_and_people(exchange):
    c = _client()
    assert [r["subject"] for r in _rows(c, after=MONDAY, before="2026-12-15", query="room")] == ["Board prep"]
    assert [r["subject"] for r in _rows(c, after=MONDAY, before="2026-12-15", query="noa")] == ["Board prep", "Lunch"]


def test_a_shared_mailbox_on_the_connection_can_be_read(exchange):
    rows = _rows(_client(), mailbox=SUPPORT, after=MONDAY, before="2026-12-15")
    assert [r["subject"] for r in rows] == ["Support rota"]


def test_a_mailbox_not_on_the_connection_is_refused_before_anything_is_sent(exchange):
    c = _client()
    sent_before = len(exchange.operations)
    r = c.call_tool("list_calendar_events", {"mailbox": "private@example.com"})
    assert r["success"] is False and "not a mailbox on this connection" in r["error"], r
    assert SUPPORT in r["error"]
    assert len(exchange.operations) == sent_before


def test_a_server_without_the_newer_properties_still_lists(exchange):
    exchange.reject_listing_extras = True
    rows = _rows(_client(), after=MONDAY, before="2026-12-15")
    assert [r["subject"] for r in rows] == ["Board prep", "Lunch", "Hold"]


# ------------------------------------------------------------------ reading

def test_reading_an_event_lists_every_attendee_and_the_cleaned_description(exchange):
    c = _client()
    eid = _rows(c, after=MONDAY, before="2026-12-15")[0]["id"]
    data = _call(c, "read_calendar_event", event_id=eid, time_zone="Europe/London")
    assert {(a["address"], a["type"], a["response"]) for a in data["attendees"]} == {
        ("noa@example.com", "required", "accepted"), ("avi@example.com", "required", "declined"),
        ("lior@example.com", "optional", "tentative")}
    assert data["responses"] == {"accepted": 1, "declined": 1, "tentative": 1}
    assert data["description"] == "Agenda: budget\n\nand hiring"
    assert data["online_meeting_url"] == "https://meet.example.com/x"
    assert data["start"] == "2026-12-14T08:00:00+00:00"


def test_an_email_id_is_not_read_as_an_event(exchange):
    c = _client()
    message_id = c.list_messages()["items"][0]["id"]
    r = c.call_tool("read_calendar_event", {"event_id": message_id})
    assert r["success"] is False and "not a calendar event" in r["error"], r


# --------------------------------------------------------------- free time

def test_free_times_skip_busy_tentative_and_away_but_not_free(exchange):
    """09:00-17:00 UTC Monday. Mine: Board prep 08:00-09:30 busy, Lunch 11-12
    tentative, Hold 14-15 free. Noa: busy 10:00-10:30, away 15-16.
    Avi: free 12-13 (does not block)."""
    data = _call(_client(), "find_meeting_times", attendees=["noa@example.com", "avi@example.com"],
                 after=f"{MONDAY}T00:00", before="2026-12-15", time_zone="UTC")
    got = [(s["start"][11:16], s["end"][11:16]) for s in data["slots"]]
    assert got == [("09:30", "10:00"), ("10:30", "11:00"), ("12:00", "15:00"), ("16:00", "17:00")]
    assert [a.get("busy_blocks") for a in data["attendees"]] == [2, 2, 0]
    assert "NOT CHECKED" not in data["note"]


def test_free_times_follow_the_agents_daily_hours_and_zone(exchange):
    data = _call(_client(), "find_meeting_times", attendees=["noa@example.com"], after=MONDAY,
                 before="2026-12-15", time_zone="Asia/Jerusalem", day_start="12:00", day_end="14:00",
                 duration_minutes=30)
    # 12:00-14:00 Jerusalem is 10:00-12:00 UTC: Noa busy until 10:30, my Lunch from 11:00.
    assert [(s["start"], s["end"]) for s in data["slots"]] == [
        ("2026-12-14T12:30:00+02:00", "2026-12-14T13:00:00+02:00")]


def test_attendees_whose_free_busy_cannot_be_read_are_named(exchange):
    data = _call(_client(), "find_meeting_times", attendees=["ceo@example.com", "ghost@example.com"],
                 after=MONDAY, before="2026-12-15")
    assert "NOT CHECKED: ceo@example.com, ghost@example.com" in data["note"]
    errors = {a["attendee"]: a["error"] for a in data["attendees"] if "error" in a}
    assert set(errors) == {"ceo@example.com", "ghost@example.com"}
    assert data["slots"], "the readable schedules still give free times"


def test_a_shared_mailbox_can_be_the_user_for_scheduling(exchange):
    data = _call(_client(), "find_meeting_times", mailbox=SUPPORT, attendees=[SUPPORT],
                 after=MONDAY, before="2026-12-15", time_zone="UTC", day_start="06:00", day_end="08:00")
    assert [(s["start"][11:16], s["end"][11:16]) for s in data["slots"]] == [("07:00", "08:00")]
    assert [a["attendee"] for a in data["attendees"]] == ["you"]


# --------------------------------------------------------- safety & defaults

def test_only_read_operations_are_ever_sent(exchange):
    c = _client()
    rows = _rows(c, after=MONDAY, before="2026-12-21")
    _call(c, "read_calendar_event", event_id=rows[0]["id"])
    _call(c, "find_meeting_times", attendees=["noa@example.com"], after=MONDAY, before="2026-12-15")
    assert {"FindItem", "GetItem", "GetUserAvailability"} <= set(exchange.operations)
    assert set(exchange.operations) <= READ_OPERATIONS


def test_the_calendar_tools_are_read_only_and_off_by_default():
    actions = actions_for_type("exchange_onprem")
    assert {a.name for a in actions} == {"list_calendar_events", "read_calendar_event", "find_meeting_times"}
    assert all(a.effect == EFFECT_READ and a.defaults()[0] is False for a in actions)
    assert all(a.required_scopes == () for a in actions)
    assert ExchangeOnpremClient.actions == actions
