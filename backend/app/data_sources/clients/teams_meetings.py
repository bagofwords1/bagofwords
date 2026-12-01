"""Teams meeting transcripts over Microsoft Graph, read live as the signed-in user.

Two read actions on the Teams connection, switched off until a connection admin
turns them on (they need three more Microsoft permissions, with admin consent):

  list_meetings            -> the user's Teams meetings in a time window, from
                              their calendar, each with whether a transcript exists
  read_meeting_transcript  -> one transcript as ``[hh:mm:ss] Speaker: text`` lines,
                              paged by character offset

Graph has no "list my transcripts" call for a signed-in user, so discovery goes
through the calendar:

  /me/calendarView                                  online meetings in the window
  /me/onlineMeetings?$filter=JoinWebUrl eq '<url>'  the meeting behind a join link
  /me/onlineMeetings/{id}/transcripts               its transcripts
  /me/onlineMeetings/{id}/transcripts/{t}/content   the transcript itself (WebVTT)

A recurring series is ONE online meeting, so its transcripts cover every
occurrence; each is matched to the occurrence it was recorded in by time.

Nothing is stored: the transcript is read for the call and handed to the agent.
"""
from __future__ import annotations

import base64
import binascii
import html
import logging
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.data_sources.clients.connector_actions import ActionError

logger = logging.getLogger(__name__)

#: Delegated Microsoft Graph permissions both transcript actions need. The
#: first of each tuple is the one an admin grants; the others also satisfy it.
TRANSCRIPT_SCOPES: Tuple[Tuple[str, ...], ...] = (
    ("Calendars.Read", "Calendars.ReadWrite"),
    ("OnlineMeetings.Read", "OnlineMeetings.ReadWrite"),
    ("OnlineMeetingTranscript.Read.All",),
)

DEFAULT_WINDOW_DAYS = 14
MAX_WINDOW_DAYS = 90
DEFAULT_MAX_MEETINGS = 25
MAX_MEETINGS = 100
_CALENDAR_PAGE = 50
_CALENDAR_PAGES = 10
_WORKERS = 6
DEFAULT_TRANSCRIPT_CHARS = 40_000
MAX_TRANSCRIPT_CHARS = 100_000
# A transcript belongs to the occurrence whose time span (widened by these
# margins: transcription may start early, and meetings overrun) holds its start.
_EARLY = timedelta(minutes=30)
_LATE = timedelta(hours=4)

_ID_PREFIX = "meeting:"

_ADMIN_OFF = (
    "Your organization's Teams admin has turned off access to meeting transcripts "
    "for apps (Graph access to transcripts), so no transcript can be read."
)


# --------------------------------------------------------------------- ids


def _b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).rstrip(b"=").decode()


def _unb64(value: str) -> str:
    padded = (value + "=" * (-len(value) % 4)).encode()
    return base64.b64decode(padded, altchars=b"-_", validate=True).decode()


def transcript_id(meeting_id: str, transcript: str) -> str:
    """``meeting:<meeting>/<transcript>``, both parts URL-safe base64.

    Graph meeting and transcript ids are base64 themselves and may contain
    ``/``, so they are encoded to keep the split unambiguous."""
    return f"{_ID_PREFIX}{_b64(meeting_id)}/{_b64(transcript)}"


def parse_transcript_id(value: str) -> Tuple[str, str]:
    raw = str(value or "").strip()
    rest = raw[len(_ID_PREFIX):] if raw.startswith(_ID_PREFIX) else ""
    parts = rest.split("/")
    if len(parts) == 2 and all(parts):
        try:
            return _unb64(parts[0]), _unb64(parts[1])
        except (ValueError, UnicodeDecodeError, binascii.Error):
            pass
    raise ActionError(
        f"{raw!r} is not a meeting transcript id. Pass a transcript id exactly as "
        "list_meetings returns it (it starts with 'meeting:')."
    )


# ------------------------------------------------------------------ times


def graph_time(value: Any) -> Optional[datetime]:
    """An aware UTC datetime from a Graph timestamp or ``{dateTime, timeZone}``.

    Graph writes seven fractional digits (``2026-11-20T09:00:00.0000000``),
    which ``fromisoformat`` does not accept on every Python version."""
    if isinstance(value, dict):
        value = value.get("dateTime")
    if not value:
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1]
    offset = ""
    m = re.search(r"([+-]\d{2}:\d{2})$", text)
    if m:
        offset, text = m.group(1), text[: m.start()]
    if "." in text:
        head, frac = text.split(".", 1)
        text = f"{head}.{(frac + '000000')[:6]}"
    try:
        moment = datetime.fromisoformat(text + offset)
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _bound(value: Optional[str], name: str) -> Optional[datetime]:
    if value is None or not str(value).strip():
        return None
    moment = graph_time(str(value).strip())
    if moment is None:
        raise ActionError(f"Unrecognised {name} {value!r}: use ISO-8601, e.g. 2026-10-05 or 2026-10-05T06:00:00Z.")
    return moment


# ------------------------------------------------------------- transcript


_TIMING = re.compile(r"^\s*(\d{1,2}:)?(\d{1,2}):(\d{2})(?:[.,]\d+)?\s+-->")
_VOICE = re.compile(r"<v(?:\.[^\s>]*)?\s+([^>]*)>")
_TAG = re.compile(r"</?[^>]+>")


def _cue_seconds(timing_line: str) -> int:
    m = _TIMING.match(timing_line)
    if not m:
        return 0
    hours = int((m.group(1) or "0:")[:-1])
    return hours * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def _clock(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def parse_vtt(text: str) -> List[Dict[str, Any]]:
    """WebVTT cues as ``[{start, speaker, text}]`` (start in whole seconds).

    Cue ids, ``NOTE`` / ``STYLE`` blocks and styling tags are dropped; a voice
    tag (``<v Dana Cohen>``) becomes the speaker. Consecutive cues from the
    same speaker are merged into one line that keeps the first start time."""
    cues: List[Dict[str, Any]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", (text or "").replace("﻿", ""))
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        timing = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing is None:
            continue  # WEBVTT header, NOTE, STYLE, REGION
        body = " ".join(lines[timing + 1:])
        voice = _VOICE.search(body)
        speaker = html.unescape(voice.group(1).strip()) if voice else None
        words = " ".join(html.unescape(_TAG.sub("", body)).split())
        if not words:
            continue
        start = _cue_seconds(lines[timing])
        if cues and cues[-1]["speaker"] == speaker:
            cues[-1]["text"] += " " + words
        else:
            cues.append({"start": start, "speaker": speaker, "text": words})
    return cues


def render_transcript(cues: List[Dict[str, Any]]) -> str:
    out = []
    for cue in cues:
        who = f"{cue['speaker']}: " if cue.get("speaker") else ""
        out.append(f"[{_clock(cue['start'])}] {who}{cue['text']}")
    return "\n".join(out)


def _is_status(exc: Exception, status: int) -> bool:
    return getattr(exc, "status_code", None) == status


def _transcripts_disabled(exc: Exception) -> bool:
    return _is_status(exc, 403) and "GraphAccessToTranscriptsDisabled" in str(exc)


# ------------------------------------------------------------------ mixin


class TeamsMeetingsMixin:
    """Meeting discovery and transcript reads for :class:`GraphTeamsClient`.

    Uses the client's ``_get`` / ``_get_bytes`` (throttling, auth) and nothing
    else, so it reads with exactly the signed-in user's access."""

    def _meetings_state(self) -> Dict[str, Any]:
        state = getattr(self, "_meetings_cache", None)
        if state is None:
            state = {"by_url": {}, "transcripts": {}}
            self._meetings_cache = state
        return state

    # -- discovery ----------------------------------------------------------

    def _calendar_meetings(self, start: datetime, end: datetime) -> List[dict]:
        """Online-meeting events (occurrences expanded) in [start, end), newest first."""
        params = {
            "startDateTime": _iso(start),
            "endDateTime": _iso(end),
            "$select": "id,subject,start,end,organizer,attendees,isOnlineMeeting,onlineMeeting,webLink,isCancelled",
            "$orderby": "start/dateTime desc",
            "$top": str(_CALENDAR_PAGE),
        }
        url: Optional[str] = "/me/calendarView?" + urllib.parse.urlencode(params)
        rows: List[dict] = []
        pages = 0
        while url and pages < _CALENDAR_PAGES:
            data = self._get(url, headers={"Prefer": 'outlook.timezone="UTC"'})
            pages += 1
            for ev in data.get("value") or []:
                join = ((ev.get("onlineMeeting") or {}).get("joinUrl") or "").strip()
                if not join or ev.get("isCancelled"):
                    continue
                rows.append({**ev, "_join": join})
            url = data.get("@odata.nextLink")
        return rows

    def _online_meeting_id(self, join_url: str) -> Optional[str]:
        """The online meeting behind a join link, or None when Graph has none
        the user can read (e.g. a meeting hosted by another organization)."""
        cache = self._meetings_state()["by_url"]
        if join_url in cache:
            return cache[join_url]
        literal = join_url.replace("'", "''")
        query = urllib.parse.quote(f"JoinWebUrl eq '{literal}'", safe="")
        try:
            found = self._get(f"/me/onlineMeetings?$filter={query}").get("value") or []
        except Exception as exc:
            if _is_status(exc, 403) or _is_status(exc, 404) or _is_status(exc, 400):
                logger.info("teams meetings: join link not resolvable for this user: %s", exc)
                cache[join_url] = None
                return None
            raise
        cache[join_url] = (found[0].get("id") if found else None)
        return cache[join_url]

    def _meeting_transcripts(self, meeting_id: str) -> List[dict]:
        cache = self._meetings_state()["transcripts"]
        if meeting_id in cache:
            return cache[meeting_id]
        mid = urllib.parse.quote(meeting_id, safe="")
        try:
            rows = self._get(f"/me/onlineMeetings/{mid}/transcripts").get("value") or []
        except Exception as exc:
            if _transcripts_disabled(exc):
                raise ActionError(_ADMIN_OFF) from exc
            if _is_status(exc, 404):
                rows = []
            else:
                raise
        rows = sorted(rows, key=lambda t: graph_time(t.get("createdDateTime")) or datetime.min.replace(tzinfo=timezone.utc))
        cache[meeting_id] = rows
        return rows

    def list_meetings(
        self,
        after: Optional[str] = None,
        before: Optional[str] = None,
        query: Optional[str] = None,
        max_results: Optional[int] = None,
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        end = _bound(before, "before") or now
        start = _bound(after, "after") or (end - timedelta(days=DEFAULT_WINDOW_DAYS))
        if start >= end:
            raise ActionError("`after` must be earlier than `before`.")
        if end - start > timedelta(days=MAX_WINDOW_DAYS):
            raise ActionError(f"The window is at most {MAX_WINDOW_DAYS} days; narrow `after` / `before`.")
        limit = max(1, min(int(max_results or DEFAULT_MAX_MEETINGS), MAX_MEETINGS))

        events = self._calendar_meetings(start, end)
        needle = (query or "").strip().lower()
        if needle:
            def haystack(ev: dict) -> str:
                org = ((ev.get("organizer") or {}).get("emailAddress") or {})
                people = [((a.get("emailAddress") or {}).get("name") or "") for a in ev.get("attendees") or []]
                return " ".join([ev.get("subject") or "", org.get("name") or "", *people]).lower()
            events = [ev for ev in events if all(w in haystack(ev) for w in needle.split())]
        more = len(events) > limit
        events = events[:limit]

        # Only meetings that have started can have a transcript.
        started = {ev["_join"] for ev in events if (graph_time(ev.get("start")) or now) <= now}

        def resolve(join: str) -> Tuple[str, Optional[str], List[dict], Optional[str]]:
            try:
                meeting_id = self._online_meeting_id(join)
                if not meeting_id:
                    return join, None, [], "hosted by another organization, or not readable by you"
                return join, meeting_id, self._meeting_transcripts(meeting_id), None
            except ActionError:
                raise
            except Exception as exc:  # one unreadable meeting must not hide the rest
                logger.warning("teams meetings: transcripts unreadable: %s", exc)
                return join, None, [], "could not be checked"

        resolved: Dict[str, Tuple[Optional[str], List[dict], Optional[str]]] = {}
        if started:
            with ThreadPoolExecutor(max_workers=min(_WORKERS, len(started))) as pool:
                for join, meeting_id, transcripts, problem in pool.map(resolve, sorted(started)):
                    resolved[join] = (meeting_id, transcripts, problem)

        meetings = []
        for ev in events:
            ev_start, ev_end = graph_time(ev.get("start")), graph_time(ev.get("end"))
            meeting_id, transcripts, problem = resolved.get(ev["_join"], (None, [], None))
            mine = []
            if meeting_id and ev_start and ev_end:
                lo, hi = ev_start - _EARLY, ev_end + _LATE
                for t in transcripts:
                    created = graph_time(t.get("createdDateTime"))
                    if created is not None and lo <= created <= hi:
                        mine.append(t)
            organizer = ((ev.get("organizer") or {}).get("emailAddress") or {})
            attendees = [((a.get("emailAddress") or {}).get("name") or (a.get("emailAddress") or {}).get("address"))
                         for a in ev.get("attendees") or []]
            row: Dict[str, Any] = {
                "subject": ev.get("subject") or "(no subject)",
                "start": _iso(ev_start),
                "end": _iso(ev_end),
                "organizer": organizer.get("name") or organizer.get("address"),
                "attendees": [a for a in attendees if a][:15],
                "attendee_count": len(attendees),
                "has_transcript": bool(mine),
                "transcript_ids": [transcript_id(meeting_id, t["id"]) for t in mine if t.get("id")],
                "link": ev.get("webLink") or ev["_join"],
            }
            if ev["_join"] not in started:
                row["status"] = "not started yet"
            elif problem:
                row["status"] = f"transcript {problem}"
            elif not mine:
                row["status"] = "no transcript (transcription was not started)"
            meetings.append(row)

        note = (
            f"{len(meetings)} Teams meeting(s) from {_iso(start)} to {_iso(end)}, newest first."
            + (" More meetings match: narrow the window or `query`, or raise max_results." if more else "")
            + " Read one with read_meeting_transcript, passing a transcript id from transcript_ids."
        )
        return {"meetings": meetings, "window": {"after": _iso(start), "before": _iso(end)},
                "truncated": more, "note": note}

    # -- reading ------------------------------------------------------------

    def read_meeting_transcript(
        self,
        transcript_id: str,
        offset: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> str:
        meeting_id, tid = parse_transcript_id(transcript_id)
        start_at = max(0, int(offset or 0))
        size = max(1000, min(int(max_chars or DEFAULT_TRANSCRIPT_CHARS), MAX_TRANSCRIPT_CHARS))
        mid = urllib.parse.quote(meeting_id, safe="")
        t = urllib.parse.quote(tid, safe="")
        try:
            meeting = self._get(f"/me/onlineMeetings/{mid}?$select=subject,startDateTime,endDateTime,joinWebUrl")
            raw = self._get_bytes(f"/me/onlineMeetings/{mid}/transcripts/{t}/content?$format=text/vtt")
        except Exception as exc:
            if _transcripts_disabled(exc):
                raise ActionError(_ADMIN_OFF) from exc
            if _is_status(exc, 404):
                raise ActionError("That transcript no longer exists (or the meeting has expired).") from exc
            if _is_status(exc, 403):
                raise ActionError(
                    "Microsoft refused to read this transcript for you: the meeting may be hosted by "
                    "another organization, or you may not be allowed to see its transcript."
                ) from exc
            raise
        cues = parse_vtt(raw.decode("utf-8", errors="replace"))
        body = render_transcript(cues)
        speakers = list(dict.fromkeys(c["speaker"] for c in cues if c.get("speaker")))
        window = body[start_at:start_at + size]
        end_at = start_at + len(window)
        if end_at < len(body):
            cut = window.rfind("\n")
            if cut > 0:
                window = window[:cut]
                end_at = start_at + cut + 1

        header = [
            f"Teams meeting transcript: {meeting.get('subject') or '(no subject)'}",
            f"When: {_iso(graph_time(meeting.get('startDateTime'))) or '?'} to {_iso(graph_time(meeting.get('endDateTime'))) or '?'}",
            f"Link: {meeting.get('joinWebUrl') or ''}",
        ]
        if speakers:
            header.append(f"Speakers: {', '.join(speakers)}")
        elif cues:
            header.append("Speaker names are turned off for transcripts in this organization.")
        if not cues:
            header.append("The transcript is empty.")
        header.append(f"Characters {start_at}-{end_at} of {len(body)}.")
        footer = ""
        if end_at < len(body):
            footer = f"\n\nINCOMPLETE: call read_meeting_transcript again with offset={end_at} for the rest."
        return "\n".join(header) + "\n\n" + window + footer
