"""The Outlook calendar as Microsoft Graph v1.0 serves it to a signed-in user.

Plug into ``FakeM365`` with ``fake.calendar = FakeCalendar(fake._need)``; the
router then sends calendar paths here (``fake.meetings`` keeps serving
``/me/calendarView`` when no calendar is plugged in).

Documented behaviour it implements:

- ``/me/calendarView`` and ``/me/calendars/{id}/calendarView`` need
  ``startDateTime`` and ``endDateTime``, return the occurrences that overlap the
  window (a recurring series already expanded: each occurrence has
  ``type: occurrence`` and a ``seriesMasterId``), honour
  ``$orderby=start/dateTime``, page with ``$top`` + ``@odata.nextLink``;
- times come back in UTC only when asked with ``Prefer: outlook.timezone="UTC"``;
  without it they come back in the mailbox's zone (Pacific here), so a client
  that forgets the header reads every time 7-8 hours off;
- all-day events are floating: midnight to midnight of their dates in
  whatever zone the response is in;
- ``POST /me/calendar/getSchedule`` returns one ``scheduleInformation`` per
  requested address (``scheduleItems`` with ``status`` = the event's showAs),
  and an ``error`` for an address it cannot resolve;
- reads need Calendars.ReadBasic / Calendars.Read / Calendars.ReadWrite; every
  write needs Calendars.ReadWrite; accept / decline / tentativelyAccept answer
  400 for the organizer; cancel answers 400 for anyone but the organizer.

Every write is appended to ``self.writes``.
"""
from __future__ import annotations

import itertools
import json
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import httpx

ME_ADDRESS = "dana@contoso.test"
ME_NAME = "Dana Analyst"
MAILBOX_ZONE = ZoneInfo("America/Los_Angeles")
_READ = ("Calendars.ReadBasic", "Calendars.Read", "Calendars.ReadWrite")


def _fmt(moment: datetime, zone) -> Dict[str, str]:
    local = moment.astimezone(zone).replace(tzinfo=None)
    name = "UTC" if zone is timezone.utc else "Pacific Standard Time"
    return {"dateTime": local.strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": name}


def _parse_dt(obj: Dict[str, str]) -> datetime:
    """A request ``dateTimeTimeZone`` (IANA, Windows Pacific or UTC) as aware UTC."""
    raw = obj["dateTime"].split(".")[0]
    tz = obj.get("timeZone") or "UTC"
    zone = (timezone.utc if tz.upper() == "UTC" else
            MAILBOX_ZONE if tz == "Pacific Standard Time" else ZoneInfo(tz))
    return datetime.fromisoformat(raw).replace(tzinfo=zone).astimezone(timezone.utc)


def _q_time(value: str) -> datetime:
    v = value.replace("Z", "+00:00")
    moment = datetime.fromisoformat(v)
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


class FakeCalendar:
    def __init__(self, need, now: Optional[datetime] = None, *, scenario: bool = True):
        self._need = need
        self.now = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0)
        self._ids = itertools.count(1)
        self.writes: List[Dict[str, Any]] = []
        self.requests: List[str] = []
        self.calendars = [
            {"id": "cal-main+/A==", "name": "Calendar", "isDefaultCalendar": True, "canEdit": True},
            {"id": "cal-team+/B==", "name": "Team Planning", "isDefaultCalendar": False, "canEdit": True},
        ]
        self.events: List[Dict[str, Any]] = []
        #: Other people's busy times, for getSchedule: address -> [(start, end, status)].
        self.directory: Dict[str, List[Tuple[datetime, datetime, str]]] = {}
        if scenario:
            self._scenario()

    # ------------------------------------------------------------ building

    def add(self, subject: str, start: datetime, minutes: int = 60, *, calendar: str = "cal-main+/A==",
            attendees: Sequence[Tuple[str, str, str]] = (), organizer: Tuple[str, str] = (ME_NAME, ME_ADDRESS),
            show_as: str = "busy", location: str = "", body: str = "", cancelled: bool = False,
            all_day_days: int = 0, series: Optional[str] = None, online: bool = False,
            my_response: Optional[str] = None) -> Dict[str, Any]:
        """One occurrence. ``attendees``: (name, address, response).
        ``all_day_days`` > 0 makes it an all-day event spanning that many dates
        starting at ``start``'s date."""
        n = next(self._ids)
        end = start + timedelta(minutes=minutes)
        is_organizer = organizer[1].lower() == ME_ADDRESS
        ev = {
            "id": f"AAMkAG{n}/ev+{n}==",
            "subject": subject,
            "isAllDay": bool(all_day_days),
            "location": {"displayName": location},
            "organizer": {"emailAddress": {"name": organizer[0], "address": organizer[1]}},
            "attendees": [{"type": "required", "status": {"response": r, "time": "0001-01-01T00:00:00Z"},
                           "emailAddress": {"name": nm, "address": ad}} for nm, ad, r in attendees],
            "responseStatus": {"response": my_response or ("organizer" if is_organizer else "notResponded")},
            "showAs": show_as,
            "isCancelled": cancelled,
            "isOrganizer": is_organizer,
            "type": "occurrence" if series else "singleInstance",
            "seriesMasterId": series,
            "isOnlineMeeting": online,
            "onlineMeeting": {"joinUrl": f"https://teams.microsoft.com/l/meetup-join/{n}"} if online else None,
            "webLink": f"https://outlook.office365.com/owa/?itemid=ev{n}&exvsurl=1",
            "bodyPreview": body[:255],
            "body": {"contentType": "html", "content": f"<html><body><p>{body}</p></body></html>"},
            "sensitivity": "normal",
            "categories": [],
            "_calendar": calendar,
            "_all_day": all_day_days,
        }
        if all_day_days:
            day = start.date()
            ev["_date_start"], ev["_date_end"] = day, day + timedelta(days=all_day_days)
            # Floating: the span a reader sees is the dates, in their own zone.
            start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
            end = start + timedelta(days=all_day_days)
        ev["_start"], ev["_end"] = start, end
        self.events.append(ev)
        return ev

    def _scenario(self) -> None:
        day = self.now.replace(hour=0, minute=0) + timedelta(days=1)
        self.add("Quarterly planning", day + timedelta(hours=16), 90, location="Room 4",
                 attendees=[("Omer Finance", "omer@contoso.test", "accepted"),
                            ("Lee Ops", "lee@contoso.test", "tentativelyAccepted"),
                            ("Ava Partner", "ava@partner.test", "declined")],
                 body="Agenda: Q4 targets, hiring plan, budget.", online=True)
        self.add("Vendor call", day + timedelta(hours=19), 30, organizer=("Omer Finance", "omer@contoso.test"),
                 attendees=[(ME_NAME, ME_ADDRESS, "none")], my_response="notResponded")
        self.add("Focus time", day + timedelta(days=1, hours=17), 120, show_as="busy")
        self.add("Lunch with Lee", day + timedelta(days=1, hours=20), 60, show_as="tentative")
        self.add("Cancelled sync", day + timedelta(days=2, hours=17), 30, cancelled=True, show_as="free")
        self.add("Company holiday", day + timedelta(days=3), all_day_days=1, show_as="free")
        series = "AAMkAG-series/weekly+=="
        for week in range(4):
            self.add("Weekly 1:1", day + timedelta(days=7 * week, hours=22), 30, series=series,
                     attendees=[("Lee Ops", "lee@contoso.test", "accepted")])
        self.add("Sprint review", day + timedelta(days=2, hours=18), 60, calendar="cal-team+/B==")
        self.add("Last week retro", day - timedelta(days=6, hours=-17), 60)
        self.directory["omer@contoso.test"] = [
            (day + timedelta(hours=15), day + timedelta(hours=16, minutes=30), "busy"),
            (day + timedelta(days=1, hours=16), day + timedelta(days=1, hours=17), "oof"),
        ]
        self.directory["lee@contoso.test"] = [
            (day + timedelta(hours=17), day + timedelta(hours=18), "tentative"),
            (day + timedelta(hours=18), day + timedelta(hours=19), "free"),
        ]

    # ------------------------------------------------------------- helpers

    @staticmethod
    def _json(status: int, body: Any = None) -> httpx.Response:
        return httpx.Response(status) if body is None else httpx.Response(status, json=body)

    @staticmethod
    def _err(status: int, code: str, message: str) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": code, "message": message}})

    def visible(self, start: datetime, end: datetime, calendar: Optional[str] = None) -> List[Dict[str, Any]]:
        rows = [e for e in self.events if e["_start"] < end and e["_end"] > start
                and (calendar is None or e["_calendar"] == calendar)]
        return sorted(rows, key=lambda e: (e["_start"], e["id"]))

    def _zone(self, request: httpx.Request):
        prefer = request.headers.get("prefer", "")
        return timezone.utc if 'outlook.timezone="UTC"' in prefer else MAILBOX_ZONE

    def public(self, ev: Dict[str, Any], zone) -> Dict[str, Any]:
        out = {k: v for k, v in ev.items() if not k.startswith("_")}
        if ev["_all_day"]:
            # Floating dates: midnight of each date in the response's zone.
            out["start"] = {"dateTime": f"{ev['_date_start'].isoformat()}T00:00:00.0000000",
                            "timeZone": "UTC" if zone is timezone.utc else "Pacific Standard Time"}
            out["end"] = {"dateTime": f"{ev['_date_end'].isoformat()}T00:00:00.0000000",
                          "timeZone": "UTC" if zone is timezone.utc else "Pacific Standard Time"}
        else:
            out["start"], out["end"] = _fmt(ev["_start"], zone), _fmt(ev["_end"], zone)
        return out

    def _event(self, eid: str) -> Optional[Dict[str, Any]]:
        return next((e for e in self.events if e["id"] == eid), None)

    # -------------------------------------------------------------- router

    def handles(self, path: str) -> bool:
        return (path in ("/me/calendarView", "/me/calendars", "/me/events", "/me/calendar/getSchedule")
                or path.startswith(("/me/calendars/", "/me/events/")))

    def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: C901 - a router
        raw = request.url.raw_path.decode().split("?", 1)[0]
        raw = raw.split("/v1.0", 1)[1] if "/v1.0" in raw else raw
        q = dict(urllib.parse.parse_qsl(request.url.query.decode()))
        method = request.method
        self.requests.append(f"{method} {raw}")
        body = json.loads(request.content) if request.content else {}
        zone = self._zone(request)

        if method == "GET":
            if (r := self._need(request, *_READ)):
                return r
        elif (r := self._need(request, "Calendars.ReadWrite")) and raw != "/me/calendar/getSchedule":
            return r

        if raw == "/me/calendars" and method == "GET":
            return self._json(200, {"value": self.calendars})
        m = re.fullmatch(r"/me(?:/calendars/([^/]+))?/calendarView", raw)
        if m and method == "GET":
            cal_id = urllib.parse.unquote(m.group(1)) if m.group(1) else "cal-main+/A=="
            if not any(c["id"] == cal_id for c in self.calendars):
                return self._err(404, "ErrorItemNotFound", "calendar")
            if "startDateTime" not in q or "endDateTime" not in q:
                return self._err(400, "ErrorInvalidParameter", "startDateTime and endDateTime are required")
            rows = self.visible(_q_time(q["startDateTime"]), _q_time(q["endDateTime"]), cal_id)
            if "desc" in q.get("$orderby", ""):
                rows.reverse()
            top, skip = min(int(q.get("$top", 10)), 1000), int(q.get("$skip", 0))
            out: Dict[str, Any] = {"value": [self.public(e, zone) for e in rows[skip: skip + top]]}
            if skip + top < len(rows):
                q["$skip"] = str(skip + top)
                base = f"/me/calendars/{m.group(1)}/calendarView" if m.group(1) else "/me/calendarView"
                out["@odata.nextLink"] = f"https://graph.microsoft.com/v1.0{base}?" + urllib.parse.urlencode(q)
            return self._json(200, out)
        if raw == "/me/calendar/getSchedule" and method == "POST":
            if (r := self._need(request, *_READ)):
                return r
            start, end = _parse_dt(body["startTime"]), _parse_dt(body["endTime"])
            value = []
            for address in body.get("schedules") or []:
                key = address.lower()
                if key == ME_ADDRESS:
                    items = [(e["_start"], e["_end"], e["showAs"]) for e in self.events
                             if e["_calendar"] == "cal-main+/A==" and not e["isCancelled"]]
                elif key in self.directory:
                    items = self.directory[key]
                else:
                    value.append({"scheduleId": address, "availabilityView": "",
                                  "error": {"message": "The specified user could not be found.",
                                            "responseCode": "ErrorMailRecipientNotFound"}})
                    continue
                value.append({"scheduleId": address, "availabilityView": "0", "scheduleItems": [
                    {"isPrivate": False, "status": status, "start": _fmt(s, zone), "end": _fmt(e, zone)}
                    for s, e, status in items if s < end and e > start]})
            return self._json(200, {"value": value})
        if raw in ("/me/events",) or re.fullmatch(r"/me/calendars/[^/]+/events", raw):
            if method != "POST":
                return self._err(405, "MethodNotAllowed", raw)
            cal_id = urllib.parse.unquote(raw.split("/")[3]) if raw.startswith("/me/calendars/") else "cal-main+/A=="
            start, end = _parse_dt(body["start"]), _parse_dt(body["end"])
            ev = self.add(body.get("subject") or "", start, int((end - start).total_seconds() // 60),
                          calendar=cal_id, location=(body.get("location") or {}).get("displayName", ""),
                          attendees=[(a["emailAddress"].get("name", ""), a["emailAddress"]["address"], "none")
                                     for a in body.get("attendees") or []],
                          show_as=body.get("showAs") or "busy", online=bool(body.get("isOnlineMeeting")))
            if body.get("isAllDay"):
                ev.update({"isAllDay": True, "_all_day": (end - start).days,
                           "_date_start": datetime.fromisoformat(body["start"]["dateTime"]).date(),
                           "_date_end": datetime.fromisoformat(body["end"]["dateTime"]).date()})
            for a, sent in zip(ev["attendees"], body.get("attendees") or []):
                a["type"] = sent.get("type") or "required"
            self.writes.append({"op": "create", "id": ev["id"], "subject": ev["subject"],
                                "start": body["start"], "end": body["end"],
                                "attendees": [a["emailAddress"]["address"] for a in ev["attendees"]],
                                "calendar": cal_id, "body": body})
            return self._json(201, self.public(ev, zone))
        m = re.fullmatch(r"/me/events/([^/]+)(?:/(accept|tentativelyAccept|decline|cancel))?", raw)
        if m:
            eid, verb = urllib.parse.unquote(m.group(1)), m.group(2)
            ev = self._event(eid)
            if ev is None:
                return self._err(404, "ErrorItemNotFound", "The specified object was not found in the store.")
            if method == "GET" and not verb:
                return self._json(200, self.public(ev, zone))
            if method == "PATCH" and not verb:
                changes = dict(body)
                for key in ("subject", "location", "body", "attendees", "showAs"):
                    if key in body:
                        ev[key] = body[key]
                if "attendees" in body:
                    for a in ev["attendees"]:
                        a.setdefault("status", {"response": "none"})
                if "start" in body:
                    ev["_start"] = _parse_dt(body["start"])
                if "end" in body:
                    ev["_end"] = _parse_dt(body["end"])
                self.writes.append({"op": "update", "id": eid, "changes": changes})
                return self._json(200, self.public(ev, zone))
            if method == "DELETE" and not verb:
                self.events.remove(ev)
                self.writes.append({"op": "delete", "id": eid})
                return httpx.Response(204)
            if verb in ("accept", "tentativelyAccept", "decline") and method == "POST":
                if ev["isOrganizer"]:
                    return self._err(400, "ErrorInvalidRequest", "You can't respond to this meeting because you're the meeting organizer.")
                ev["responseStatus"] = {"response": {"accept": "accepted", "tentativelyAccept": "tentativelyAccepted",
                                                     "decline": "declined"}[verb]}
                self.writes.append({"op": verb, "id": eid, "comment": body.get("comment"),
                                    "sendResponse": body.get("sendResponse", True)})
                return httpx.Response(202)
            if verb == "cancel" and method == "POST":
                if not ev["isOrganizer"]:
                    return self._err(400, "ErrorAccessDenied",
                                     "Your request can't be completed. You need to be an organizer to cancel a meeting.")
                ev["isCancelled"] = True
                self.events.remove(ev)
                self.writes.append({"op": "cancel", "id": eid, "comment": body.get("comment")})
                return httpx.Response(202)
        return self._err(404, "NotImplementedInFake", f"{method} {raw}")
