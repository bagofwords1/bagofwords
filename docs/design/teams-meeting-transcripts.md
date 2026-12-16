# Teams meeting transcripts in the Teams knowledge source — plan

Status: **built (Phases 1–2); Phase 0 (live tenant check) still open.** Loop and
results: `docs/feedback-loops/2026-11-30-teams-meeting-transcripts.md`.

## Goal

A member asks the agent about a Teams meeting:

- "What did we decide in yesterday's pricing review?"
- "Summarize the last three weekly syncs with the data team."
- "What did Dana say about the Q3 numbers in Monday's call?"

The agent finds the meeting and reads its transcript the same way it reads Teams
channels and chats today. It reads **live, as the signed-in user**, sees only the
meetings that user can see, and copies or indexes nothing.

This extends the existing `teams_messages` connection. It is not a new connector
and does not store transcripts.

## Non-goals (this plan)

- Searching across all transcripts by content, or analytics across many meetings.
- App-only (tenant-wide) access. The bulk transcript endpoint needs it, so we don't
  use that endpoint.
- Storing, syncing or indexing transcript text.
- Recordings (video), AI-generated meeting notes, attendance reports.
- Channel meetings, if Graph doesn't support them for signed-in users (see Phase 0).

## How Graph exposes transcripts (signed-in user)

There's no "list my transcripts" call for a signed-in user, so discovery goes
through the user's meetings:

1. **Find meetings.** `GET /me/calendarView?startDateTime=..&endDateTime=..`
   and keep events with `isOnlineMeeting` and an `onlineMeeting.joinUrl`.
   Not built yet: meeting chats (`chatType == "meeting"`,
   `onlineMeetingInfo.joinWebUrl`) as a second source, for meetings that aren't
   on the user's calendar.
2. **Look up the meeting.** `GET /me/onlineMeetings?$filter=JoinWebUrl eq '<url>'`.
   Graph refuses to list `/me/onlineMeetings` without this filter.
3. **List transcripts.** `GET /me/onlineMeetings/{meetingId}/transcripts`. A
   recurring meeting is one `onlineMeeting` with one transcript per occurrence:
   match a transcript to an occurrence by `createdDateTime` / `endDateTime`.
4. **Read.** `GET .../transcripts/{transcriptId}/content?$format=text/vtt`.

Permissions (delegated, admin consent): `OnlineMeetings.Read`,
`OnlineMeetingTranscript.Read.All`, `Calendars.Read`.

Tenant settings can block access. With Graph access to transcripts turned off,
calls fail with 403 `GraphAccessToTranscriptsDisabled`. With speaker attribution
off, the transcript has no speaker names.

Transcripts exist only when someone started transcription, and only after the
meeting ends. Meetings hosted in another tenant return 403.

## Phase 0 — confirm the API against a real tenant (open)

Microsoft's docs disagree about delegated access. The transcripts overview says
delegated permissions apply only to ad hoc calls. The per-meeting "list
transcripts" reference lists `OnlineMeetingTranscript.Read.All` as delegated.
Before any code, confirm with a test tenant and a throwaway script (not
committed):

| Question | Why it matters |
|---|---|
| Can an **attendee** (not the organizer) list and read a scheduled meeting's transcripts with a delegated token? | If organizer-only, the feature covers far fewer meetings, and the agent's text must say so. |
| Does `/me/onlineMeetings?$filter=JoinWebUrl` resolve meetings the user only attended? | The discovery path depends on it. |
| Recurring series: one meeting id with many transcripts? How do they map to occurrences? | Occurrence matching. |
| Meeting chats: does `onlineMeetingInfo.joinWebUrl` resolve the same way? Do ad hoc "Meet now" calls have transcripts reachable this way? | Second discovery source. |
| Channel meetings: reachable at all? | Non-goal unless they work. |
| What does the content look like with speaker attribution off? Which format does Graph return? | Parser fallbacks. |
| Can a meeting id contain `/`? | Id format (below). |

Write the findings into the feedback-loop doc (see Testing). If attendee access
doesn't work, stop and re-scope with product before Phase 1.

## Phase 1 — backend (as built)

### Two read actions on the Teams connection

The first draft of this plan added a config flag, two new capabilities and a new
tool family. The connection's existing **connector actions** turned out to cover
all of that, so transcripts are two actions in `TEAMS_ACTIONS`
(`graph_teams_client.py`). Each action is a tool row on the connection, with:
- an on/off switch in the Tools tab
- per-agent rules and policy
- its permissions added to the next sign-in (`config.action_scopes`) only while
  it is on
- a check that names any missing permission before Graph is called
- the Tools tab's existing missing-permissions warning and **Grant access**
  button

| Action | Arguments | Returns |
|---|---|---|
| `list_meetings` | `after?`, `before?` (default: the last 14 days; at most 90), `query?` (subject / organizer / attendee words), `max_results?` (25, max 100) | One row per occurrence: subject, start/end, organizer, attendees, `has_transcript`, `transcript_ids`, link, and a `status` when there's no transcript. Newest first, `truncated` when cut. |
| `read_meeting_transcript` | `transcript_id`, `offset?`, `max_chars?` (40,000, max 100,000) | Header (subject, time, `Link:`, speakers, character range), then `[hh:mm:ss] Speaker: text` lines; `INCOMPLETE: ... offset=N` when there is more. |

Both are `effect="read"` but `default_enabled=False`: they need three
permissions with admin consent, so an admin turning them on is what asks for
those permissions. Both are `keep_copy=False`: `execute_mcp` shows the result to
the agent but doesn't save it as a report file. This matches chat thread
reads, which never leave a copy for whoever the report is shared with.

Discovery, matching, cleaning and errors live in
`backend/app/data_sources/clients/teams_meetings.py` (`TeamsMeetingsMixin`).
- Only meetings that have started are looked up.
- Lookups run concurrently and capped, and results are cached per client.
- A meeting Graph won't resolve (another organization) or serve is listed with
  `has_transcript: false` and a `status`; it doesn't fail the call.
- A tenant with transcript access turned off fails the call with a plain
  explanation.

### Ids

`meeting:<meetingId>/<transcriptId>`, both parts URL-safe base64. Graph's ids
contain `/` and `+`. Anything else is refused with a pointer to `list_meetings`.

### Planner context

The Teams block in `tables_schema_section.py` says that chat search does not
cover transcripts, and to use `list_meetings` / `read_meeting_transcript`
when the connection offers them.

## Phase 2 — frontend

The actions render as rows in the existing Tools tab (`ConnectionToolsPanel.vue`)
with their descriptions, toggles, policies and missing-permission badges. One
change: on a built-in connector, the opt-in read group is headed "Read, off
until turned on", so it isn't confused with the always-on reads listed above
it.

## Testing

See the feedback loop. In short:
- `tests/unit/test_teams_meetings.py` covers the client contract.
- `tests/e2e/rbac/test_connector_actions.py` covers opt-in, scopes,
  permissions, and a scripted agent run that reads a transcript and leaves no
  report file.
- `tests/mocks/fake_teams_meetings.py` fakes Graph's documented meeting
  behaviour.

## Rollout

1. Phase 0 against a real tenant (organizer vs attendee access). Record the
   result in the feedback loop.
2. Docs site: the Teams connector page gets a "Meeting transcripts" section
   with the three permissions and the tenant settings (`docs-update` skill).
3. `CHANGELOG.md` entry (`release-notes` skill).

## Open questions

- Attendee vs organizer access (Phase 0). This decides how useful the feature is.
- Default window for `list_meetings`: 14 days is a guess. Recurring syncs may
  want longer.
- Decided: `list_meetings` includes meetings with no transcript, marked as
  such with a `status`, so the agent can say "no transcript" and fall back to
  the meeting chat.
- Should a meeting's chat be offered beside its transcript (one call returning
  both)? Proposed: no for now. The agent can call `read_chat_thread` on the
  meeting chat.
