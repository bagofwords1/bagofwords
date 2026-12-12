# Feedback Loop — update an existing saved query from the Save Query dialog

Request: the result card of `create_data` has **Save Query**, which always creates a
new saved query. Analysts who refine a query over several turns end up with
"Sales by region", "Sales by region (2)", … and every dashboard or query that loads
the first one keeps the old definition. The dialog should also be able to
**overwrite an existing saved query** with the result on screen.

Also in scope: customers upgrading from versions without the feature (rows written
by older versions, databases upgraded revision by revision, clients still calling
the old endpoint).

## What shipped

| Layer | Change |
|---|---|
| API | `PUT /api/entities/{entity_id}/from_step/{step_id}` — overwrite. `GET /api/entities/from_step/{step_id}/overwrite_targets?q=&limit=` — the queries this user may overwrite, plus a suggested one. `POST /api/entities/from_step/{step_id}` is unchanged. |
| Service | `EntityService.overwrite_entity_from_step`, `list_overwrite_targets`, `_refuse_self_load` (`backend/app/services/entity_service.py`) |
| Dialog | `frontend/components/entity/EntityCreateModal.vue` — one name field: typing a name saves a new query, picking a saved query from the list under it updates that query (only an explicit pick updates); a one-line note that the query is replaced, and an amber note only when columns/parameters disappear |
| Cards | `ToolWidgetPreview.vue`, `ChatFigure.vue` — the "Saved Query" badge moves to the new result without a reload |
| No migration | The overwrite reuses existing columns, so upgrading is schema-neutral. |

**Kept** on overwrite: id, slug (the link), owner, review status, tags, pin, refresh
schedule, attached agents (unless changed in the dialog).
**Replaced**: code, parameters, result rows, view, data model, last refresh, source step.

Rules, each covered by a test:

- Same authority as editing the query (`PUT /entities/{id}`): org `manage_entities`,
  or `create_entities` on every attached agent, or the owner while the query is not
  approved. An approved query is therefore never offered to a member who can only
  suggest. The caller must also be able to read the report the result comes from.
- A result that is already the source of another saved query is refused (400).
- A result whose code loads the target query itself is refused (it would loop).
- Stored rows follow the same withholding rules as a fresh save (user-scoped /
  row-level sources, monitoring reads): they are dropped rather than stored as the
  owner's. Per-user cached results of the old definition are deleted.
- The audit log records `entity.updated` with `overwritten_from_step_id` and
  `previous_source_step_id`. There is no version history: the previous code is not
  kept (the dialog says so).

The list under the name field holds the queries the user may overwrite **on the
agent(s) the result came from** (a query with no agent is always listed); when it
is empty the dialog looks exactly as before. Picking a query hides the
description and agents fields (the query keeps its own; "Edit details" brings them
back, title included) and "Save as new instead" goes back. A saved earlier version
of the *same* query is preselected (the refine-and-resave case); a same-title match
is only listed first. Typing a name that equals an existing query still saves a
new one.

## Two bugs found by the loop (fixed here)

1. **"Saved Query" badge lost on reload.** The report payload never carried
   `created_entity_id`, so after a page load a saved result offered "Save Query"
   again and a second save created a duplicate. Fixed in
   `report_payload_projection._attach_saved_query_ids` (one query per page of
   steps) + `serializers/completion_v2.py`. Regression test:
   `tests/e2e/test_report_read_regressions.py::test_a_reloaded_card_knows_the_saved_query_made_from_its_result`.
2. **Dialog opened from an inline figure skipped its open logic.** `ChatFigure`
   mounts the modal already open, and the modal only reacted to a *change* of
   `visible`, so the status default and agent prefill never ran there. The modal now
   runs the same `onOpen()` on mount.

## Sandbox setup

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --sqlite-sources 1 --invite member@example.com
```

### Why a stub LLM

The sandbox's Anthropic key has no credit (`credit balance is too low`), so the real
model could not drive the loop. `saved-query-overwrite/stub.py` is an
OpenAI-compatible stub on :9099 registered with `tools/agent/setup_stub_llm.py`; it
answers the planner with a `create_data` call whose SQL depends on the prompt, then a
final answer. Everything downstream of the model is the real product: agent loop,
tool execution against the seeded SQLite source, step persistence, the UI.

## The loop

Scripts in `docs/feedback-loops/saved-query-overwrite/` (Playwright; run from a
scratch dir with `LOOP_DIR` set, `WHO=<email>` picks the user, every `/api/entities`
call is logged to `http-<user>.jsonl`):

```bash
node 02_chat.mjs "Show order totals by region. Title it 'Sales by region'." 01 "" 1
node 05_evidence.mjs <report> 02 en 0 new      # the dialog; mode: new | picker | typed | update | details | submit
node 02_chat.mjs "…only the amount…" 03 <report> 2   # refine in the same report
node 05_evidence.mjs <report> 04 en 0 submit   # pick the first saved query and update it
WHO=member@example.com node 05_evidence.mjs <report> 05 en 0 submit
node 05_evidence.mjs <report> 06 he 0 update   # Hebrew; fourth argument 1 = dark
```

## Results

| Check | Layer | Result |
|---|---|---|
| First save, nothing to overwrite | UI | Plain title field, no list; dialog as before; `POST …/from_step` 200 |
| Second result, same title | UI | Name field lists the same-named query first; nothing is selected until picked |
| Update | UI + HTTP | Note "Replaces … can't be undone"; amber note lists "Columns it no longer returns: …"; `PUT /entities/{id}/from_step/{step}` 200; toast "Saved query updated" |
| Identity | DB | Still one row; same `id` and `slug`; `source_step_id` moved; `global_status` unchanged |
| Audit | DB | `entity.updated` with `overwritten_from_step_id`, `previous_source_step_id` |
| Badges | UI | New card "Saved Query", old card back to "Save Query" live and after reload |
| Search picker | UI | Typing filters server-side; selecting loads the warning |
| Member (suggest tier) | UI + DB | Admin's approved query absent from the picker; member overwrites their own suggestion; it stays `suggested` |
| Hebrew / RTL, dark mode | UI | `media/pr/saved-query-overwrite/update-he.png`, `update-dark.png` |

Not exercised live: the dialog opened from an inline chat figure (`ChatFigure`), which
shares the modal; the stub does not emit figures.

## Legacy / upgrade checks

- `tests/e2e/dashboards/test_saved_query_overwrite_upgraded.py` — overwrites a saved
  query in a database upgraded through **every** Alembic revision (`migrated_corpus`).
- `tests/e2e/rbac/test_saved_query_overwrite.py::…legacy…` — rows shaped like older
  versions wrote them: NULL `parameters` / `applied_params` / `source_step_id`,
  NULL dual-status columns, NULL view / data model / `last_refreshed_at`; and a query
  whose original source step no longer exists.
- Old clients: `POST /entities/from_step/{step}` behaves as before (test asserts a
  new row is created).
- A new frontend against an old backend cannot happen within one deployment; if the
  targets call fails the dialog falls back to plain "Save as new".

## Tests

```bash
cd backend && TESTING=true ENVIRONMENT=production uv run pytest \
  tests/e2e/rbac/test_saved_query_overwrite.py \
  tests/e2e/dashboards/test_saved_query_overwrite_upgraded.py \
  tests/e2e/test_report_read_regressions.py -q
```

Mutation checks: removing the per-user cache invalidation, or the user-scoped data
withholding, makes the matching test fail.
