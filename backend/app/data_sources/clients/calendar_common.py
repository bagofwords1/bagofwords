"""Calendar tools shared by the Outlook (Microsoft Graph) and Exchange Server
(EWS) connectors.

The two connectors reach different servers but give the agent the same
calendar vocabulary, so the planner learns one set of tools:

  list_calendar_events  -> events overlapping a time window, earliest first,
                           recurring series expanded into their occurrences
  read_calendar_event   -> one event in full: attendees and their answers,
                           location, online-meeting link, description
  find_meeting_times    -> times inside working hours when the user and every
                           attendee are free, from their free/busy schedules

Outlook adds writes (create, update, respond, cancel); Exchange Server stays
read-only. Each is a :class:`ConnectorAction`, so it is a tool row on the
connection, off until a connection admin turns it on, and every call passes
the agent's tool policy.

What lives here is server-independent: parsing the agent's time arguments,
time zones, the event row the agent sees, and the free-slot search. Each
client turns its server's events into a :class:`RawEvent` and hands it over.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.data_sources.clients.connector_actions import (
    EFFECT_READ,
    ActionError,
    ConnectorAction,
)

DEFAULT_WINDOW_DAYS = 7
MAX_WINDOW_DAYS = 92
DEFAULT_MAX_EVENTS = 50
MAX_EVENTS = 200
MAX_BODY_CHARS = 20_000
MAX_ATTENDEES_LISTED = 50

DEFAULT_MEETING_MINUTES = 30
MAX_SCHEDULE_DAYS = 31
MAX_SCHEDULE_ATTENDEES = 20
DEFAULT_SLOTS = 10
MAX_SLOTS = 50
DEFAULT_DAY_START = "09:00"
DEFAULT_DAY_END = "17:00"
#: Slot starts are rounded up to this many minutes past the hour.
SLOT_STEP_MINUTES = 15

#: Free/busy states that make a person unavailable. Tentative holds count: a
#: meeting proposed over a tentative hold is likely to clash.
BUSY_STATES = frozenset({"busy", "tentative", "out_of_office"})


# ------------------------------------------------------------------- zones


def resolve_zone(name: Optional[str]) -> ZoneInfo:
    """An IANA zone from the agent's argument; UTC when none was given."""
    text = str(name or "").strip()
    if not text or text.upper() in ("UTC", "Z", "GMT"):
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ActionError(
            f"Unknown time zone {text!r}. Use an IANA name such as Europe/London, "
            "America/New_York or Asia/Jerusalem."
        ) from exc


def zone_name(zone: ZoneInfo) -> str:
    return getattr(zone, "key", None) or "UTC"


# ------------------------------------------------------------------- times

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_moment(value: Any, zone: ZoneInfo, name: str) -> Optional[datetime]:
    """An aware UTC datetime from an ISO-8601 date or date-time.

    A time without an offset is read in ``zone`` (the time zone the agent
    passed), and a bare date is midnight there, so "2026-10-05" means the
    start of that day where the user is, not in UTC.
    """
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    if "." in text:
        # Microsoft writes seven fractional digits; Python reads at most six.
        head, _, rest = text.partition(".")
        digits = re.match(r"\d*", rest).group(0)
        text = f"{head}.{(digits + '000000')[:6]}{rest[len(digits):]}"
    try:
        if _DATE_ONLY.match(text):
            moment = datetime.combine(date.fromisoformat(text), time(0, 0))
        else:
            moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ActionError(
            f"Unrecognised {name} {value!r}: use ISO-8601, e.g. 2026-10-05 or 2026-10-05T14:30."
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(timezone.utc)


def server_time(value: Any) -> Optional[datetime]:
    """A server timestamp (UTC unless it carries an offset) as aware UTC.

    Graph sends ``{"dateTime": ..., "timeZone": "UTC"}`` when asked for UTC;
    EWS sends ``2026-10-05T06:00:00Z``.
    """
    zone = ZoneInfo("UTC")
    if isinstance(value, dict):
        named = str(value.get("timeZone") or "").strip()
        value = value.get("dateTime")
        if named and named.upper() not in ("UTC", "GMT", "COORDINATED UNIVERSAL TIME"):
            try:
                zone = ZoneInfo(named)
            except (ZoneInfoNotFoundError, ValueError):
                # A Windows zone name: no reliable mapping, so the time is not
                # guessed. Callers ask for UTC and only see this if Microsoft
                # ignored that.
                return None
    try:
        return parse_moment(value, zone, "time")
    except ActionError:
        return None


def all_day_date(moment: Optional[datetime]) -> Optional[str]:
    """The calendar date an all-day boundary stands for.

    Servers report an all-day event's start and end as midnight in the time
    zone it was created in, converted to UTC: midnight in UTC+3 comes back as
    21:00 the day before. The nearest midnight is the intended date for any
    zone from UTC-11 to UTC+12.
    """
    if moment is None:
        return None
    return (moment.astimezone(timezone.utc) + timedelta(hours=12)).date().isoformat()


def iso_utc(moment: Optional[datetime]) -> Optional[str]:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def iso_local(moment: Optional[datetime], zone: ZoneInfo) -> Optional[str]:
    """``2026-10-05T09:00:00+03:00``: the time in the user's zone, offset included."""
    if moment is None:
        return None
    return moment.astimezone(zone).isoformat(timespec="seconds")


def day_label(moment: Optional[datetime], zone: ZoneInfo) -> Optional[str]:
    """``Mon 2026-10-05``: the weekday spelled out so it is never worked out wrong."""
    if moment is None:
        return None
    return moment.astimezone(zone).strftime("%a %Y-%m-%d")


def window(after: Any, before: Any, zone: ZoneInfo, *, now: Optional[datetime] = None,
           default_start: str = "today", default_days: int = DEFAULT_WINDOW_DAYS,
           max_days: int = MAX_WINDOW_DAYS) -> Tuple[datetime, datetime]:
    """The [start, end) window the agent asked for, with defaults and limits.

    ``default_start`` is "today" (midnight in the user's zone: a calendar
    question is usually about whole days) or "now" (scheduling: the past is
    no use).
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = parse_moment(after, zone, "after")
    end = parse_moment(before, zone, "before")
    if start is None:
        if end is not None:
            start = end - timedelta(days=default_days)
        elif default_start == "now":
            start = now
        else:
            local = now.astimezone(zone)
            start = datetime.combine(local.date(), time(0, 0), tzinfo=zone).astimezone(timezone.utc)
    if end is None:
        end = start + timedelta(days=default_days)
    if start >= end:
        raise ActionError("`after` must be earlier than `before`.")
    if end - start > timedelta(days=max_days):
        raise ActionError(f"The window is at most {max_days} days; narrow `after` / `before`.")
    return start, end


def clamp(value: Any, default: int, low: int, high: int, name: str) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ActionError(f"{name} must be a whole number.") from exc
    return max(low, min(number, high))


# ------------------------------------------------------------------ events


@dataclass
class Person:
    name: str = ""
    address: str = ""
    response: Optional[str] = None  # accepted | tentative | declined | not_responded | organizer
    kind: Optional[str] = None      # required | optional | resource

    def label(self) -> str:
        if self.name and self.address and self.name.lower() != self.address.lower():
            return f"{self.name} <{self.address}>"
        return self.name or self.address


@dataclass
class RawEvent:
    """One event as either server describes it, before it is shown."""

    id: str
    subject: str = ""
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    all_day: bool = False
    #: For all-day events: the calendar dates, end exclusive. They are floating
    #: (the same date wherever the reader is), so they are never converted.
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    location: str = ""
    organizer: Optional[Person] = None
    attendees: List[Person] = field(default_factory=list)
    my_response: Optional[str] = None
    show_as: Optional[str] = None
    cancelled: bool = False
    is_meeting: Optional[bool] = None
    recurring: bool = False
    online_meeting_url: Optional[str] = None
    link: Optional[str] = None
    body: Optional[str] = None
    preview: Optional[str] = None
    is_organizer: Optional[bool] = None
    calendar: Optional[str] = None
    sensitivity: Optional[str] = None
    categories: List[str] = field(default_factory=list)
    #: Attendee names as one string, for searching when the attendee list
    #: itself is not available (an Exchange listing).
    people_text: str = ""


def event_row(ev: RawEvent, zone: ZoneInfo) -> Dict[str, Any]:
    """The compact row a listing shows the agent."""
    row: Dict[str, Any] = {"id": ev.id, "subject": ev.subject or "(no subject)"}
    if ev.all_day and ev.start_date:
        row.update({
            "start": ev.start_date, "end": ev.end_date, "all_day": True,
            "day": datetime.fromisoformat(ev.start_date).strftime("%a %Y-%m-%d"),
        })
    else:
        row.update({"start": iso_local(ev.start, zone), "end": iso_local(ev.end, zone),
                    "day": day_label(ev.start, zone)})
    if ev.location:
        row["location"] = ev.location
    if ev.organizer and ev.organizer.label():
        row["organizer"] = ev.organizer.label()
    if ev.my_response:
        row["my_response"] = ev.my_response
    if ev.show_as:
        row["show_as"] = ev.show_as
    if ev.attendees:
        row["attendee_count"] = len(ev.attendees)
    if ev.online_meeting_url:
        row["online_meeting_url"] = ev.online_meeting_url
    if ev.recurring:
        row["recurring"] = True
    if ev.cancelled:
        row["cancelled"] = True
    if ev.calendar:
        row["calendar"] = ev.calendar
    if ev.preview:
        row["preview"] = " ".join(ev.preview.split())[:255]
    if ev.link:
        row["link"] = ev.link
    return row


def event_detail(ev: RawEvent, zone: ZoneInfo) -> Dict[str, Any]:
    """One event in full, for read_calendar_event."""
    out = event_row(ev, zone)
    out.pop("preview", None)
    out.pop("attendee_count", None)
    out["time_zone"] = zone_name(zone)
    if ev.is_organizer is not None:
        out["you_are_organizer"] = ev.is_organizer
    if ev.attendees:
        out["attendees"] = [
            {k: v for k, v in {"name": p.name or None, "address": p.address or None,
                               "type": p.kind, "response": p.response}.items() if v}
            for p in ev.attendees[:MAX_ATTENDEES_LISTED]
        ]
        out["attendee_count"] = len(ev.attendees)
        counts: Dict[str, int] = {}
        for p in ev.attendees:
            counts[p.response or "unknown"] = counts.get(p.response or "unknown", 0) + 1
        out["responses"] = counts
    if ev.sensitivity and ev.sensitivity not in ("normal", "Normal"):
        out["sensitivity"] = ev.sensitivity.lower()
    if ev.categories:
        out["categories"] = list(ev.categories)
    body = re.sub(r"[ \t]+\n", "\n", (ev.body or "").replace("\r\n", "\n"))
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if body:
        if len(body) > MAX_BODY_CHARS:
            body = body[:MAX_BODY_CHARS] + "\n[description cut at 20,000 characters]"
        out["description"] = body
    return out


def matches(ev: RawEvent, query: Optional[str]) -> bool:
    """Every word of ``query`` appears in the subject, location or people."""
    words = str(query or "").lower().split()
    if not words:
        return True
    people = [ev.organizer] if ev.organizer else []
    people += ev.attendees
    hay = " ".join([ev.subject or "", ev.location or "", ev.calendar or "", ev.people_text or "",
                    *(f"{p.name} {p.address}" for p in people)]).lower()
    return all(w in hay for w in words)


def listing(events: Sequence[RawEvent], zone: ZoneInfo, start: datetime, end: datetime, *,
            limit: int, truncated_by_server: bool, where: str,
            include_cancelled: bool = False, query: Optional[str] = None,
            extra_note: Optional[str] = None) -> Dict[str, Any]:
    """The list_calendar_events result, earliest first."""
    keep = [ev for ev in events if (include_cancelled or not ev.cancelled) and matches(ev, query)]
    keep.sort(key=lambda ev: (ev.start or datetime.min.replace(tzinfo=timezone.utc), ev.subject or ""))
    more = len(keep) > limit or truncated_by_server
    keep = keep[:limit]
    note = (f"{len(keep)} event(s) on {where} from {iso_local(start, zone)} to {iso_local(end, zone)} "
            f"({zone_name(zone)}), earliest first.")
    if more:
        note += (" NOT COMPLETE: more events fall in this window. Narrow the window or the query, "
                 "or raise max_results, before concluding anything about the whole window.")
    if not keep:
        note += " No events matched." if query else " The calendar is free in this window."
    note += " Open one with read_calendar_event for attendees and the description."
    if extra_note:
        note += " " + extra_note
    return {
        "events": [event_row(ev, zone) for ev in keep],
        "window": {"after": iso_local(start, zone), "before": iso_local(end, zone),
                   "time_zone": zone_name(zone)},
        "truncated": more,
        "note": note,
    }


# --------------------------------------------------------------- free time


def _hhmm(value: Any, name: str) -> time:
    text = str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59 or (int(m.group(1)) == 24 and int(m.group(2))):
        raise ActionError(f"{name} must be a time of day like 09:00 or 17:30.")
    hours, minutes = int(m.group(1)), int(m.group(2))
    return time(23, 59, 59) if hours == 24 else time(hours, minutes)


def merge(intervals: Iterable[Tuple[datetime, datetime]]) -> List[Tuple[datetime, datetime]]:
    out: List[Tuple[datetime, datetime]] = []
    for s, e in sorted(i for i in intervals if i[1] > i[0]):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _round_up(moment: datetime, zone: ZoneInfo) -> datetime:
    local = moment.astimezone(zone)
    extra = (-local.minute) % SLOT_STEP_MINUTES
    if extra == 0 and local.second == 0 and local.microsecond == 0:
        return moment
    if extra == 0:
        extra = SLOT_STEP_MINUTES
    rounded = local.replace(second=0, microsecond=0) + timedelta(minutes=extra)
    return rounded.astimezone(timezone.utc)


def free_slots(busy: Iterable[Tuple[datetime, datetime]], start: datetime, end: datetime, *,
               zone: ZoneInfo, minutes: int, day_start: time, day_end: time,
               weekends: bool, limit: int) -> Tuple[List[Tuple[datetime, datetime]], bool]:
    """Free stretches of at least ``minutes`` inside the daily hours.

    Returns ``(slots, more)``: each slot is a whole free stretch (start
    rounded up to the quarter hour), earliest first; ``more`` says the limit
    cut the list.
    """
    blocked = merge(busy)
    need = timedelta(minutes=minutes)
    slots: List[Tuple[datetime, datetime]] = []
    day = start.astimezone(zone).date()
    last_day = end.astimezone(zone).date()
    while day <= last_day:
        if weekends or day.weekday() < 5:
            open_at = datetime.combine(day, day_start, tzinfo=zone).astimezone(timezone.utc)
            close_at = datetime.combine(day, day_end, tzinfo=zone).astimezone(timezone.utc)
            cursor, stop = max(open_at, start), min(close_at, end)
            for b_start, b_end in blocked:
                if b_end <= cursor:
                    continue
                if b_start >= stop:
                    break
                free_from = _round_up(cursor, zone)
                if b_start - free_from >= need:
                    slots.append((free_from, b_start))
                    if len(slots) > limit:
                        return slots[:limit], True
                cursor = max(cursor, b_end)
            if cursor < stop:
                free_from = _round_up(cursor, zone)
                if stop - free_from >= need:
                    slots.append((free_from, stop))
                    if len(slots) > limit:
                        return slots[:limit], True
        day += timedelta(days=1)
    return slots, False


@dataclass
class Schedule:
    """One person's free/busy over the window, or why it could not be read."""

    who: str
    busy: List[Tuple[datetime, datetime]] = field(default_factory=list)
    error: Optional[str] = None
    is_you: bool = False


def parse_attendees(value: Any) -> List[str]:
    if value is None:
        return []
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[,;\s]+", str(value))
    out: List[str] = []
    for part in parts:
        address = str(part or "").strip().strip("<>")
        if not address:
            continue
        if not re.fullmatch(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+", address):
            raise ActionError(f"{address!r} is not an email address. Pass attendees as email addresses.")
        if address.lower() not in {a.lower() for a in out}:
            out.append(address)
    if len(out) > MAX_SCHEDULE_ATTENDEES:
        raise ActionError(f"At most {MAX_SCHEDULE_ATTENDEES} attendees can be checked at once.")
    return out


@dataclass
class MeetingSearch:
    """The validated find_meeting_times arguments."""

    attendees: List[str]
    start: datetime
    end: datetime
    zone: ZoneInfo
    minutes: int
    day_start: time
    day_end: time
    weekends: bool
    limit: int

    @classmethod
    def from_args(cls, attendees=None, duration_minutes=None, after=None, before=None, time_zone=None,
                  day_start=None, day_end=None, include_weekends=None, max_results=None,
                  now: Optional[datetime] = None) -> "MeetingSearch":
        zone = resolve_zone(time_zone)
        start, end = window(after, before, zone, now=now, default_start="now",
                            default_days=DEFAULT_WINDOW_DAYS, max_days=MAX_SCHEDULE_DAYS)
        opens = _hhmm(day_start or DEFAULT_DAY_START, "day_start")
        closes = _hhmm(day_end or DEFAULT_DAY_END, "day_end")
        if opens >= closes:
            raise ActionError("day_start must be earlier than day_end.")
        return cls(
            attendees=parse_attendees(attendees), start=start, end=end, zone=zone,
            minutes=clamp(duration_minutes, DEFAULT_MEETING_MINUTES, 5, 24 * 60, "duration_minutes"),
            day_start=opens, day_end=closes, weekends=bool(include_weekends),
            limit=clamp(max_results, DEFAULT_SLOTS, 1, MAX_SLOTS, "max_results"),
        )

    def result(self, schedules: Sequence[Schedule]) -> Dict[str, Any]:
        readable = [s for s in schedules if s.error is None]
        busy = [b for s in readable for b in s.busy]
        slots, more = free_slots(busy, self.start, self.end, zone=self.zone, minutes=self.minutes,
                                 day_start=self.day_start, day_end=self.day_end,
                                 weekends=self.weekends, limit=self.limit)
        unreadable = [s for s in schedules if s.error is not None]
        people = []
        for s in schedules:
            row: Dict[str, Any] = {"attendee": "you" if s.is_you else s.who}
            if s.error is None:
                row["busy_blocks"] = len(merge(s.busy))
            else:
                row["error"] = s.error
            people.append(row)
        hours = f"{self.day_start.strftime('%H:%M')}-{self.day_end.strftime('%H:%M')}"
        days = "every day" if self.weekends else "Monday to Friday"
        note = (f"{len(slots)} free time(s) of at least {self.minutes} minutes when everyone checked is free, "
                f"{hours} {zone_name(self.zone)}, {days}, from {iso_local(self.start, self.zone)} to "
                f"{iso_local(self.end, self.zone)}. Each slot is the whole free stretch; a meeting can "
                "start anywhere in it that leaves room for its length. Busy, tentative and "
                "out-of-office time all count as taken.")
        if more:
            note += " More free times exist: raise max_results or narrow the window."
        if not slots:
            note += " No common free time: widen the window or the hours, or shorten the meeting."
        if unreadable:
            note += (" NOT CHECKED: " + ", ".join(s.who for s in unreadable)
                     + " — their availability could not be read, so these times may not suit them.")
        return {
            "slots": [{"start": iso_local(a, self.zone), "end": iso_local(b, self.zone),
                       "day": day_label(a, self.zone), "free_minutes": int((b - a).total_seconds() // 60)}
                      for a, b in slots],
            "attendees": people,
            "truncated": more,
            "note": note,
        }


# ----------------------------------------------------------------- actions

_EVENT_ID = {"type": "string", "description": "The event id, exactly as list_calendar_events returned it."}
_TZ = {"type": "string",
       "description": ("IANA time zone the times are given and shown in, e.g. Europe/London. "
                       "Pass the user's own zone when known. Default: UTC.")}


def read_actions(required_scopes: Tuple[Tuple[str, ...], ...], *, mailbox_arg: bool,
                 calendar_arg: bool) -> Tuple[ConnectorAction, ...]:
    """The three read actions, worded once for both connectors.

    ``mailbox_arg``: the connection spans several mailboxes (Exchange Server),
    so each read takes the mailbox to look at. ``calendar_arg``: the account
    has several calendars of its own (Outlook) to pick from by name.
    """
    where: Dict[str, Any] = {}
    if mailbox_arg:
        where["mailbox"] = {"type": "string",
                            "description": ("Address of another mailbox on this connection whose calendar to "
                                            "read. Default: the connection's default mailbox.")}
    if calendar_arg:
        where["calendar"] = {"type": "string",
                             "description": ("Name of another of the user's calendars (e.g. a shared team "
                                             "calendar). Default: their main calendar.")}
    return (
        ConnectorAction(
            name="list_calendar_events",
            description=(
                "List calendar events that overlap a time window, earliest first, with recurring "
                "meetings expanded into each occurrence. Each row has subject, start/end in the given "
                "time zone with the weekday, location, organizer, the user's response, show-as status, "
                "the online-meeting link and a Link: to cite. Default window: "
                f"{DEFAULT_WINDOW_DAYS} days from the start of today; at most {MAX_WINDOW_DAYS}. "
                "`query` keeps events whose subject, location, organizer or attendees contain every "
                "word. Open one with read_calendar_event for attendees and the description."
            ),
            effect=EFFECT_READ,
            input_schema={
                "type": "object",
                "properties": {
                    "after": {"type": "string", "description": "Window start, ISO-8601 (e.g. 2026-11-02 or 2026-11-02T08:00)."},
                    "before": {"type": "string", "description": "Window end, ISO-8601. Default: 7 days after the start."},
                    "time_zone": _TZ,
                    "query": {"type": "string", "description": "Words to match in subject, location or people."},
                    **where,
                    "include_cancelled": {"type": "boolean", "description": "Also list cancelled events (default false)."},
                    "max_results": {"type": "integer",
                                    "description": f"Most events to return (default {DEFAULT_MAX_EVENTS}, max {MAX_EVENTS})."},
                },
            },
            required_scopes=required_scopes,
            handler="action_list_calendar_events",
            default_enabled=False,
            keep_copy=False,
            preview=lambda a: "List calendar events" + (f" matching {a.get('query')!r}" if a.get("query") else ""),
        ),
        ConnectorAction(
            name="read_calendar_event",
            description=(
                "Read one calendar event in full: time, location, organizer, every attendee with "
                "their response (accepted / tentative / declined / not responded), the online-meeting "
                "link, recurrence and the event's description (agenda). Pass an id from "
                "list_calendar_events."
            ),
            effect=EFFECT_READ,
            input_schema={
                "type": "object",
                "properties": {
                    "event_id": _EVENT_ID,
                    "time_zone": _TZ,
                },
                "required": ["event_id"],
            },
            required_scopes=required_scopes,
            handler="action_read_calendar_event",
            default_enabled=False,
            keep_copy=False,
            preview=lambda a: "Read a calendar event",
        ),
        ConnectorAction(
            name="find_meeting_times",
            description=(
                "Find times when the user and every listed attendee are free, from their free/busy "
                "schedules: free stretches of at least duration_minutes inside daily hours "
                f"(default {DEFAULT_DAY_START}-{DEFAULT_DAY_END}, Monday to Friday) in the given time zone. "
                f"Default window: the next {DEFAULT_WINDOW_DAYS} days; at most {MAX_SCHEDULE_DAYS}. "
                "Attendees whose schedule cannot be read are named, never silently skipped. "
                "Reads availability only; it books nothing."
            ),
            effect=EFFECT_READ,
            input_schema={
                "type": "object",
                "properties": {
                    "attendees": {"type": "array", "items": {"type": "string"},
                                  "description": "Attendee email addresses (the user is always included)."},
                    "duration_minutes": {"type": "integer",
                                         "description": f"Meeting length (default {DEFAULT_MEETING_MINUTES})."},
                    "after": {"type": "string", "description": "Earliest time, ISO-8601. Default: now."},
                    "before": {"type": "string", "description": "Latest time, ISO-8601. Default: 7 days later."},
                    "time_zone": _TZ,
                    "day_start": {"type": "string", "description": f"Daily start, HH:MM (default {DEFAULT_DAY_START})."},
                    "day_end": {"type": "string", "description": f"Daily end, HH:MM (default {DEFAULT_DAY_END})."},
                    "include_weekends": {"type": "boolean", "description": "Also look on Saturday and Sunday."},
                    **({"mailbox": {"type": "string",
                                    "description": ("Mailbox on this connection whose calendar is 'the user'. "
                                                    "Default: the connection's default mailbox.")}}
                       if mailbox_arg else {}),
                    "max_results": {"type": "integer", "description": f"Most slots (default {DEFAULT_SLOTS}, max {MAX_SLOTS})."},
                },
            },
            required_scopes=required_scopes,
            handler="action_find_meeting_times",
            default_enabled=False,
            keep_copy=False,
            preview=lambda a: (f"Find {a.get('duration_minutes') or DEFAULT_MEETING_MINUTES}-minute times"
                               + (f" with {', '.join(map(str, a.get('attendees') or []))}"
                                  if a.get("attendees") else "")),
        ),
    )
