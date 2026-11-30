# Feedback Loop — "Do we load Teams transcriptions?"

Before this change, no. The Teams connection read channel posts and chats only.
A meeting chat showed up as "meeting chat", but that holds only what people
typed during the meeting, never the spoken transcript. A member who asked "what
did we decide in yesterday's pricing review?" got either nothing or chat noise.

This change lets the agent find the signed-in user's Teams meetings and read
their transcripts. It reads **live, as that user**, through Microsoft Graph,
and copies or indexes nothing. Design: `docs/design/teams-meeting-transcripts.md`.

## What was built

| Layer | Where |
|---|---|
| Meeting discovery + transcript read (calendar → join link → online meeting → transcripts → WebVTT) | `backend/app/data_sources/clients/teams_meetings.py` |
| Two read actions on the Teams connection, off until an admin turns them on | `backend/app/data_sources/clients/graph_teams_client.py` (`TEAMS_ACTIONS`: `list_meetings`, `read_meeting_transcript`) |
| An action can start off whatever its effect (`default_enabled`), and can ask not to be kept as a report file (`keep_copy`) | `backend/app/data_sources/clients/connector_actions.py`, `ConnectionService.sync_native_actions` |
| `keep_copy=False` results reach the agent but are not saved with the report | `backend/app/ai/tools/implementations/execute_mcp.py` |
| Planner: transcripts are not in chat search | `backend/app/ai/context/sections/tables_schema_section.py` |
| Tools tab: the opt-in read group gets its own heading | `frontend/components/datasources/ConnectionToolsPanel.vue`, `locales/{en,es,he}.json` |

The two actions appear as rows in the connection's **Tools** tab. When an
admin turns one on, the three permissions are added to the next Microsoft
sign-in (`config.action_scopes`). The tab's existing missing-permissions
warning and **Grant access** button then cover users whose token predates the
change.

The one frontend change: these are the first opt-in *read* actions, so the
Tools tab showed two sections both titled "Read" (the always-on chat reads,
then these). On a built-in connector the opt-in group is now titled
"Read, off until turned on" and says it needs extra permissions
(`ConnectionToolsPanel.vue`, `connectionTools.optInRead` in en/es/he).
Screenshots are in `media/pr/claude-quirky-dijkstra-dx8536/`:
- `tools-tab-before.png`
- `tools-tab-after.png`
- `tools-tab-after-he.png` (Hebrew, right to left)

Permissions (delegated, admin consent): `Calendars.Read`,
`OnlineMeetings.Read`, `OnlineMeetingTranscript.Read.All`.

### Why actions, not a new capability or tool family

Write actions on this connection already have everything an opt-in read
needs:
- a per-connection on/off switch
- per-agent rules and policies
- scopes added to the sign-in only when switched on
- a check that names the missing permission before Graph is called
- the Tools tab UI with a re-sign-in button

A new capability would have needed a config field the integration form doesn't
render, a parallel scope mechanism, and its own UI. The one thing actions did
wrong for this use was save every result as a report file. A transcript read
with the user's own token must not leave a copy that anyone the report is
shared with can open; chat thread reads already avoid that
(`ReadChatThreadTool._keep_session_copy = False`). `keep_copy=False` gives
actions the same behaviour.

## Loop A — deterministic (no Microsoft tenant)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/unit/test_teams_meetings.py tests/unit/test_connector_actions_graph.py \
  tests/unit/test_teams_schema_context.py tests/unit/test_graph_teams_client.py -q
uv run pytest tests/e2e/rbac/test_connector_actions.py tests/e2e/test_teams_messages_connector.py \
  -m e2e --db=sqlite -q
```

The fake of Graph's meeting endpoints, `tests/mocks/fake_teams_meetings.py`
(plugged into `FakeM365`), implements the documented behaviour:
- `calendarView` expands recurring series and pages with `@odata.nextLink`.
- `/me/onlineMeetings` refuses a listing without a `JoinWebUrl` filter, and
  finds nothing for a meeting hosted by another organization.
- A recurring series is **one** online meeting, with a transcript per
  occurrence.
- Each endpoint enforces its delegated scope.
- A tenant with transcript access off answers 403
  `GraphAccessToTranscriptsDisabled`.
- Content is WebVTT with cue ids, `NOTE` blocks, voice tags and styling tags.
- Ids contain `/` and `+`, as Graph's do.

What the tests hold (see each file's docstring):
- **Listing:** exactly the user's online, not-cancelled meetings in the window,
  newest first, across every calendar page, with an honest `truncated` flag;
  `query` matches subject, organizer and attendees.
- **Occurrence matching:** every transcript id reads back as *its own*
  occurrence's transcript, including the two occurrences of a recurring series.
- **Clean text:** a transcript reads as `[hh:mm:ss] Speaker: text` with all
  noise gone and same-speaker lines merged. With speaker names off, it says so.
- **Paging:** paging by offset returns every line exactly once, for 5 to 1,200
  lines and page sizes from 1,000 to 40,000 characters.
- **Refusals:** without the permissions, nothing reaches Graph and the refusal
  names them. A tenant with transcript access off gets a plain explanation.
- **Through the API:** members can't turn transcripts on; turning them on adds
  exactly the three scopes to the sign-in, and turning them off removes them.
  In a real agent run (scripted planner), `list_meetings` then
  `read_meeting_transcript` puts the transcript in front of the agent, and
  `GET /api/reports/{id}/files` stays empty.

### Before → after

The privacy invariant, observed by turning `keep_copy` off in `execute_mcp.py`:

```
test_a_transcript_reaches_the_agent_and_no_copy_stays_with_the_report
E   AssertionError: assert [{'completion...s.json', ...}] == []
E     Left contains 2 more items, first extra item: {... 'filename': 'read_meeting_transcript.txt', ...}
```

With it on: `15 passed` (`tests/e2e/rbac/test_connector_actions.py`).

Occurrence matching and speaker merging, observed by widening the occurrence
margin to 30 days and disabling the merge in `teams_meetings.py`:

```
FAILED tests/unit/test_teams_meetings.py::test_each_transcript_id_reads_back_as_its_own_occurrence
FAILED tests/unit/test_teams_meetings.py::test_a_transcript_reads_as_clean_speaker_lines
2 failed, 32 passed
```

Restored: `34 passed`.

## Loop A' — running stack (fake tenant)

`tools/agent/boot_stack.sh --dev`, `seed_org.py`, then a Teams connection made
through `POST /api/connections`. `GET /api/connections/{id}/tools` lists:

```
[('list_meetings', 'read', False, 'allow'), ('post_message', 'external', False, 'ask'),
 ('read_meeting_transcript', 'read', False, 'allow'), ('send_chat_message', 'external', False, 'ask')]
```

The Tools tab renders both transcript actions, off, with their descriptions
(screenshots above). There's no LLM key in this sandbox, so no live-model run;
the scripted-planner e2e test covers the agent path.

## Loop B — live tenant (NOT run: no Microsoft tenant in the sandbox)

The design doc's Phase 0 questions are still open, because Microsoft's own
docs disagree on them:
- Can an **attendee** (not the organizer) list and read a scheduled meeting's
  transcripts with a delegated token?
- Does the `JoinWebUrl` filter find meetings the user only attended?

The code handles both outcomes. A meeting Graph won't resolve or won't serve is
listed with `has_transcript: false` and a status saying why; it isn't dropped
and doesn't fail the call. But the feature's reach depends on the answer. To
run it, the env vars are names only; never commit values:

1. Entra app registration with the three delegated permissions above, admin
   consented.
2. A Teams connection with "Sign in with Microsoft"; turn on `list_meetings`
   and `read_meeting_transcript` in its Tools tab; sign in again.
3. As an organizer **and** as a plain attendee of a transcribed meeting, ask
   "what did we decide in <meeting>?". Check that `list_meetings` lists it
   with `has_transcript: true` and that `read_meeting_transcript` returns the
   text.

Record the answers here.

## Not in scope / follow-ups

- Meetings that aren't on the user's calendar ("Meet now", ad hoc calls). Their
  meeting chat carries a join link (`onlineMeetingInfo.joinWebUrl`), which
  could be a second discovery source.
- Channel meetings (Graph support for signed-in users is unclear).
- Searching across all transcripts; recordings; AI meeting notes.
