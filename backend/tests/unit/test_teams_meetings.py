"""Teams meeting transcripts: find meetings and read transcripts live, as the user.

The contract, independent of any one calendar:

* list_meetings returns exactly the user's online, not-cancelled meetings that
  overlap the window, newest first, across every calendar page; ``query``
  keeps the ones whose subject, organizer or attendees hold every word;
* every transcript id a meeting lists reads back as THAT occurrence's
  transcript (a recurring series is one online meeting, so its transcripts are
  told apart by time), and a meeting that has not started, has no transcript,
  or is hosted by another organization says so instead of listing one;
* a transcript reads as ``[hh:mm:ss] Speaker: text`` lines: cue ids, NOTE
  blocks and styling tags never surface, entities are decoded, consecutive
  lines of one speaker are merged; with speaker names turned off it says so;
* paging a transcript by offset returns every line exactly once, cut only at
  line ends, for any page size;
* without the permissions, nothing reaches Microsoft and the refusal names
  them; a tenant that turned transcript access off gets a plain explanation;
* ids round-trip although Graph ids contain ``/`` and ``+``; anything else is
  refused with guidance.

Microsoft Graph is replaced by ``FakeM365`` (meetings in
``tests/mocks/fake_teams_meetings.py``), which enforces the delegated scopes and
the documented calendar / onlineMeetings / transcripts behaviour.
"""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest

from app.data_sources.clients.graph_teams_client import GraphTeamsClient
from app.data_sources.clients.teams_meetings import parse_transcript_id
from tests.mocks.fake_microsoft365 import FakeM365, make_token

pytestmark = pytest.mark.unit

SCOPES = ["Chat.Read", "Calendars.Read", "OnlineMeetings.Read", "OnlineMeetingTranscript.Read.All"]


def _client(fake: FakeM365, scopes=SCOPES) -> GraphTeamsClient:
    c = GraphTeamsClient(access_token=make_token(scopes))
    c._user_token_provided = True
    c._http = httpx.Client(transport=httpx.MockTransport(fake))
    return c


def _ok(result: dict):
    assert result["success"], result.get("error")
    return result["data"]


def _list(client, **args):
    return _ok(client.call_tool("list_meetings", args))


def _read(client, transcript_id, **args):
    return _ok(client.call_tool("read_meeting_transcript", {"transcript_id": transcript_id, **args}))


def _iso(moment) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _expected_rows(fake, start, end):
    return [e for e in fake.meetings.visible_events(start, end) if e["isOnlineMeeting"] and not e["isCancelled"]]


def _line(speaker, text) -> str:
    return f"{speaker}: {text}" if speaker else text


# ------------------------------------------------------------- listing


@pytest.mark.parametrize("days_back, days_span", [(14, 14), (40, 40), (20, 5)])
def test_listing_returns_exactly_the_online_meetings_in_the_window_newest_first(days_back, days_span):
    fake = FakeM365()
    now = fake.meetings.now
    start, end = now - timedelta(days=days_back), now - timedelta(days=days_back - days_span) + timedelta(days=2)
    data = _list(_client(fake), after=_iso(start), before=_iso(end), max_results=100)
    expected = _expected_rows(fake, start, end)
    assert [(m["subject"], m["start"]) for m in data["meetings"]] == [
        (e["subject"], _iso(e["_start"])) for e in expected]
    assert data["truncated"] is False


@pytest.mark.parametrize("n_extra, max_results", [(0, 3), (120, 100), (75, 30)])
def test_listing_reads_every_calendar_page_and_says_when_it_stopped_short(n_extra, max_results):
    fake = FakeM365()
    base = fake.meetings.now - timedelta(days=6)
    for i in range(n_extra):
        fake.meetings.add_meeting(f"Office hours {i}", base + timedelta(minutes=37 * i), minutes=15)
    start, end = fake.meetings.now - timedelta(days=14), fake.meetings.now + timedelta(days=3)
    expected = _expected_rows(fake, start, end)
    data = _list(_client(fake), after=_iso(start), before=_iso(end), max_results=max_results)
    assert [m["start"] for m in data["meetings"]] == [_iso(e["_start"]) for e in expected[:max_results]]
    assert data["truncated"] is (len(expected) > max_results)


@pytest.mark.parametrize("query", ["weekly sync", "lee", "OMER finance", "pricing"])
def test_query_keeps_meetings_whose_subject_organizer_or_attendees_hold_every_word(query):
    fake = FakeM365()
    start, end = fake.meetings.now - timedelta(days=14), fake.meetings.now + timedelta(days=3)
    data = _list(_client(fake), after=_iso(start), before=_iso(end), query=query)

    def hay(e):
        people = [a["emailAddress"]["name"] for a in e["attendees"]] + [e["organizer"]["emailAddress"]["name"]]
        return " ".join([e["subject"], *people]).lower()
    expected = [e["subject"] for e in _expected_rows(fake, start, end) if all(w in hay(e) for w in query.lower().split())]
    assert expected and [m["subject"] for m in data["meetings"]] == expected


def test_each_transcript_id_reads_back_as_its_own_occurrence():
    fake = FakeM365()
    start, end = fake.meetings.now - timedelta(days=40), fake.meetings.now + timedelta(days=3)
    data = _list(_client(fake), after=_iso(start), before=_iso(end), max_results=100)
    by_start = {_iso(e["_start"]): e for e in fake.meetings.events}
    checked = 0
    for row in data["meetings"]:
        event = by_start[row["start"]]
        assert row["has_transcript"] is bool(event["_transcripts"])
        assert len(row["transcript_ids"]) == len(event["_transcripts"])
        for tid, transcript in zip(row["transcript_ids"], event["_transcripts"]):
            text = _read(_client(fake), tid)
            for speaker, said in transcript["_lines"]:
                assert said.replace("&amp;", "&") in text
            checked += 1
    # The recurring series is one online meeting with a transcript per occurrence.
    sync = [r for r in data["meetings"] if r["subject"] == "Weekly data sync"]
    assert len(sync) == 2 and len({tuple(r["transcript_ids"]) for r in sync}) == 2
    assert checked >= 4


def test_meetings_without_a_readable_transcript_say_why_and_list_none():
    fake = FakeM365()
    start, end = fake.meetings.now - timedelta(days=14), fake.meetings.now + timedelta(days=3)
    rows = {m["subject"]: m for m in _list(_client(fake), after=_iso(start), before=_iso(end))["meetings"]}
    for subject in ("Roadmap kickoff", "Partner call", "Budget check-in"):
        assert rows[subject]["has_transcript"] is False and rows[subject]["transcript_ids"] == []
        assert rows[subject]["status"]
    # A meeting that has not started is not looked up at all.
    future = next(e for e in fake.meetings.events if e["subject"] == "Roadmap kickoff")
    assert not any(future["onlineMeeting"]["joinUrl"] in r for r in fake.requests)


# ------------------------------------------------------------- reading


def _pricing_id(fake):
    rows = _list(_client(fake))["meetings"]
    return next(m for m in rows if m["subject"] == "Pricing review")["transcript_ids"][0]


def test_a_transcript_reads_as_clean_speaker_lines():
    fake = FakeM365()
    text = _read(_client(fake), _pricing_id(fake))
    head, body = text.split("\n\n", 1)
    assert "Pricing review" in head and "Link: https://teams.microsoft.com/" in head
    assert "Speakers: Dana Analyst, Omer Finance, Lee Ops" in head
    lines = body.strip().splitlines()
    # Two consecutive Dana cues become one line; every line is "[hh:mm:ss] Speaker: text".
    assert len(lines) == 3
    assert all(line[:1] == "[" and line[9:11] == "] " for line in lines)
    assert lines[0].endswith("The Q3 number excludes refunds. That is why it looks high.")
    assert "&" in body and "&amp;" not in body
    for noise in ("WEBVTT", "NOTE", "-->", "<v", "</", "<c", "5c3d2a/"):
        assert noise not in body


def test_a_transcript_without_speaker_names_says_so():
    fake = FakeM365()
    rows = _list(_client(fake))["meetings"]
    tid = next(m for m in rows if m["subject"].startswith("Retro"))["transcript_ids"][0]
    text = _read(_client(fake), tid)
    assert "Speaker names are turned off" in text and "Speakers:" not in text
    assert "What went well was the release." in text


@pytest.mark.parametrize("n_lines, max_chars", [(5, 1000), (400, 1000), (400, 7000), (1200, 40000)])
def test_paging_returns_every_line_exactly_once(n_lines, max_chars):
    fake = FakeM365()
    lines = [(f"Speaker {i % 3}", f"line {i:05d} about the forecast and its assumptions") for i in range(n_lines)]
    fake.meetings.add_meeting("Long planning", fake.meetings.now - timedelta(days=1, hours=3), transcripts=[lines])
    tid = next(m for m in _list(_client(fake))["meetings"] if m["subject"] == "Long planning")["transcript_ids"][0]
    seen, offset, calls = [], 0, 0
    while True:
        text = _read(_client(fake), tid, offset=offset, max_chars=max_chars)
        calls += 1
        body = text.split("\n\n", 1)[1]
        part = body.split("\n\nINCOMPLETE:", 1)[0]
        seen += [ln for ln in part.splitlines() if ln.strip()]
        if "INCOMPLETE:" not in text:
            break
        offset = int(text.rsplit("offset=", 1)[1].split()[0])
        assert calls < 500
    said = [ln.split(": ", 1)[1] for ln in seen]
    assert said == [t for _, t in lines]


# ------------------------------------------------------------- refusals


@pytest.mark.parametrize("granted", [["Chat.Read"], ["Chat.Read", "Calendars.Read", "OnlineMeetings.Read"]])
@pytest.mark.parametrize("tool, args", [("list_meetings", {}), ("read_meeting_transcript", {"transcript_id": "meeting:a/b"})])
def test_without_the_permissions_nothing_reaches_microsoft(granted, tool, args):
    fake = FakeM365()
    result = _client(fake, granted).call_tool(tool, args)
    assert result["success"] is False and result["error_code"] == "refused"
    assert "OnlineMeetingTranscript.Read.All" in result["error"]
    assert fake.meetings.requests == []


@pytest.mark.parametrize("tool", ["list_meetings", "read_meeting_transcript"])
def test_a_tenant_with_transcript_access_off_gets_a_plain_explanation(tool):
    fake = FakeM365()
    args = {"transcript_id": _pricing_id(fake)} if tool == "read_meeting_transcript" else {}
    fake.meetings.transcripts_disabled = True
    result = _client(fake).call_tool(tool, args)
    assert result["success"] is False and "turned off" in result["error"]


@pytest.mark.parametrize("args", [
    {"after": "2026-01-01", "before": "2026-06-01"},   # wider than 90 days
    {"after": "2026-06-01", "before": "2026-05-01"},   # backwards
    {"after": "last tuesday"},
])
def test_bad_windows_are_refused_before_anything_is_read(args):
    fake = FakeM365()
    result = _client(fake).call_tool("list_meetings", args)
    assert result["success"] is False and fake.meetings.requests == []


@pytest.mark.parametrize("bad", ["", "meeting:", "meeting:abc", "chat:x/y", "meeting:a/b/c", "meeting:!!/??"])
def test_unknown_transcript_ids_are_refused_with_guidance(bad):
    fake = FakeM365()
    result = _client(fake).call_tool("read_meeting_transcript", {"transcript_id": bad})
    assert result["success"] is False and "list_meetings" in result["error"]


def test_ids_round_trip_through_graph_ids_with_slashes_and_pluses():
    fake = FakeM365()
    tid = _pricing_id(fake)
    meeting_id, transcript = parse_transcript_id(tid)
    assert meeting_id in fake.meetings.meetings and "/" in meeting_id and "+" in meeting_id
    assert transcript in {t["id"] for t in fake.meetings.meetings[meeting_id]["transcripts"]}
