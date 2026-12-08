# Feedback Loop — "a scheduled task that creates an artifact, makes its URL accessible and emails the URL"

A customer wants one scheduled task to build an HTML artifact, publish it so
its link opens for the right people, and email that link. Before this change
the agent could build the artifact and email it as an attachment (PDF/PPTX),
but no agent tool could publish or share an artifact, so it had no working
link to send. Publishing, sharing and the artifact's own refresh schedule
existed only behind the UI's Publish and Share panels.

The change adds one agent tool, `artifact_settings`, that reads or changes an
artifact's publish state, visibility, refresh schedule and "email me after
each refresh" subscription, and returns the published link.

## Design (validated)

- No new rules: every change runs the services the UI routes call, behind the
  same gates.
  - Publish: `dashboard_publish.start_publish` + `run_publish`
    (`backend/app/services/dashboard_publish.py:222`, `:469`).
  - Sharing: `dashboard_settings_service.set_sharing`
    (`backend/app/services/dashboard_settings_service.py:210`). Only the owner
    makes an artifact public, the org's `allow_public_sharing` switch holds,
    and a monitoring dashboard is never public.
  - Schedule and the rest: `dashboard_settings_service.set_settings` (`:437`).
    A scheduled refresh emails subscribers the `/d/{id}` link
    (`backend/app/services/dashboard_refresh.py:616`).
  - The org permission `publish_reports` (the routes' decorator) and the
    per-artifact capability each route asks for (`dashboard_for`).
- Two narrowings on top of the UI:
  - The artifact must belong to the current conversation (made or edited in
    it), as the scheduled-task tools are scoped to the current report.
  - The email subscription is self-only (`notify_me`), like `send_email`.
- Hidden from check-in runs and sub-agents. Available to scheduled runs: they
  run as the task's owner, with that owner's permissions.
- Code: `backend/app/ai/tools/implementations/artifact_settings.py`, schema
  `backend/app/ai/tools/schemas/artifact_settings.py`, chat card
  `frontend/components/tools/ArtifactSettingsTool.vue`.

## Loop A — deterministic (no LLM, real services)

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest tests/e2e/dashboards/test_artifact_settings_tool.py -m e2e --db=sqlite
```

Runs the tool the way the agent does (real session, real principal and
conversation) over the dashboard corpus, with a real publish run. The proof
is the reader's side: a member opens `/api/d/{id}` afterwards, an anonymous
reader does not. 9 tests cover: publish + share + schedule in one call and a
read-only call; a version id resolving to its artifact; sharing before any
publish; a member and an org admin without the artifact capability change
nothing; the public-link org switch; artifacts of another conversation; the
self-only subscription; a deck refusing a schedule.

Can-fail check: removing the conversation-scope check, or letting `notify_me`
overwrite other subscribers, fails `test_only_artifacts_of_this_conversation`
and `test_notify_me_touches_only_my_own_subscription`.

### Bug the live loop found, pinned here

The first live run reported "publish started / still running" for a publish
that had finished, and the agent called the tool a second time to check. The
publish runs in sessions of its own; the tool's session still held the
pre-publish `ArtifactRelease` object, and the identity map answered the
status query with it. Fix: refresh the release and artifact after the wait
(`ArtifactSettingsTool._reload`). `test_publish_share_and_schedule_make_a_link_that_works`
now asserts the call reports `published version N` and no "still running"
note. It fails on the pre-fix code:

```
E  AssertionError: ['publish started', 'visibility -> internal', 'cron_schedule', 'notify_me']
```

## Loop B — live (real LLM: Claude Haiku 5.5)

Stack: `tools/agent/boot_stack.sh --dev`, `seed_org.py --demo --invite member@example.com`,
`ANTHROPIC_API_KEY=… HAIKU_MODEL_ID=claude-haiku-5-5 setup_haiku_llm.py`.
For the email checks, point `smtp_settings` at a local SMTP sink
(`aiosmtpd`, port 2525) through a `BOW_CONFIG_PATH` copy of `bow-config.yaml`
with `base_url: http://localhost:3000`, and set a stable `BOW_ENCRYPTION_KEY`
so a backend restart keeps the stored LLM key.

1. Chat (UI, Playwright): `cd frontend && node ../tools/agent/artifact_settings_ui.mjs <out>`
   asks "Build a small dashboard of the top 5 artists by number of tracks.
   Then publish it, share it with everyone in the organization, refresh it
   every Monday at 8am and email me the link after each refresh."
   Observed: `create_data` → `create_artifact` → one `artifact_settings`
   call `{publish: true, visibility: "internal", cron_schedule: "0 8 * * 1", notify_me: true}`
   → summary "Changed: published version 1, visibility -> internal,
   cron_schedule, notify_me. Link (internal): http://localhost:3000/d/…".
   The pane's Publish button reads "Live"; a second user (member) opens the
   link and sees the dashboard. `BOW_LOCALE=he` runs it in Hebrew.
2. The schedule's email: with the cron set to every minute, APScheduler fired
   `scheduled_refresh` and the sink received "Top 5 Artists by Track Count -
   Scheduled prompt results" to the asker, with the `/d/{id}` link.
3. The customer's request (scheduled agent task): in chat, "Set up a
   scheduled task that runs every Monday at 9am. Each run should: build a
   dashboard of the top 5 genres by revenue, publish it and share it with
   everyone in the organization, then send me an email whose body contains
   the dashboard's link." Then "Run now"
   (`POST /api/reports/{id}/scheduled-prompts/{sp}/trigger`). The
   unattended run did `create_data` → `create_artifact` →
   `artifact_settings {publish, internal}` → `send_email`, and the sink got
   an email whose body is the `/d/{id}` link. A member opens it (200), an
   anonymous reader gets 401.

## What this proves / regression notes

- The agent can now hand back a link that works, in chat and in an
  unattended scheduled run, without being able to do more than the user could
  in the UI.
- Existing suites still pass: `test_dashboard_settings.py`,
  `test_dashboard_sharing.py`, `test_dashboard_publish.py`,
  `test_dashboard_public_sharing_policy.py`,
  `tests/e2e/rbac/test_scheduled_task_tool_authority.py`
  (76 passed, 1 skipped, together with the new file).
- Unrelated failures in this sandbox, which reproduce with the change
  stashed: SharePoint/OBO/ODBC unit tests (no `libodbc`, no JSX validator).
- The schedule label inside a chat card now follows the reply's language
  (`useCronLabel(t)`); before, a Hebrew app showed a Hebrew day inside an
  English card.
