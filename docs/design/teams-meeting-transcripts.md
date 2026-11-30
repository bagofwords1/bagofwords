# Teams meeting transcripts in the Teams knowledge source — plan

Status: **plan, not built.**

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
   Second source: meeting chats the client already lists (`chatType == "meeting"`,
   `onlineMeetingInfo.joinWebUrl`). These also cover meetings that aren't on the
   user's calendar.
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

## Phase 0 — confirm the API against a real tenant (blocking)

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

## Phase 1 — backend

### Opt-in per connection

Transcripts need three more permissions, all with admin consent, so the feature
is **off by default**. Existing Teams connections keep working with no
re-consent.

- `TeamsMessagesConfig` (`backend/app/schemas/data_sources/configs.py`): add
  `meeting_transcripts: bool = False`. Title: "Meeting transcripts". The
  description names the three permissions the app registration needs.
- `connection_oauth_service.py`: when the flag is on, add
  `Calendars.Read OnlineMeetings.Read OnlineMeetingTranscript.Read.All` to the
  `teams_messages` sign-in scopes. Follow the existing `action_scopes` pattern:
  the base scope string doesn't change. The token exchange path uses `.default`,
  so it picks up whatever the app registration was granted; nothing to change
  there.
- Turning the flag on means users who already signed in must sign in again to
  get the new scopes. Until they do, the tools return a clear message, not a
  bare 403.

### Capabilities and tools

Keep the separate-vocabulary rule the chat and mail sources follow: a meeting is
neither a file nor a chat thread.

- `base.py`: add `Capability.LIST_MEETINGS` and
  `Capability.READ_MEETING_TRANSCRIPT`.
- `GraphTeamsClient` declares them only when `meeting_transcripts` is on (the
  per-instance gating that `WRITE_FILE` already uses).
- New tools in `backend/app/ai/tools/implementations/meeting_tools.py`, with
  schemas in `backend/app/ai/tools/schemas/meeting_tools.py`:

| Tool | Input | Output |
|---|---|---|
| `list_meetings` | `connection_id`, `after?`, `before?` (default: last 14 days; max window 90 days), `query?` (matches subject / organizer / attendee names), `max_results?` | One row per meeting occurrence: id, subject, start/end, organizer, attendee count, `has_transcript`, link. The newest first. |
| `read_meeting_transcript` | `connection_id`, `meeting_id` (an id from `list_meetings`) | The cleaned transcript (below), with a header: subject, time, organizer, Link. |

- `read_meeting_transcript` subclasses `ReadFileTool`, like `ReadChatThreadTool`.
  That reuses connection resolution, saving long output to a session file, and
  the citation link. A one-hour transcript can run to ~60k characters, so it
  must go through the session-file path, not into the agent's context.
- `has_transcript` costs one extra call per meeting. Fetch it concurrently and
  capped (as `list_messages` does), only for meetings that have already ended.

### Ids

Readable and self-describing, like `channel:` / `chat:`:
`meeting:<meetingId>` and `meeting:<meetingId>/<transcriptId>`. If Phase 0 shows
meeting ids can contain `/`, encode the meeting id (URL-safe base64). Teach
`parse_teams_id` the new kind; unknown ids keep the existing guidance error.

### Cleaning the transcript

Turn VTT into lines the agent can read:

```
[00:03:12] Dana Cohen: I think the Q3 number excludes refunds.
[00:03:20] Lee Park: Right, finance restated it last week.
```

- Drop cue ids, `NOTE` blocks and styling tags.
- Speaker tags (`<v Name>`) become `Name:`.
- Merge consecutive cues from the same speaker. Keep the first cue's start time,
  rounded to seconds.
- No speaker tags (attribution off): plain timestamped lines, and the header says
  "speaker names are off in this tenant".
- A meeting with no transcript says so and suggests the meeting chat (which
  `read_chat_thread` already reads).

### Errors → messages the agent can act on

| Graph says | Tool says |
|---|---|
| 403 `GraphAccessToTranscriptsDisabled` | Transcript access is turned off by the Teams admin for this organization. |
| 403 / insufficient scope | Meeting transcripts need the user to sign in to Microsoft again (new permissions). |
| 403 on a meeting from another tenant | This meeting is hosted by another organization; its transcript isn't readable. |
| 404 / empty list | No transcript for this meeting. Transcription may not have been started. |

### Planner context

- `tables_schema_section.py` (the `teams_messages` block): when the flag is on,
  add `list_meetings` / `read_meeting_transcript` to the `usage` line and
  "meeting transcripts" to `holds`. Say explicitly that `search_chat_messages`
  doesn't search transcripts: find the meeting with `list_meetings`, then read it.
- `agent_roster.py` / `search_agents.py`: add the two tools to the chat surface's
  tool list.
- `observation_context_builder.py` / `message_context_builder.py`: register the
  tool names wherever the chat tools are listed.
- `persisted_summary.py`, `agent_lists/verify.py`: check for tool-name lists that
  need the new names.

### `test_connection`

When the flag is on, also make one `calendarView` call (`$top=1`) and report a
missing `Calendars.Read`. Don't make a transcript call: one may not exist.

## Phase 2 — frontend

- Connection form: the new config field should render from the schema. Verify
  the toggle appears on the Teams integration form and that its description
  names the permissions.
- `ConnectionToolsPanel.vue` / `ToolsSelector.vue`: the two tools appear in the
  Teams tool list when the flag is on.
- Tool cards in the report and shared-chat views (`pages/reports/[id]/index.vue`,
  `pages/c/[token]/index.vue`, `composables/useBlockGrouping.ts`,
  `composables/useToolConnectionIcon.ts`): reuse the list / read file cards, as
  the chat tools do.
- Strings in `locales/en.json`, `es.json`, `he.json`, same keys in all three;
  check the Hebrew layout (RTL). Follow `docs/design/i18n.md`.
- Before/after screenshots per the `ui-evidence` skill.

## Testing

Follow `backend/tests/AGENTS.md`.

- **Unit** (`tests/unit/test_graph_teams_client.py`): extend `FakeTeams` with
  `calendarView`, `onlineMeetings?$filter=JoinWebUrl`, `/transcripts` and
  `/content`. Cover:
  - discovery from the calendar and from meeting chats, with duplicates removed
  - a recurring meeting mapped to the right occurrence's transcript
  - the VTT cleaning cases: speakers, no speakers, merging, tags, `NOTE`
  - every error row above
  - capabilities present only when the flag is on
  - id round-trip, including an encoded meeting id
- **Scopes**: the sign-in scope string adds exactly the three permissions when
  the flag is on, and is unchanged when it's off.
- **Planner context** (`tests/unit/test_teams_schema_context.py`): the usage
  text appears only with the flag on.
- **E2E** (`tests/e2e/test_teams_messages_connector.py`): turn the flag on
  through the API, then list and read against the fake.
- **Live loop**: follow the `sandbox-feedback-loop` skill, adding a section to
  `docs/feedback-loops/` (or a new dated file next to
  `2026-11-07-teams-knowledge-source.md`) with the Phase 0 findings and a real
  tenant run.

## Rollout

1. Phase 0 spike → findings doc → go/no-go.
2. Backend behind the per-connection flag (default off), with tests.
3. Frontend toggle, tool cards, strings, screenshots.
4. Docs site: the Teams connector page gets a "Meeting transcripts" section with
   the three permissions and the tenant settings (`docs-update` skill).
5. `CHANGELOG.md` entry (`release-notes` skill).

## Open questions

- Attendee vs organizer access (Phase 0). This decides how useful the feature is.
- Default window for `list_meetings`: 14 days is a guess. Recurring syncs may
  want longer.
- Should `list_meetings` include meetings with no transcript? Proposed: yes,
  marked as having none, so the agent can say "no transcript" and fall back to
  the meeting chat.
- Should a meeting's chat be offered beside its transcript (one call returning
  both)? Proposed: no for now. The agent can call `read_chat_thread` on the
  meeting chat.
