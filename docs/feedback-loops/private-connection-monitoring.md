# Feedback Loop — "runs that read a private mailbox should be hidden from Monitoring"

Monitoring replays a run in full: the prompt, the answer, every tool call's
arguments and results. A run that read one person's own mailbox was shown that
way to every full admin and to every manager of the agent. The claim validated
here: with a connection set to *Metadata only*, Monitoring shows other people
that such a run happened (who, when, tools, status, cost) and nothing it said;
full admins are not an exception unless the organization turns one setting on,
and then each reveal is audited.

## Root cause (validated)

- The trace returns whatever the run stored, to whoever passes the console's
  agent scope: `backend/app/routes/agent_execution.py` (`_trace`), and
  `ConsoleScope.assert_report_visible` in `backend/app/core/console_access.py`
  returns early for org-wide callers. Nothing on that path asked whose
  credentials the run used.
- Outside Monitoring, `requires_permission(..., owner_only=True)` lets a full
  admin through any `view_*` route (`backend/app/core/permissions_decorator.py`,
  `admin_view`), so the report page opened the same conversation.
- Before the change, on the live stack below, the admin's trace of the member's
  mailbox question showed both subjects and senders:
  `media/pr/ai-festive-volta-c8g0oe/before-admin-trace.png`.

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest \
  tests/e2e/rbac/test_private_content_monitoring.py \
  tests/e2e/rbac/test_private_connection_level.py -m e2e --db=sqlite -n 4
# 142 passed
```

`test_private_content_monitoring.py` seeds one private and one ordinary run of
a member and reads every console surface as three other people: a full admin, a
custom role holding only `manage_settings`, and a manager of the agent.
`test_private_connection_level.py` covers the connection's level and the stamp
a tool call leaves on a run.

Each guard was broken on purpose and the tests watched to fail:

| Mutation in `app/services/private_content.py` | Result |
|---|---|
| `is_hidden` always False | 9 failed |
| `visible_clause` always true (search may probe content) | 42 failed |
| `admin_read_blocked` always False (report page opens) | 3 failed |
| default level always `full` | 2 failed |
| a tool call never counts as touching a connection | 10 failed |
| reveal ignores the org setting | 2 failed |
| reveal ignores "full admin" | 2 failed |

## Loop B — the product, end to end, with a real LLM

A local Exchange endpoint stands in for the mail server
(`tools/agent/mock_exchange_server.py`, lab identities only); the model is a
real one behind an OpenAI-compatible endpoint (`tools/agent/setup_custom_llm.py`).

```bash
# mail server (writes its certificate; put it in the backend's CA bundle)
cd backend && uv run python ../tools/agent/mock_exchange_server.py --port 8443 --tls \
    --cert-out /tmp/exchange-ca.pem
cat /tmp/exchange-ca.pem "$SSL_CERT_FILE" > /tmp/ca-bundle.pem
# stack, with REQUESTS_CA_BUNDLE=/tmp/ca-bundle.pem and a pinned BOW_ENCRYPTION_KEY
tools/agent/boot_stack.sh --dev
# org + three members, a model, then the scenario
cd backend
uv run python ../tools/agent/seed_org.py --invite dana@example.com --invite mia@example.com --invite sam@example.com
CUSTOM_LLM_BASE_URL=... CUSTOM_LLM_MODEL_ID=... uv run python ../tools/agent/setup_custom_llm.py
uv run python ../tools/agent/private_content_setup.py
# drive the UI, one stage per person
cd ../frontend
for stage in member owner admin manager settings connection reveal; do
  EWS_PASSWORD=<dana's lab password> node ../tools/agent/private_content_ui.mjs $stage ../media/private-connection-monitoring
done
```

`private_content_setup.py` creates a custom role "Workspace settings"
(`manage_settings` only), a per-person "Personal mail" connection and a
service-account "Team mailbox", one agent on each, and gives two members
`manage` on the agents. It exits non-zero unless the two connections come out
at `metadata` and `full`.

| Stage | Who | Observed |
|---|---|---|
| member | dana, member | The sign-in dialog says "Private: only you can read conversations that use this connection…". Her mailbox question is answered from her mailbox (2 unread). The same question to the team mailbox agent is answered from support@. |
| database | | `agent_executions.content_private`: 1 for the sign-in request turn, 1 for the mailbox turn, 0 for the team-mailbox turn. |
| owner | dana | Her own runs show their prompt in Monitoring. |
| admin | full admin | Both mailbox turns are rows reading "Private content / Private conversation" with user, agent, tools, duration, model and cost. The trace lists `list_emails`, its status and timing; no prompt, answer, arguments or results. `tool.output:revenue` finds nothing. `GET /api/reports/<id>/completions` → 403 and the report page does not open. The team-mailbox run reads as before. |
| manager | mia, manages both agents | Same as the admin. Also captured in Hebrew. |
| settings | sam, custom role | Same as the admin; `PUT /api/organization/settings` with the reveal setting → 403. |
| connection | full admin | Agents → Connections → Personal mail → Manage connection shows Monitoring: *Metadata only*. Switching to *Full content* and back saves and writes two audit entries. |
| reveal | full admin | No reveal button until the setting is on. After turning on "Full admins can view private content", the trace offers **Reveal content**; clicking it shows that one turn. The audit log lists `settings · admin private content changed` and `monitoring · private content revealed`. |

Every stage asserts that none of the mailbox's subjects, senders or the prompt
is on screen for the other three people, and fails otherwise.

## The fix

- `connections.monitoring_level` (`full` | `metadata`); new personal mailboxes,
  chats and drives with per-person sign-in start at `metadata`, as do existing
  ones on upgrade. `agent_executions.content_private` is stamped while a run
  executes and inherited by later runs of the same report.
- One module, `backend/app/services/private_content.py`, decides who reads a
  run's content. Monitoring's readers (trace, conversation, runs table, tool
  calls, facets, summaries, the query compiler, the built-in monitoring data
  source, the review feed) and the admin read-any bypass (reports, steps,
  files, dashboards) all ask it.
- Org setting `allow_admin_private_content` (off; only a full admin can change
  it) and `POST /api/console/agent_executions/{id}/reveal`, audited.

## What this proves / regression notes

- Proven: on the surfaces listed above, for the three roles above, on SQLite.
- Found by the live run, not by the tests as first written: (1) the turn that
  only asked the member to connect her mailbox kept its prompt visible, now
  stamped too; (2) the Monitoring section did not render for per-person
  connections, because the settings block it sat in is hidden for them, so it
  is now its own component; (3) the reveal's audit entry was labelled "via
  agent" because of a detail key.
- Not covered: PostgreSQL was not run here (no Docker in this sandbox); CI runs
  it. Runs from before the upgrade keep the visibility they had.
- Not closed by this change: a context snapshot of an ordinary run can list the
  file names of a personal drive that the run never opened. The names are
  removed from the snapshot when someone else reads it
  (`redact_private_catalog`), but that path was exercised only by reading the
  code, not by a test with a real drive.
- Pre-existing, unrelated failures in this container:
  `tests/e2e/test_connection_oauth_flow.py::TestUserOverlaySync` (2, missing
  `libodbc`; fail the same with this change stashed) and
  `tests/e2e/rbac/test_list_files_persist_per_user.py` (6, pass once
  `REQUESTS_CA_BUNDLE` is unset).
