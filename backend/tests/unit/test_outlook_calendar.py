"""Outlook calendar tools against a fake Microsoft 365 calendar.

The Graph boundary is faked (``tests/mocks/fake_outlook_calendar.py``: it
answers in the mailbox's Pacific zone unless asked for UTC, expands series,
pages, and enforces delegated scopes); the client runs for real.

Contracts:

- times come back in the time zone the agent asked for, whatever zone the
  mailbox is in;
- recurring meetings arrive one row per occurrence, cancelled ones only on
  request, and a listing cut short says so;
- free time is what nobody checked is busy, tentative or away in; someone
  whose schedule cannot be read is named, never silently treated as free;
- each write sends exactly the Graph call it names, once, and the organizer /
  attendee rules are enforced before anything is sent;
- a token without the calendar permission is refused before anything is sent;
- every calendar tool is off by default, and cancelling is destructive.
"""
from datetime import timedelta

import httpx
import pytest

from app.data_sources.clients.connector_actions import (
    EFFECT_DESTRUCTIVE, EFFECT_EXTERNAL, EFFECT_READ,
)
from app.data_sources.clients.graph_mail_client import GraphMailClient
from app.data_sources.clients.outlook_calendar import OUTLOOK_CALENDAR_ACTIONS
from tests.mocks.fake_microsoft365 import FakeM365, make_token
from tests.mocks.fake_outlook_calendar import FakeCalendar

pytestmark = pytest.mark.unit

READ = ["Mail.Read", "Calendars.Read"]
WRITE = ["Mail.Read", "Calendars.ReadWrite"]


@pytest.fixture
def fake():
    m365 = FakeM365()
    m365.calendar = FakeCalendar(m365._need)
    return m365


@pytest.fixture
def day(fake):
    """Midnight UTC of the scenario's first day (tomorrow)."""
    return fake.calendar.now.replace(hour=0, minute=0) + timedelta(days=1)


def _client(fake, scopes):
    c = GraphMailClient(access_token=make_token(scopes))
    c._user_token_provided = True
    c._http = httpx.Client(transport=httpx.MockTransport(fake))
    return c


def _call(c, tool, **args):
    r = c.call_tool(tool, args)
    assert r["success"], r
    return r["data"]


def _iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _event(fake, subject):
    return next(e for e in fake.calendar.events if e["subject"] == subject)


# ------------------------------------------------------------------- reading

def test_events_come_back_in_the_requested_zone_not_the_mailboxs(fake, day):
    c = _client(fake, READ)
    data = _call(c, "list_calendar_events", after=_iso(day), before=_iso(day + timedelta(days=1)),
                 time_zone="Asia/Tokyo")
    planning = next(e for e in data["events"] if e["subject"] == "Quarterly planning")
    # 16:00 UTC is 01:00 the next day in Tokyo: the weekday label follows the zone.
    tokyo = day + timedelta(hours=16 + 9)
    assert planning["start"] == tokyo.strftime("%Y-%m-%dT%H:%M:%S") + "+09:00"
    assert planning["day"] == tokyo.strftime("%a %Y-%m-%d")
    assert data["window"]["time_zone"] == "Asia/Tokyo"


def test_a_listing_is_ordered_expands_series_and_hides_cancelled_events(fake, day):
    c = _client(fake, READ)
    data = _call(c, "list_calendar_events", after=_iso(day), before=_iso(day + timedelta(days=30)))
    subjects = [e["subject"] for e in data["events"]]
    starts = [e["start"] for e in data["events"]]
    assert starts == sorted(starts)
    assert subjects.count("Weekly 1:1") == 4
    assert "Cancelled sync" not in subjects
    assert "Sprint review" not in subjects  # another calendar, not asked for
    assert "Last week retro" not in subjects  # before the window

    with_cancelled = _call(c, "list_calendar_events", after=_iso(day), before=_iso(day + timedelta(days=30)),
                           include_cancelled=True)
    assert "Cancelled sync" in [e["subject"] for e in with_cancelled["events"]]


def test_all_day_events_are_listed_as_dates(fake, day):
    c = _client(fake, READ)
    data = _call(c, "list_calendar_events", after=_iso(day), before=_iso(day + timedelta(days=7)),
                 time_zone="America/New_York")
    holiday = next(e for e in data["events"] if e["subject"] == "Company holiday")
    first = (day + timedelta(days=3)).date()
    assert holiday["all_day"] is True
    assert (holiday["start"], holiday["end"]) == (first.isoformat(), (first + timedelta(days=1)).isoformat())


def test_another_calendar_is_picked_by_name_and_an_unknown_one_lists_the_choices(fake, day):
    c = _client(fake, READ)
    data = _call(c, "list_calendar_events", calendar="team planning", after=_iso(day),
                 before=_iso(day + timedelta(days=7)))
    assert [e["subject"] for e in data["events"]] == ["Sprint review"]

    r = c.call_tool("list_calendar_events", {"calendar": "Holidays"})
    assert r["success"] is False
    assert "Calendar" in r["error"] and "Team Planning" in r["error"], r


def test_query_keeps_only_events_matching_every_word(fake, day):
    c = _client(fake, READ)
    data = _call(c, "list_calendar_events", after=_iso(day), before=_iso(day + timedelta(days=7)),
                 query="omer vendor")
    assert [e["subject"] for e in data["events"]] == ["Vendor call"]


def test_a_long_listing_follows_pages_and_says_when_it_is_cut(fake, day):
    for n in range(230):
        fake.calendar.add(f"Slot {n}", day + timedelta(days=40, minutes=5 * n), 5)
    c = _client(fake, READ)
    window = {"after": _iso(day + timedelta(days=40)), "before": _iso(day + timedelta(days=41))}
    data = _call(c, "list_calendar_events", **window, max_results=150)
    assert len(data["events"]) == 150 and data["truncated"] is True
    assert "NOT COMPLETE" in data["note"]
    assert [e["subject"] for e in data["events"]] == [f"Slot {n}" for n in range(150)]
    assert sum("calendarView" in r for r in fake.calendar.requests) >= 2

    full = _call(c, "list_calendar_events", **window, max_results=200)
    assert len(full["events"]) == 200 and full["truncated"] is True


def test_reading_an_event_returns_every_attendee_and_their_answer(fake):
    c = _client(fake, READ)
    ev = _event(fake, "Quarterly planning")
    data = _call(c, "read_calendar_event", event_id=ev["id"])
    assert {a["address"]: a["response"] for a in data["attendees"]} == {
        "omer@contoso.test": "accepted", "lee@contoso.test": "tentative", "ava@partner.test": "declined"}
    assert data["responses"] == {"accepted": 1, "tentative": 1, "declined": 1}
    assert data["you_are_organizer"] is True
    assert "Q4 targets" in data["description"] and "<p>" not in data["description"]
    assert data["online_meeting_url"].startswith("https://teams.microsoft.com/")


def test_an_unknown_event_id_is_a_clear_error(fake):
    c = _client(fake, READ)
    r = c.call_tool("read_calendar_event", {"event_id": "AAMk-gone"})
    assert r["success"] is False and "no longer exists" in r["error"], r


# -------------------------------------------------------------- free time

def test_free_times_skip_busy_tentative_and_away_but_not_free(fake, day):
    """Window 14:00-20:00 UTC on the scenario day:
    me: Quarterly planning 16:00-17:30, Vendor call 19:00-19:30 (both busy);
    Omer: busy 15:00-16:30; Lee: tentative 17:00-18:00, free 18:00-19:00."""
    c = _client(fake, READ)
    data = _call(c, "find_meeting_times", attendees=["omer@contoso.test", "lee@contoso.test"],
                 after=_iso(day), before=_iso(day + timedelta(days=1)), time_zone="UTC",
                 day_start="14:00", day_end="20:00", include_weekends=True, duration_minutes=30)
    got = [(s["start"][11:16], s["end"][11:16]) for s in data["slots"]]
    assert got == [("14:00", "15:00"), ("18:00", "19:00"), ("19:30", "20:00")]
    assert "NOT CHECKED" not in data["note"]


def test_a_longer_meeting_drops_the_short_gaps(fake, day):
    c = _client(fake, READ)
    data = _call(c, "find_meeting_times", attendees=["omer@contoso.test", "lee@contoso.test"],
                 after=_iso(day), before=_iso(day + timedelta(days=1)), time_zone="UTC",
                 day_start="14:00", day_end="20:00", include_weekends=True, duration_minutes=45)
    assert [(s["start"][11:16], s["end"][11:16]) for s in data["slots"]] == [("14:00", "15:00"), ("18:00", "19:00")]


def test_someone_whose_schedule_cannot_be_read_is_named(fake, day):
    c = _client(fake, READ)
    data = _call(c, "find_meeting_times", attendees=["omer@contoso.test", "nobody@contoso.test"],
                 after=_iso(day), before=_iso(day + timedelta(days=1)), include_weekends=True)
    assert "NOT CHECKED: nobody@contoso.test" in data["note"]
    row = next(a for a in data["attendees"] if a["attendee"] == "nobody@contoso.test")
    assert "error" in row
    sent = next(r for r in fake.calendar.requests if r.endswith("getSchedule"))
    assert sent == "POST /me/calendar/getSchedule"


@pytest.mark.parametrize("args, message", [
    ({"attendees": ["not-an-address"]}, "not an email address"),
    ({"day_start": "18:00", "day_end": "09:00"}, "day_start must be earlier"),
    ({"after": "2026-01-01", "before": "2026-03-01"}, "at most 31 days"),
    ({"time_zone": "Mars/Olympus"}, "Unknown time zone"),
])
def test_bad_scheduling_arguments_are_refused_before_asking_graph(fake, args, message):
    c = _client(fake, READ)
    r = c.call_tool("find_meeting_times", args)
    assert r["success"] is False and message in r["error"], r
    assert not any("getSchedule" in x for x in fake.calendar.requests)


# --------------------------------------------------------------- writing

def test_create_reads_times_in_the_given_zone_and_invites_attendees(fake):
    c = _client(fake, WRITE)
    data = _call(c, "create_calendar_event", subject="Budget review", start="2027-07-01T10:00",
                 duration_minutes=45, time_zone="Europe/London", attendees=["omer@contoso.test"],
                 optional_attendees=["lee@contoso.test"], online_meeting=True, body="Bring numbers")
    (write,) = fake.calendar.writes
    assert write["op"] == "create" and write["attendees"] == ["omer@contoso.test", "lee@contoso.test"]
    ev = _event(fake, "Budget review")
    assert (_iso(ev["_start"]), _iso(ev["_end"])) == ("2027-07-01T09:00:00Z", "2027-07-01T09:45:00Z")
    assert [a["type"] for a in ev["attendees"]] == ["required", "optional"]
    assert write["body"]["isOnlineMeeting"] is True
    # Answered in the agent's zone (BST in July), not the mailbox's Pacific time.
    assert data["start"] == "2027-07-01T10:00:00+01:00" and data["invitations_sent"] is True


def test_create_on_another_calendar_and_as_an_all_day_event(fake):
    c = _client(fake, WRITE)
    _call(c, "create_calendar_event", subject="Offsite", start="2027-03-10", end="2027-03-12",
          all_day=True, calendar="Team Planning", time_zone="Asia/Jerusalem")
    (write,) = fake.calendar.writes
    assert write["calendar"] == "cal-team+/B=="
    assert write["body"]["isAllDay"] is True
    assert (write["start"]["dateTime"], write["end"]["dateTime"]) == ("2027-03-10T00:00:00", "2027-03-12T00:00:00")
    assert write["start"]["timeZone"] == "Asia/Jerusalem"


def test_moving_an_event_keeps_its_length(fake, day):
    c = _client(fake, WRITE)
    ev = _event(fake, "Quarterly planning")
    _call(c, "update_calendar_event", event_id=ev["id"], start=_iso(day + timedelta(days=1, hours=9)))
    (write,) = fake.calendar.writes
    assert write["op"] == "update" and set(write["changes"]) == {"start", "end"}
    assert ev["_end"] - ev["_start"] == timedelta(minutes=90)
    assert ev["_start"] == day + timedelta(days=1, hours=9)


def test_attendees_are_added_and_removed_without_dropping_the_others(fake):
    c = _client(fake, WRITE)
    ev = _event(fake, "Quarterly planning")
    _call(c, "update_calendar_event", event_id=ev["id"], add_attendees=["kim@contoso.test"],
          remove_attendees=["ava@partner.test"])
    sent = [a["emailAddress"]["address"] for a in fake.calendar.writes[0]["changes"]["attendees"]]
    assert sent == ["omer@contoso.test", "lee@contoso.test", "kim@contoso.test"]

    r = c.call_tool("update_calendar_event", {"event_id": ev["id"], "remove_attendees": ["zed@contoso.test"]})
    assert r["success"] is False and "Not invited" in r["error"], r
    assert len(fake.calendar.writes) == 1


def test_only_the_organizer_changes_or_cancels_a_meeting(fake):
    c = _client(fake, WRITE)
    theirs = _event(fake, "Vendor call")
    r = c.call_tool("update_calendar_event", {"event_id": theirs["id"], "subject": "Mine now"})
    assert r["success"] is False and "Only the organizer" in r["error"], r
    r = c.call_tool("cancel_calendar_event", {"event_id": theirs["id"]})
    assert r["success"] is False and "decline" in r["error"], r
    assert fake.calendar.writes == []


def test_answering_an_invitation_notifies_the_organizer_once(fake):
    c = _client(fake, WRITE)
    theirs = _event(fake, "Vendor call")
    data = _call(c, "respond_to_calendar_event", event_id=theirs["id"], response="tentative",
                 comment="Might run late")
    assert fake.calendar.writes == [{"op": "tentativelyAccept", "id": theirs["id"],
                                     "comment": "Might run late", "sendResponse": True}]
    assert data["response"] == "tentative" and data["organizer_notified"] is True


def test_the_organizer_has_no_invitation_to_answer(fake):
    c = _client(fake, WRITE)
    mine = _event(fake, "Quarterly planning")
    r = c.call_tool("respond_to_calendar_event", {"event_id": mine["id"], "response": "accept"})
    assert r["success"] is False and "organizes" in r["error"], r
    r = c.call_tool("respond_to_calendar_event", {"event_id": mine["id"], "response": "maybe"})
    assert r["success"] is False and "accept, tentative or decline" in r["error"], r
    assert fake.calendar.writes == []


def test_cancel_notifies_attendees_or_deletes_a_private_event(fake):
    c = _client(fake, WRITE)
    meeting, focus = _event(fake, "Quarterly planning"), _event(fake, "Focus time")
    a = _call(c, "cancel_calendar_event", event_id=meeting["id"], comment="Moved to next quarter")
    b = _call(c, "cancel_calendar_event", event_id=focus["id"])
    assert fake.calendar.writes == [
        {"op": "cancel", "id": meeting["id"], "comment": "Moved to next quarter"},
        {"op": "delete", "id": focus["id"]},
    ]
    assert a["attendees_notified"] == ["omer@contoso.test", "lee@contoso.test", "ava@partner.test"]
    assert b["attendees_notified"] == []


def test_ids_with_reserved_characters_reach_the_right_event(fake):
    c = _client(fake, WRITE)
    ev = _event(fake, "Focus time")
    assert "/" in ev["id"] and "+" in ev["id"]
    _call(c, "update_calendar_event", event_id=ev["id"], subject="Deep work")
    assert ev["subject"] == "Deep work"


# ------------------------------------------------------- scopes & defaults

@pytest.mark.parametrize("tool, args, granted, missing", [
    ("list_calendar_events", {}, ["Mail.Read"], "Calendars.Read"),
    ("find_meeting_times", {}, ["Mail.Read", "Mail.ReadWrite"], "Calendars.Read"),
    ("create_calendar_event", {"subject": "x", "start": "2027-01-04T10:00"}, ["Calendars.Read"], "Calendars.ReadWrite"),
    ("cancel_calendar_event", {"event_id": "any"}, ["Calendars.Read"], "Calendars.ReadWrite"),
])
def test_a_token_without_the_calendar_permission_is_refused_before_anything_is_sent(fake, tool, args, granted, missing):
    c = _client(fake, granted)
    r = c.call_tool(tool, args)
    assert r["success"] is False and missing in r["error"], r
    assert fake.calendar.requests == []


def test_read_write_permission_also_serves_the_read_tools(fake, day):
    c = _client(fake, ["Calendars.ReadWrite"])
    assert _call(c, "list_calendar_events", after=_iso(day), before=_iso(day + timedelta(days=1)))["events"]


def test_calendar_tools_are_off_by_default_with_effects_that_match_what_they_do():
    actions = {a.name: a for a in OUTLOOK_CALENDAR_ACTIONS}
    assert set(actions) == {"list_calendar_events", "read_calendar_event", "find_meeting_times",
                            "create_calendar_event", "update_calendar_event",
                            "respond_to_calendar_event", "cancel_calendar_event"}
    assert all(a.defaults()[0] is False for a in actions.values())
    assert actions["cancel_calendar_event"].defaults() == (False, "deny")
    effects = {name: a.effect for name, a in actions.items()}
    assert effects == {
        "list_calendar_events": EFFECT_READ, "read_calendar_event": EFFECT_READ,
        "find_meeting_times": EFFECT_READ, "create_calendar_event": EFFECT_EXTERNAL,
        "update_calendar_event": EFFECT_EXTERNAL, "respond_to_calendar_event": EFFECT_EXTERNAL,
        "cancel_calendar_event": EFFECT_DESTRUCTIVE,
    }
    assert all(a.keep_copy is False for a in actions.values() if a.effect == EFFECT_READ)
    names = [a.name for a in GraphMailClient.actions]
    assert len(names) == len(set(names)) and set(actions) <= set(names)
