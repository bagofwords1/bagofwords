"""Outlook calendar over Microsoft Graph, read and written as the signed-in user.

Calendar tools on the Outlook connection (see ``calendar_common`` for the
shared vocabulary). All of them start off: they need Calendars.Read or
Calendars.ReadWrite on top of the mail sign-in, and turning one on is what adds
that permission to the user's next sign-in.

  reads   list_calendar_events   /me/calendarView (or a named calendar's)
          read_calendar_event    /me/events/{id}
          find_meeting_times     /me/calendar/getSchedule
  writes  create_calendar_event  POST /me/events          invitations go out
          update_calendar_event  PATCH /me/events/{id}   attendees are updated
          respond_to_calendar_event  accept / tentativelyAccept / decline
          cancel_calendar_event  POST /me/events/{id}/cancel (organizer), or
                                 DELETE for an event with no attendees

Every write is one Graph request sent once (``graph_write``); reads before a
write only fetch the event so the refusal or the change can be precise.
Times are read in UTC and shown in the time zone the agent passes.
"""
from __future__ import annotations

import logging
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.data_sources.clients import calendar_common as cal
from app.data_sources.clients.calendar_common import Person, RawEvent, Schedule
from app.data_sources.clients.connector_actions import (
    EFFECT_DESTRUCTIVE,
    EFFECT_EXTERNAL,
    ActionError,
    ConnectorAction,
)

logger = logging.getLogger(__name__)

#: Reads: Calendars.Read is what an admin grants; the others also satisfy it.
CALENDAR_READ_SCOPES = (("Calendars.Read", "Calendars.ReadWrite"),)
CALENDAR_WRITE_SCOPES = (("Calendars.ReadWrite",),)

_UTC = {"Prefer": 'outlook.timezone="UTC"'}
_PAGE = 100
_MAX_PAGES = 10
_EVENT_SELECT = (
    "id,subject,start,end,isAllDay,location,organizer,attendees,responseStatus,showAs,isCancelled,"
    "type,isOnlineMeeting,onlineMeeting,onlineMeetingUrl,webLink,bodyPreview,isOrganizer"
)
_DETAIL_SELECT = _EVENT_SELECT + ",body,sensitivity,categories,recurrence,seriesMasterId"

_RESPONSES = {
    "accepted": "accepted", "tentativelyaccepted": "tentative", "declined": "declined",
    "notresponded": "not_responded", "organizer": "organizer", "none": None,
}
_SHOW_AS = {
    "free": "free", "tentative": "tentative", "busy": "busy", "oof": "out_of_office",
    "workingelsewhere": "working_elsewhere", "unknown": None,
}
_RESPOND_VERB = {"accept": "accept", "tentative": "tentativelyAccept", "decline": "decline"}


def _short(text: Any, n: int = 60) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _people(value: Any) -> str:
    if isinstance(value, str):
        return value
    return ", ".join(str(a) for a in (value or []))


def _status(exc: Exception) -> Optional[int]:
    return getattr(exc, "status_code", None)


# ----------------------------------------------------------------- actions

_EVENT_ID = {"type": "string", "description": "The event id, exactly as list_calendar_events returned it."}
_ADDRESSES = {"type": "array", "items": {"type": "string"}, "description": "Email addresses."}
_TZ = {"type": "string", "description": "IANA time zone of start/end, e.g. Europe/London. Default: UTC."}


def _create_preview(a: Dict[str, Any]) -> str:
    who = _people(a.get("attendees"))
    return (f"Create '{_short(a.get('subject'))}' at {a.get('start')}"
            + (f", inviting {who}" if who else ""))


OUTLOOK_CALENDAR_ACTIONS = cal.read_actions(CALENDAR_READ_SCOPES, mailbox_arg=False, calendar_arg=True) + (
    ConnectorAction(
        name="create_calendar_event",
        description=(
            "Create an event in the signed-in user's calendar. With attendees it is a meeting: "
            "Outlook sends them the invitation at once. Give start and either end or "
            "duration_minutes, in time_zone. online_meeting=true adds a Teams link. "
            "Check free times first with find_meeting_times."
        ),
        effect=EFFECT_EXTERNAL,
        input_schema={
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "start": {"type": "string", "description": "ISO-8601 start, e.g. 2026-11-03T14:00 (a date for all_day)."},
                "end": {"type": "string", "description": "ISO-8601 end. Or give duration_minutes."},
                "duration_minutes": {"type": "integer", "description": "Length when end is not given (default 30)."},
                "time_zone": _TZ,
                "attendees": {**_ADDRESSES, "description": "Required attendees' email addresses."},
                "optional_attendees": {**_ADDRESSES, "description": "Optional attendees' email addresses."},
                "location": {"type": "string"},
                "body": {"type": "string", "description": "Description / agenda (plain text or simple HTML)."},
                "online_meeting": {"type": "boolean", "description": "Add a Teams meeting link."},
                "all_day": {"type": "boolean", "description": "An all-day event: start (and end) are dates."},
                "show_as": {"type": "string", "enum": ["free", "tentative", "busy", "oof", "workingElsewhere"]},
                "calendar": {"type": "string", "description": "Another of the user's calendars, by name. Default: main."},
            },
            "required": ["subject", "start"],
        },
        required_scopes=CALENDAR_WRITE_SCOPES,
        handler="action_create_calendar_event",
        preview=_create_preview,
    ),
    ConnectorAction(
        name="update_calendar_event",
        description=(
            "Change an event the signed-in user organizes: subject, time, location, description, "
            "or who is invited (add_attendees / remove_attendees). Attendees receive the update at "
            "once. Moving start alone keeps the event's length. Only the organizer can change a "
            "meeting; as an attendee use respond_to_calendar_event."
        ),
        effect=EFFECT_EXTERNAL,
        input_schema={
            "type": "object",
            "properties": {
                "event_id": _EVENT_ID,
                "subject": {"type": "string"},
                "start": {"type": "string", "description": "New ISO-8601 start."},
                "end": {"type": "string", "description": "New ISO-8601 end."},
                "time_zone": _TZ,
                "location": {"type": "string"},
                "body": {"type": "string", "description": "New description (replaces the old one)."},
                "add_attendees": {**_ADDRESSES, "description": "Email addresses to invite."},
                "remove_attendees": {**_ADDRESSES, "description": "Email addresses to uninvite."},
            },
            "required": ["event_id"],
        },
        required_scopes=CALENDAR_WRITE_SCOPES,
        handler="action_update_calendar_event",
        preview=lambda a: "Update event" + "".join(
            f" · {label}: {_short(_people(a.get(key)), 40)}" for key, label in (
                ("subject", "subject"), ("start", "start"), ("end", "end"), ("location", "location"),
                ("add_attendees", "invite"), ("remove_attendees", "uninvite"))
            if a.get(key)),
    ),
    ConnectorAction(
        name="respond_to_calendar_event",
        description=(
            "Accept, tentatively accept or decline a meeting invitation in the signed-in user's "
            "calendar. The organizer is told (with the optional comment) unless send_response=false."
        ),
        effect=EFFECT_EXTERNAL,
        input_schema={
            "type": "object",
            "properties": {
                "event_id": _EVENT_ID,
                "response": {"type": "string", "enum": ["accept", "tentative", "decline"]},
                "comment": {"type": "string", "description": "A note to the organizer."},
                "send_response": {"type": "boolean", "description": "Tell the organizer (default true)."},
            },
            "required": ["event_id", "response"],
        },
        required_scopes=CALENDAR_WRITE_SCOPES,
        handler="action_respond_to_calendar_event",
        preview=lambda a: f"{str(a.get('response') or '').capitalize() or 'Respond'} invitation"
                          + (f": {_short(a.get('comment'), 50)}" if a.get("comment") else ""),
    ),
    ConnectorAction(
        name="cancel_calendar_event",
        description=(
            "Cancel an event the signed-in user organizes. A meeting is cancelled for every "
            "attendee (they get the cancellation with the optional comment); an event with no "
            "attendees is deleted from the calendar. Pass an occurrence's id to cancel just that "
            "occurrence. It cannot be undone. As an attendee, decline with "
            "respond_to_calendar_event instead."
        ),
        effect=EFFECT_DESTRUCTIVE,
        input_schema={
            "type": "object",
            "properties": {
                "event_id": _EVENT_ID,
                "comment": {"type": "string", "description": "Sent to attendees with the cancellation."},
            },
            "required": ["event_id"],
        },
        required_scopes=CALENDAR_WRITE_SCOPES,
        handler="action_cancel_calendar_event",
        preview=lambda a: "Cancel event" + (f": {_short(a.get('comment'), 50)}" if a.get("comment") else ""),
    ),
)


# --------------------------------------------------------------- the mixin


class OutlookCalendarMixin:
    """Calendar actions for :class:`GraphMailClient`.

    Uses the client's ``_get`` / ``_request`` (throttling, auth) and
    ``graph_write`` (one attempt per write), so it acts with exactly the
    signed-in user's access."""

    # -- plumbing -----------------------------------------------------------

    def _cal_get(self, path: str) -> dict:
        try:
            return self._get(path, headers=_UTC)
        except Exception as exc:
            raise self._cal_error(exc) from exc

    @staticmethod
    def _cal_error(exc: Exception) -> Exception:
        status = _status(exc)
        if status == 403:
            return ActionError(
                "Microsoft refused to read this calendar for the signed-in user (403). The sign-in may "
                "lack Calendars.Read, or the calendar is not shared with them."
            )
        if status == 404:
            return ActionError("That event or calendar no longer exists, or the id is not one "
                               "list_calendar_events returned.")
        if status == 400:
            return ActionError(f"Microsoft Graph rejected the request: {str(exc)[-300:]}")
        return exc

    @staticmethod
    def _eid(event_id: Any) -> str:
        value = str(event_id or "").strip()
        if not value:
            raise ActionError("event_id is required.")
        return urllib.parse.quote(value, safe="")

    def _calendars(self) -> List[dict]:
        data = self._cal_get("/me/calendars?$top=100&$select=id,name,isDefaultCalendar,canEdit")
        return list(data.get("value") or [])

    def _calendar(self, name: Optional[str]) -> Optional[dict]:
        """The calendar a name (or id) picks; None for the main calendar."""
        wanted = str(name or "").strip()
        if not wanted:
            return None
        calendars = self._calendars()
        for c in calendars:
            if c.get("id") == wanted:
                return c
        hits = [c for c in calendars if str(c.get("name") or "").lower() == wanted.lower()]
        if len(hits) == 1:
            return hits[0]
        names = ", ".join(str(c.get("name")) for c in calendars) or "none"
        reason = "matches several calendars" if hits else "was not found"
        raise ActionError(f"Calendar {wanted!r} {reason}. The user's calendars: {names}.")

    def _me_address(self) -> str:
        me = self._cal_get("/me?$select=mail,userPrincipalName,displayName")
        address = me.get("mail") or me.get("userPrincipalName")
        if not address:
            raise ActionError("Could not tell the signed-in user's email address from Microsoft.")
        return address

    # -- mapping ------------------------------------------------------------

    @staticmethod
    def _person(obj: Any, *, kind: Optional[str] = None, response: Optional[str] = None) -> Person:
        box = (obj or {}).get("emailAddress") or {}
        return Person(name=box.get("name") or "", address=box.get("address") or "", kind=kind, response=response)

    def _raw_event(self, ev: dict, calendar: Optional[str] = None) -> RawEvent:
        attendees = []
        for a in ev.get("attendees") or []:
            status = ((a.get("status") or {}).get("response") or "").lower()
            attendees.append(self._person(a, kind=(a.get("type") or None),
                                          response=_RESPONSES.get(status, status or None)))
        all_day = bool(ev.get("isAllDay"))
        start, end = cal.server_time(ev.get("start")), cal.server_time(ev.get("end"))
        body = ev.get("body") or {}
        text = body.get("content") or ""
        if (body.get("contentType") or "").lower() == "html" and text:
            from app.data_sources.clients.mail_common import strip_html
            text = strip_html(text)
        online = ((ev.get("onlineMeeting") or {}).get("joinUrl")) or ev.get("onlineMeetingUrl")
        location = ((ev.get("location") or {}).get("displayName")) or ""
        my = ((ev.get("responseStatus") or {}).get("response") or "").lower()
        return RawEvent(
            id=str(ev.get("id") or ""),
            subject=ev.get("subject") or "",
            start=start, end=end, all_day=all_day,
            start_date=cal.all_day_date(start) if all_day else None,
            end_date=cal.all_day_date(end) if all_day else None,
            location=location,
            organizer=self._person(ev.get("organizer")) if ev.get("organizer") else None,
            attendees=attendees,
            my_response=_RESPONSES.get(my, my or None),
            show_as=_SHOW_AS.get(str(ev.get("showAs") or "").lower(), ev.get("showAs") or None),
            cancelled=bool(ev.get("isCancelled")),
            is_meeting=bool(attendees),
            recurring=(ev.get("type") in ("occurrence", "exception")) or bool(ev.get("recurrence")),
            online_meeting_url=online or None,
            link=ev.get("webLink") or None,
            body=text or None,
            preview=ev.get("bodyPreview") or None,
            is_organizer=ev.get("isOrganizer"),
            calendar=calendar,
            sensitivity=ev.get("sensitivity"),
            categories=list(ev.get("categories") or []),
        )

    def _event(self, event_id: str, select: str = _DETAIL_SELECT) -> dict:
        return self._cal_get(f"/me/events/{self._eid(event_id)}?$select={select}")

    # -- reads --------------------------------------------------------------

    def action_list_calendar_events(self, after=None, before=None, time_zone=None, query=None,
                                    calendar=None, include_cancelled=False, max_results=None) -> Dict[str, Any]:
        zone = cal.resolve_zone(time_zone)
        start, end = cal.window(after, before, zone)
        limit = cal.clamp(max_results, cal.DEFAULT_MAX_EVENTS, 1, cal.MAX_EVENTS, "max_results")
        picked = self._calendar(calendar)
        base = (f"/me/calendars/{urllib.parse.quote(str(picked['id']), safe='')}/calendarView"
                if picked else "/me/calendarView")
        params = {
            "startDateTime": cal.iso_utc(start), "endDateTime": cal.iso_utc(end),
            "$select": _EVENT_SELECT, "$orderby": "start/dateTime", "$top": str(_PAGE),
        }
        url: Optional[str] = f"{base}?{urllib.parse.urlencode(params)}"
        label = picked.get("name") if picked else None
        events: List[RawEvent] = []
        kept = 0
        pages = 0
        while url and pages < _MAX_PAGES and kept <= limit:
            data = self._cal_get(url)
            pages += 1
            for raw in data.get("value") or []:
                ev = self._raw_event(raw, label)
                events.append(ev)
                if (include_cancelled or not ev.cancelled) and cal.matches(ev, query):
                    kept += 1
            nxt = data.get("@odata.nextLink")
            # Only ever follow Graph's own links: the token rides with them.
            url = nxt if nxt and str(nxt).startswith("https://graph.microsoft.com/") else None
        cut = bool(url) and kept <= limit
        return cal.listing(events, zone, start, end, limit=limit, truncated_by_server=cut,
                           where=f"the {label!r} calendar" if label else "the user's calendar",
                           include_cancelled=bool(include_cancelled), query=query)

    def action_read_calendar_event(self, event_id: str, time_zone=None) -> Dict[str, Any]:
        zone = cal.resolve_zone(time_zone)
        return cal.event_detail(self._raw_event(self._event(event_id)), zone)

    def action_find_meeting_times(self, attendees=None, duration_minutes=None, after=None, before=None,
                                  time_zone=None, day_start=None, day_end=None, include_weekends=None,
                                  max_results=None) -> Dict[str, Any]:
        search = cal.MeetingSearch.from_args(attendees, duration_minutes, after, before, time_zone,
                                             day_start, day_end, include_weekends, max_results)
        me = self._me_address()
        others = [a for a in search.attendees if a.lower() != me.lower()]
        body = {
            "schedules": [me, *others],
            "startTime": {"dateTime": cal.iso_utc(search.start)[:-1], "timeZone": "UTC"},
            "endTime": {"dateTime": cal.iso_utc(search.end)[:-1], "timeZone": "UTC"},
            "availabilityViewInterval": 15,
        }
        try:
            resp = self._request("POST", "/me/calendar/getSchedule", json_body=body, headers=_UTC)
        except Exception as exc:
            raise self._cal_error(exc) from exc
        if resp.status_code >= 400:
            from app.data_sources.clients.graph_drive_client import GraphHTTPError
            raise self._cal_error(GraphHTTPError(resp.url, resp.status_code, resp.text[:300]))
        answers = {str(s.get("scheduleId") or "").lower(): s for s in (resp.json().get("value") or [])}
        schedules = []
        for who in [me, *others]:
            info = answers.get(who.lower())
            row = Schedule(who=who, is_you=who == me)
            if info is None:
                row.error = "Microsoft returned no schedule for this address"
            elif info.get("error"):
                err = info["error"] or {}
                row.error = str(err.get("message") or err.get("responseCode") or "schedule not available")
            else:
                for item in info.get("scheduleItems") or []:
                    state = _SHOW_AS.get(str(item.get("status") or "").lower())
                    s, e = cal.server_time(item.get("start")), cal.server_time(item.get("end"))
                    if state in cal.BUSY_STATES and s and e:
                        row.busy.append((s, e))
            schedules.append(row)
        return search.result(schedules)

    # -- writes -------------------------------------------------------------

    @staticmethod
    def _graph_time(moment: datetime, zone: ZoneInfo) -> Dict[str, str]:
        local = moment.astimezone(zone).replace(tzinfo=None)
        return {"dateTime": local.isoformat(timespec="seconds"), "timeZone": cal.zone_name(zone)}

    @staticmethod
    def _invitees(addresses: Any, kind: str) -> List[dict]:
        return [{"emailAddress": {"address": a}, "type": kind} for a in cal.parse_attendees(addresses)]

    @staticmethod
    def _text_body(text: Any) -> dict:
        content = str(text or "")
        is_html = "<" in content and ">" in content and any(
            t in content.lower() for t in ("<p", "<br", "<div", "<b>", "<ul", "<a "))
        return {"contentType": "html" if is_html else "text", "content": content}

    def _written(self, ev: dict, zone: ZoneInfo, **extra) -> Dict[str, Any]:
        raw = self._raw_event(ev)
        row = cal.event_row(raw, zone)
        row.pop("my_response", None)
        out = {"event_id": raw.id, **{k: v for k, v in row.items() if k != "id"}}
        invited = [p.address for p in raw.attendees if p.address]
        if invited:
            out["attendees"] = invited
        out.update(extra)
        return out

    def action_create_calendar_event(self, subject: str, start: str, end=None, duration_minutes=None,
                                     time_zone=None, attendees=None, optional_attendees=None, location=None,
                                     body=None, online_meeting=False, all_day=False, show_as=None,
                                     calendar=None) -> Dict[str, Any]:
        from app.data_sources.clients.graph_drive_client import graph_write

        zone = cal.resolve_zone(time_zone)
        if not str(subject or "").strip():
            raise ActionError("subject is required.")
        begin = cal.parse_moment(start, zone, "start")
        if begin is None:
            raise ActionError("start is required.")
        finish = cal.parse_moment(end, zone, "end")
        payload: Dict[str, Any] = {"subject": str(subject).strip()}
        if all_day:
            first = begin.astimezone(zone).date()
            last = finish.astimezone(zone).date() if finish else first + timedelta(days=1)
            if last <= first:
                last = first + timedelta(days=1)
            payload.update({
                "isAllDay": True,
                "start": {"dateTime": f"{first.isoformat()}T00:00:00", "timeZone": cal.zone_name(zone)},
                "end": {"dateTime": f"{last.isoformat()}T00:00:00", "timeZone": cal.zone_name(zone)},
            })
        else:
            if finish is None:
                minutes = cal.clamp(duration_minutes, cal.DEFAULT_MEETING_MINUTES, 1, 14 * 24 * 60, "duration_minutes")
                finish = begin + timedelta(minutes=minutes)
            if finish <= begin:
                raise ActionError("end must be after start.")
            payload.update({"start": self._graph_time(begin, zone), "end": self._graph_time(finish, zone)})
        invitees = self._invitees(attendees, "required") + self._invitees(optional_attendees, "optional")
        if invitees:
            payload["attendees"] = invitees
        if location:
            payload["location"] = {"displayName": str(location)}
        if body:
            payload["body"] = self._text_body(body)
        if online_meeting:
            payload.update({"isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness"})
        if show_as:
            payload["showAs"] = str(show_as)
        picked = self._calendar(calendar)
        path = (f"/me/calendars/{urllib.parse.quote(str(picked['id']), safe='')}/events"
                if picked else "/me/events")
        ev = graph_write(self, "POST", path, payload, headers=_UTC)
        return self._written(ev, zone, invitations_sent=bool(invitees))

    def action_update_calendar_event(self, event_id: str, subject=None, start=None, end=None, time_zone=None,
                                     location=None, body=None, add_attendees=None,
                                     remove_attendees=None) -> Dict[str, Any]:
        from app.data_sources.clients.graph_drive_client import graph_write

        zone = cal.resolve_zone(time_zone)
        current = self._event(event_id)
        if current.get("isOrganizer") is False:
            raise ActionError("Only the organizer can change this meeting. To answer the invitation, "
                              "use respond_to_calendar_event.")
        patch: Dict[str, Any] = {}
        if subject is not None and str(subject).strip():
            patch["subject"] = str(subject).strip()
        if location is not None:
            patch["location"] = {"displayName": str(location)}
        if body is not None:
            patch["body"] = self._text_body(body)
        new_start, new_end = cal.parse_moment(start, zone, "start"), cal.parse_moment(end, zone, "end")
        if new_start or new_end:
            if current.get("isAllDay"):
                raise ActionError("This is an all-day event; changing its days is not supported here.")
            old_start, old_end = cal.server_time(current.get("start")), cal.server_time(current.get("end"))
            if new_start and not new_end and old_start and old_end:
                new_end = new_start + (old_end - old_start)
            new_start, new_end = new_start or old_start, new_end or old_end
            if not new_start or not new_end or new_end <= new_start:
                raise ActionError("end must be after start.")
            patch["start"] = self._graph_time(new_start, zone)
            patch["end"] = self._graph_time(new_end, zone)
        adding, removing = cal.parse_attendees(add_attendees), cal.parse_attendees(remove_attendees)
        if adding or removing:
            existing = list(current.get("attendees") or [])
            gone = {a.lower() for a in removing}
            known = {str(((a.get("emailAddress") or {}).get("address")) or "").lower() for a in existing}
            missing = [a for a in removing if a.lower() not in known]
            if missing:
                raise ActionError(f"Not invited to this event: {', '.join(missing)}.")
            kept = [{"emailAddress": a.get("emailAddress"), "type": a.get("type") or "required"}
                    for a in existing
                    if str(((a.get("emailAddress") or {}).get("address")) or "").lower() not in gone]
            kept += [{"emailAddress": {"address": a}, "type": "required"} for a in adding if a.lower() not in known]
            patch["attendees"] = kept
        if not patch:
            raise ActionError("Nothing to change: pass subject, start, end, location, body or attendees.")
        ev = graph_write(self, "PATCH", f"/me/events/{self._eid(event_id)}", patch, headers=_UTC)
        return self._written(ev or {**current, **patch}, zone, changed=sorted(patch))

    def action_respond_to_calendar_event(self, event_id: str, response: str, comment=None,
                                         send_response=True) -> Dict[str, Any]:
        from app.data_sources.clients.graph_drive_client import graph_write

        verb = _RESPOND_VERB.get(str(response or "").strip().lower())
        if verb is None:
            raise ActionError("response must be accept, tentative or decline.")
        current = self._event(event_id, select="id,subject,isOrganizer,organizer,start,end,responseStatus")
        if current.get("isOrganizer"):
            raise ActionError("The signed-in user organizes this event, so there is no invitation to answer.")
        payload: Dict[str, Any] = {"sendResponse": send_response is not False}
        if comment:
            payload["comment"] = str(comment)
        graph_write(self, "POST", f"/me/events/{self._eid(event_id)}/{verb}", payload)
        organizer = self._person(current.get("organizer")).label() if current.get("organizer") else None
        return {"event_id": current.get("id") or event_id, "subject": current.get("subject"),
                "response": {"accept": "accepted", "tentativelyAccept": "tentative", "decline": "declined"}[verb],
                "organizer_notified": payload["sendResponse"], "organizer": organizer}

    def action_cancel_calendar_event(self, event_id: str, comment=None) -> Dict[str, Any]:
        from app.data_sources.clients.graph_drive_client import graph_write

        current = self._event(event_id, select="id,subject,isOrganizer,attendees,start,end,isCancelled")
        if current.get("isOrganizer") is False:
            raise ActionError("Only the organizer can cancel this meeting. To leave it, decline it with "
                              "respond_to_calendar_event.")
        attendees = [a for a in current.get("attendees") or []
                     if ((a.get("emailAddress") or {}).get("address"))]
        if attendees:
            payload = {"comment": str(comment)} if comment else {}
            graph_write(self, "POST", f"/me/events/{self._eid(event_id)}/cancel", payload)
            how = "cancelled for every attendee"
        else:
            graph_write(self, "DELETE", f"/me/events/{self._eid(event_id)}")
            how = "deleted (it had no attendees)"
        return {"event_id": current.get("id") or event_id, "subject": current.get("subject"),
                "cancelled": True, "how": how,
                "attendees_notified": [((a.get("emailAddress") or {}).get("address")) for a in attendees]}
