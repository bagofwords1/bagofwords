"""Exchange Server calendars over EWS, read with the connection's Windows identity.

The calendar tools of the Exchange Server connection (vocabulary shared with
Outlook in ``calendar_common``). Reads only, like the rest of the connector:
nothing here books, answers, moves or cancels anything.

  list_calendar_events  FindItem with a CalendarView on a mailbox's Calendar
  read_calendar_event   GetItem (attendees, responses, description)
  find_meeting_times    the mailbox's own Calendar for "you", plus
                        GetUserAvailability (free/busy) for each attendee

A connection may span several mailboxes; the calendar read is the default
mailbox's unless the agent names another mailbox on the connection. Any other
address is refused, exactly as the mail tools refuse it. Free/busy for
attendees is the organization's free/busy, which Exchange shares (or not) by
its own permissions.

All three start off: a connection admin turns them on in the connection's
Tools tab, so calendars are never exposed by an upgrade alone.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.data_sources.clients import _exchange_ews as ews
from app.data_sources.clients import calendar_common as cal
from app.data_sources.clients._exchange_ews import ACCESS_CODES, ExchangeError
from app.data_sources.clients.calendar_common import Person, RawEvent, Schedule
from app.data_sources.clients.connector_actions import ActionError

#: Exchange has no paging for a calendar view: one request returns at most
#: this many occurrences, and says when there were more.
MAX_CALENDAR_VIEW = 1000

EXCHANGE_CALENDAR_ACTIONS = cal.read_actions((), mailbox_arg=True, calendar_arg=False)


def _ews_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ExchangeCalendarMixin:
    """Calendar reads for :class:`ExchangeOnpremClient` (uses its ``_ews``
    transport and mailbox list, nothing else)."""

    _rich_calendar = True

    # -- mailboxes ----------------------------------------------------------

    def _calendar_mailbox(self, mailbox: Optional[str]) -> Tuple[Optional[str], str]:
        """(mailbox to ask for, how to name it). None asks for the identity's own."""
        wanted = str(mailbox or "").strip().lower()
        if wanted.startswith("mailbox:"):
            wanted = wanted[len("mailbox:"):]
        if not wanted:
            chosen = self._mailboxes[0]
        elif wanted in ("own", "me", "my", "own mailbox", "my mailbox") and self.include_own_mailbox:
            chosen = None
        else:
            chosen = next((a for a in self.shared_mailboxes if a.lower() == wanted), "")
            if chosen == "":
                options = (["own mailbox"] if self.include_own_mailbox else []) + list(self.shared_mailboxes)
                raise ActionError(
                    f"{mailbox!r} is not a mailbox on this connection. Calendars it can read: "
                    + ", ".join(options) + "."
                )
        return chosen, (chosen or "the connection account's own mailbox")

    # -- reading ------------------------------------------------------------

    def _calendar_view(self, mailbox: Optional[str], start: datetime, end: datetime,
                       limit: int) -> Dict[str, Any]:
        def send(rich: bool):
            return self._ews.call(ews.find_calendar_items(
                mailbox, start=_ews_utc(start), end=_ews_utc(end), max_entries=limit, rich=rich))[0]

        try:
            message = send(self._rich_calendar)
            code = ews.response_code(message)
            if self._rich_calendar and code in ews.UNSUPPORTED_PROPERTY_CODES:
                self._rich_calendar = False
                message = send(False)
        except ExchangeError as exc:
            if not self._rich_calendar or exc.code not in ews.UNSUPPORTED_PROPERTY_CODES:
                raise
            self._rich_calendar = False
            message = send(False)
        code = ews.response_code(message)
        if code in ACCESS_CODES:
            raise ActionError(
                f"This account cannot open the calendar of {mailbox or 'its own mailbox'}: it has no "
                "permission on it, or the mailbox does not exist. Do not retry; tell the user."
            )
        if code:
            raise ews.error_for(code)
        return ews.parse_calendar_view(message)

    @staticmethod
    def _person(box: Optional[dict], **kw) -> Optional[Person]:
        if not box:
            return None
        return Person(name=box.get("name") or "", address=box.get("address") or "", **kw)

    def _raw_calendar_event(self, item: Dict[str, Any], label: Optional[str] = None) -> RawEvent:
        from app.data_sources.clients.mail_common import strip_html

        start, end = cal.server_time(item.get("start")), cal.server_time(item.get("end"))
        body = item.get("body")
        if body and (item.get("body_type") or "").lower() == "html":
            body = strip_html(body)
        attendees = [Person(name=a["name"], address=a["address"], kind=a["kind"], response=a["response"])
                     for a in item.get("attendees") or []]
        all_day = bool(item.get("all_day"))
        my = item.get("my_response")
        return RawEvent(
            id=str(item.get("id") or ""),
            subject=item.get("subject") or "",
            start=start, end=end, all_day=all_day,
            start_date=cal.all_day_date(start) if all_day else None,
            end_date=cal.all_day_date(end) if all_day else None,
            location=item.get("location") or "",
            organizer=self._person(item.get("organizer")),
            attendees=attendees,
            my_response=my,
            show_as=item.get("show_as"),
            cancelled=bool(item.get("cancelled")),
            is_meeting=bool(item.get("is_meeting")),
            recurring=bool(item.get("recurring")),
            online_meeting_url=item.get("online_meeting_url"),
            link=item.get("web_url"),
            body=body or None,
            is_organizer=(my == "organizer") if my else None,
            calendar=label,
            sensitivity=item.get("sensitivity"),
            categories=list(item.get("categories") or []),
            people_text=item.get("people_text") or "",
        )

    def action_list_calendar_events(self, after=None, before=None, time_zone=None, query=None, mailbox=None,
                                    include_cancelled=False, max_results=None) -> Dict[str, Any]:
        zone = cal.resolve_zone(time_zone)
        start, end = cal.window(after, before, zone)
        limit = cal.clamp(max_results, cal.DEFAULT_MAX_EVENTS, 1, cal.MAX_EVENTS, "max_results")
        box, where = self._calendar_mailbox(mailbox)
        view = self._calendar_view(box, start, end, MAX_CALENDAR_VIEW)
        events = [self._raw_calendar_event(item) for item in view["items"]]
        other = [a for a in self.shared_mailboxes if a != box]
        if box is not None and self.include_own_mailbox:
            other = ["own mailbox"] + other
        hint = ("Other calendars on this connection (pass as mailbox): " + ", ".join(other) + ".") if other else None
        return cal.listing(events, zone, start, end, limit=limit, truncated_by_server=not view["last"],
                           where=f"the calendar of {where}", include_cancelled=bool(include_cancelled),
                           query=query, extra_note=hint)

    def action_read_calendar_event(self, event_id: str, time_zone=None) -> Dict[str, Any]:
        zone = cal.resolve_zone(time_zone)
        value = str(event_id or "").strip()
        if not value:
            raise ActionError("event_id is required.")

        def send(rich: bool):
            return self._ews.call(ews.get_calendar_item(value, rich=rich))[0]

        message = send(self._rich_calendar)
        if self._rich_calendar and ews.response_code(message) in ews.UNSUPPORTED_PROPERTY_CODES:
            self._rich_calendar = False
            message = send(False)
        code = ews.response_code(message)
        if code in ("ErrorItemNotFound", "ErrorInvalidIdMalformed", "ErrorInvalidId"):
            raise ActionError(ews.error_for(code).args[0]
                              + " Pass an id exactly as list_calendar_events returned it.")
        if code:
            raise ews.error_for(code)
        item = ews.parse_calendar_read(message)
        if item.get("kind") != "CalendarItem":
            raise ActionError("That id is not a calendar event (it is an email or another kind of item). "
                              "Pass an id from list_calendar_events; read mail with read_email.")
        return cal.event_detail(self._raw_calendar_event(item), zone)

    # -- scheduling ---------------------------------------------------------

    def _own_schedule(self, mailbox: Optional[str], where: str, search: cal.MeetingSearch) -> Schedule:
        row = Schedule(who=where, is_you=True)
        view = self._calendar_view(mailbox, search.start, search.end, MAX_CALENDAR_VIEW)
        if not view["last"]:
            row.error = f"more than {MAX_CALENDAR_VIEW} events in the window; narrow it"
            return row
        for item in view["items"]:
            ev = self._raw_calendar_event(item)
            if not ev.cancelled and ev.show_as in cal.BUSY_STATES and ev.start and ev.end:
                row.busy.append((ev.start, ev.end))
        return row

    def _availability(self, addresses: List[str], search: cal.MeetingSearch) -> List[Schedule]:
        if not addresses:
            return []
        naive = lambda m: _ews_utc(m)[:-1]  # noqa: E731 - UTC wall clock, the request's zone
        response = self._ews.call_response(ews.get_user_availability(
            addresses, start=naive(search.start), end=naive(search.end)))
        answers = ews.parse_availability(response)
        rows = []
        for index, address in enumerate(addresses):
            row = Schedule(who=address)
            answer = answers[index] if index < len(answers) else None
            if answer is None:
                row.error = "Exchange returned no free/busy for this address"
            elif answer["error"]:
                row.error = ews.error_for(answer["error"]).args[0]
            else:
                for event in answer["events"]:
                    s, e = cal.server_time(event["start"]), cal.server_time(event["end"])
                    if event["status"] in cal.BUSY_STATES and s and e:
                        row.busy.append((s, e))
            rows.append(row)
        return rows

    def action_find_meeting_times(self, attendees=None, duration_minutes=None, after=None, before=None,
                                  time_zone=None, day_start=None, day_end=None, include_weekends=None,
                                  mailbox=None, max_results=None) -> Dict[str, Any]:
        search = cal.MeetingSearch.from_args(attendees, duration_minutes, after, before, time_zone,
                                             day_start, day_end, include_weekends, max_results)
        box, where = self._calendar_mailbox(mailbox)
        others = [a for a in search.attendees if not box or a.lower() != box.lower()]
        return search.result([self._own_schedule(box, where, search), *self._availability(others, search)])
