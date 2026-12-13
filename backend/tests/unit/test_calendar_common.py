"""Time handling and free-slot search shared by the Outlook and Exchange calendar tools.

These are the rules both connectors' answers depend on: what a time the agent
writes means, which calendar date an all-day boundary stands for, and when a
stretch of time is free. Each test pins a case that is easy to get wrong
(daylight-saving changes, zones east of UTC, back-to-back meetings).
"""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.data_sources.clients import calendar_common as cal
from app.data_sources.clients.connector_actions import ActionError

pytestmark = pytest.mark.unit

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
JLM = ZoneInfo("Asia/Jerusalem")


def at(text, zone=UTC):
    return datetime.fromisoformat(text).replace(tzinfo=zone).astimezone(UTC)


# ------------------------------------------------------------------- zones

@pytest.mark.parametrize("name", [None, "", "utc", "Z", "GMT"])
def test_no_zone_or_a_utc_spelling_means_utc(name):
    assert cal.zone_name(cal.resolve_zone(name)) == "UTC"


def test_an_unknown_zone_is_refused_with_examples():
    with pytest.raises(ActionError, match="IANA name"):
        cal.resolve_zone("Eastern Standard Time")


# ------------------------------------------------------------------- times

def test_a_time_without_offset_is_read_in_the_users_zone_across_dst():
    # New York: EST (-5) in January, EDT (-4) in July.
    assert cal.parse_moment("2027-01-15T09:00", NY, "start") == at("2027-01-15T14:00")
    assert cal.parse_moment("2027-07-15T09:00", NY, "start") == at("2027-07-15T13:00")


def test_a_bare_date_is_midnight_where_the_user_is():
    assert cal.parse_moment("2026-12-14", JLM, "after") == at("2026-12-13T22:00")


def test_an_explicit_offset_wins_over_the_zone():
    assert cal.parse_moment("2026-12-14T09:00:00+05:30", NY, "start") == at("2026-12-14T03:30")
    assert cal.parse_moment("2026-12-14T09:00:00Z", NY, "start") == at("2026-12-14T09:00")


def test_microsofts_seven_digit_fractions_are_read():
    assert cal.server_time({"dateTime": "2026-12-14T09:00:00.0000000", "timeZone": "UTC"}) == at("2026-12-14T09:00")


def test_a_server_time_in_a_named_zone_is_converted_and_a_windows_name_is_not_guessed():
    assert cal.server_time({"dateTime": "2026-12-14T09:00:00", "timeZone": "Asia/Jerusalem"}) == at("2026-12-14T07:00")
    assert cal.server_time({"dateTime": "2026-12-14T09:00:00", "timeZone": "Pacific Standard Time"}) is None


def test_an_unreadable_time_is_a_clear_error():
    with pytest.raises(ActionError, match="ISO-8601"):
        cal.parse_moment("next tuesday", UTC, "after")


@pytest.mark.parametrize("boundary, expected", [
    ("2026-12-15T22:00:00", "2026-12-16"),  # midnight in UTC+2
    ("2026-12-16T00:00:00", "2026-12-16"),  # midnight in UTC
    ("2026-12-16T05:00:00", "2026-12-16"),  # midnight in UTC-5
    ("2026-12-15T12:00:00", "2026-12-16"),  # midnight in UTC+12
    ("2026-12-16T11:00:00", "2026-12-16"),  # midnight in UTC-11
])
def test_an_all_day_boundary_is_the_date_it_was_midnight_on(boundary, expected):
    assert cal.all_day_date(at(boundary)) == expected


def test_the_weekday_label_follows_the_users_zone():
    moment = at("2026-12-14T23:30")  # Monday in UTC
    assert cal.day_label(moment, UTC) == "Mon 2026-12-14"
    assert cal.day_label(moment, JLM) == "Tue 2026-12-15"
    assert cal.iso_local(moment, JLM) == "2026-12-15T01:30:00+02:00"


# ------------------------------------------------------------------ window

NOW = at("2026-12-14T15:20")


def test_the_default_window_starts_today_where_the_user_is():
    start, end = cal.window(None, None, JLM, now=NOW)
    assert (start, end - start) == (at("2026-12-13T22:00"), timedelta(days=cal.DEFAULT_WINDOW_DAYS))


def test_a_scheduling_window_starts_now_and_an_end_alone_counts_back():
    assert cal.window(None, None, UTC, now=NOW, default_start="now")[0] == NOW
    start, end = cal.window(None, "2026-12-20", UTC, now=NOW)
    assert (start, end) == (at("2026-12-13T00:00"), at("2026-12-20T00:00"))


def test_a_window_must_be_forward_and_bounded():
    with pytest.raises(ActionError, match="earlier than"):
        cal.window("2026-12-20", "2026-12-10", UTC, now=NOW)
    with pytest.raises(ActionError, match="at most 92 days"):
        cal.window("2026-01-01", "2026-12-31", UTC, now=NOW)


@pytest.mark.parametrize("value, expected", [(None, 50), ("", 50), (0, 1), (10, 10), (10_000, 200), ("7", 7)])
def test_counts_are_clamped(value, expected):
    assert cal.clamp(value, 50, 1, 200, "max_results") == expected


def test_a_non_number_count_is_refused():
    with pytest.raises(ActionError, match="whole number"):
        cal.clamp("lots", 50, 1, 200, "max_results")


# -------------------------------------------------------------- attendees

def test_attendees_accept_lists_or_text_and_drop_duplicates():
    assert cal.parse_attendees("a@x.test, <B@x.test>; a@x.test") == ["a@x.test", "B@x.test"]
    assert cal.parse_attendees(["a@x.test", "A@X.TEST"]) == ["a@x.test"]
    with pytest.raises(ActionError, match="not an email address"):
        cal.parse_attendees(["Dana Levi"])
    with pytest.raises(ActionError, match="At most"):
        cal.parse_attendees([f"p{n}@x.test" for n in range(cal.MAX_SCHEDULE_ATTENDEES + 1)])


# --------------------------------------------------------------- free time

def slots(busy, start, end, *, zone=UTC, minutes=30, hours=("09:00", "17:00"), weekends=False, limit=50):
    got, more = cal.free_slots(
        [(at(a, zone), at(b, zone)) for a, b in busy], at(start, zone), at(end, zone), zone=zone,
        minutes=minutes, day_start=time.fromisoformat(hours[0]), day_end=time.fromisoformat(hours[1]),
        weekends=weekends, limit=limit)
    return [(a.astimezone(zone).strftime("%a %H:%M"), b.astimezone(zone).strftime("%H:%M")) for a, b in got], more


def test_overlapping_and_touching_meetings_leave_no_gap():
    assert cal.merge([(at("2026-12-14T10:00"), at("2026-12-14T11:00")),
                      (at("2026-12-14T11:00"), at("2026-12-14T12:00")),
                      (at("2026-12-14T10:30"), at("2026-12-14T10:45"))]) == [
        (at("2026-12-14T10:00"), at("2026-12-14T12:00"))]
    got, _ = slots([("2026-12-14T09:00", "2026-12-14T11:00"), ("2026-12-14T11:00", "2026-12-14T17:00")],
                   "2026-12-14T00:00", "2026-12-15T00:00")
    assert got == []


def test_gaps_shorter_than_the_meeting_are_skipped():
    busy = [("2026-12-14T09:00", "2026-12-14T10:00"), ("2026-12-14T10:20", "2026-12-14T16:00")]
    assert slots(busy, "2026-12-14T00:00", "2026-12-15T00:00")[0] == [("Mon 16:00", "17:00")]
    assert slots(busy, "2026-12-14T00:00", "2026-12-15T00:00", minutes=15)[0] == [
        ("Mon 10:00", "10:20"), ("Mon 16:00", "17:00")]


def test_a_slot_starts_on_a_quarter_hour():
    got, _ = slots([("2026-12-14T09:00", "2026-12-14T10:07")], "2026-12-14T00:00", "2026-12-14T12:00")
    assert got == [("Mon 10:15", "12:00")]
    got, _ = slots([], "2026-12-14T09:50", "2026-12-14T11:00")
    assert got == [("Mon 10:00", "11:00")]


def test_weekends_are_skipped_unless_asked():
    # Fri 2026-12-18 to Mon 2026-12-21, no meetings.
    weekdays, _ = slots([], "2026-12-18T00:00", "2026-12-22T00:00")
    every_day, _ = slots([], "2026-12-18T00:00", "2026-12-22T00:00", weekends=True)
    assert [d for d, _ in weekdays] == ["Fri 09:00", "Mon 09:00"]
    assert [d for d, _ in every_day] == ["Fri 09:00", "Sat 09:00", "Sun 09:00", "Mon 09:00"]


def test_working_hours_are_wall_clock_on_both_sides_of_a_dst_change():
    # New York leaves DST on Sun 2026-11-01: 09:00 is 13:00 UTC before, 14:00 UTC after.
    got, _ = cal.free_slots([], at("2026-10-30T00:00", NY), at("2026-11-03T00:00", NY), zone=NY, minutes=30,
                            day_start=time(9), day_end=time(17), weekends=False, limit=10)
    assert [a.strftime("%Y-%m-%d %H:%M") for a, _ in got] == ["2026-10-30 13:00", "2026-11-02 14:00"]


def test_the_limit_cuts_the_list_and_says_so():
    got, more = slots([], "2026-12-14T00:00", "2026-12-19T00:00", limit=3)
    assert len(got) == 3 and more is True
    got, more = slots([], "2026-12-14T00:00", "2026-12-19T00:00", limit=5)
    assert len(got) == 5 and more is False


def test_an_unreadable_schedule_is_named_and_does_not_block_time():
    search = cal.MeetingSearch.from_args(after="2026-12-14", before="2026-12-15", now=NOW)
    out = search.result([cal.Schedule(who="me", is_you=True,
                                      busy=[(at("2026-12-14T09:00"), at("2026-12-14T16:00"))]),
                         cal.Schedule(who="lee@x.test", error="no access")])
    assert [(s["start"], s["end"]) for s in out["slots"]] == [("2026-12-14T16:00:00+00:00", "2026-12-14T17:00:00+00:00")]
    assert out["attendees"] == [{"attendee": "you", "busy_blocks": 1}, {"attendee": "lee@x.test", "error": "no access"}]
    assert "NOT CHECKED: lee@x.test" in out["note"]


@pytest.mark.parametrize("args, message", [
    ({"day_start": "9am"}, "time of day"),
    ({"day_start": "17:00", "day_end": "09:00"}, "earlier than day_end"),
    ({"after": "2026-12-01", "before": "2027-02-01"}, "at most 31 days"),
])
def test_bad_search_arguments_are_refused(args, message):
    with pytest.raises(ActionError, match=message):
        cal.MeetingSearch.from_args(now=NOW, **args)


def test_listing_drops_cancelled_events_unless_asked_and_marks_a_cut_list():
    events = [cal.RawEvent(id=str(n), subject=f"E{n}", start=at(f"2026-12-14T0{n}:00"),
                           end=at(f"2026-12-14T0{n}:30"), cancelled=(n == 2)) for n in range(1, 5)]
    out = cal.listing(events, UTC, at("2026-12-14T00:00"), at("2026-12-15T00:00"), where="the calendar",
                      include_cancelled=False, limit=2, truncated_by_server=False)
    assert [e["subject"] for e in out["events"]] == ["E1", "E3"]
    assert out["truncated"] is True and "NOT COMPLETE" in out["note"]
