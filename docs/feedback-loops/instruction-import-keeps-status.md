# Feedback Loop — "when I export and import, do we keep the active/inactive status of the instruction?"

They didn't by default. The export wrote each instruction's `status` into its
frontmatter. The import then threw it away unless the user turned on
**Publish imported instructions** in the wizard, which is off by default. With
the toggle off, an agent with four Active instructions and one Inactive came
back with all five **Inactive** (`draft`), and someone had to reactivate them
one by one. Saved queries behaved the same way.

The claim this loop validates: import now keeps each instruction's exported
status (Active stays Active, Inactive stays Inactive, archived stays archived),
saved queries keep theirs, and the toggle is gone.

## Root cause (validated)

- `backend/app/services/agent_bundle_import_service.py` (`_import_instructions`):
  `status = item.status if options.publish_instructions else "draft"`, so
  everything except `archived` became `draft` under the default options.
- Same file (`_import_queries`): `if not options.publish_instructions ...: status = "draft"`.
- `backend/app/schemas/agent_bundle_import_schema.py`: `publish_instructions: bool = False`.
- The export side was already correct: `InstructionService.export_agent_bundle_zip`
  writes `status` and `load_mode` into each file's frontmatter, drafts and
  archived included. `load_mode` was already kept on import.

In the UI, **Active** is `published` and **Inactive** is `draft`
(`frontend/components/KnowledgeExplorer.vue`, `statusOpts`).

Why keeping the status is safe: import always creates a **new** agent, and each
imported instruction is scoped to that agent only (`data_source_ids=[ds_id]`).
Global instructions are never exported. Active instructions that come in can't
change how any existing agent behaves.

## Loop A — backend contract (self-contained)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/e2e/rbac/test_agent_bundle_import.py -m e2e --db=sqlite -q
```

`tests/e2e/rbac/test_agent_bundle_import.py` now asserts the general invariant
on both paths:

| Test | Invariant |
|---|---|
| `test_exported_agent_imports_into_another_environment` | the source agent has two published and one **draft** instruction; after export → import into a second org with **no options**, each keeps its own status, and the saved query stays `published` |
| `test_import_leaves_out_what_the_target_does_not_have` | a hand-written bundle with one `status: published` and one `status: draft` file imports as exactly that, with no `publish_instructions` sent |

Observed **before** the fix (app code stashed, new tests kept):

```
E  AssertionError: assert {'Album title...ls.': 'draft'} == {'Album title...: 'published'}
E  AssertionError: assert {'Rule': 'dra...': 'draft'} == {'Paused': 'draf...: 'published'}
2 failed, 3 passed
```

## Loop B — real UI, before/after (seeded demo data, no external services)

```bash
tools/agent/boot_stack.sh --dev            # pin BOW_ENCRYPTION_KEY first (see sandbox-feedback-loop)
cd backend && uv run python ../tools/agent/seed_org.py --demo
mkdir -p /tmp/import-loop && cd /tmp/import-loop
(cd <repo>/backend && BOW_OUT_DIR=/tmp/import-loop uv run python ../tools/agent/agent_import_status_setup.py)
node <repo>/tools/agent/agent_import_status_ui.cjs after "Music Store (after)"
```

The setup script gives the demo **Music Store** agent one more Active
instruction and one Inactive instruction ("Legacy invoice cutoff"), then exports
the agent. The UI script imports the zip through **New → Import agent**,
screenshots each step, and prints the imported statuses from the API.

For the **before** pass, stash `backend/app frontend locales`, **restart the
backend** (`--reload` can hang after a stash; see the sandbox-feedback-loop
skill), wait for Nuxt to recompile, and run with tag `before`.

| | Statuses the API reports for the imported agent |
|---|---|
| Source agent | 4 × `published`, `Legacy invoice cutoff` = `draft` |
| Before | 5 × `draft` |
| After | 4 × `published`, `Legacy invoice cutoff` = `draft` (identical to source) |

Screenshots: `media/pr/import-keeps-instruction-status/`.

## The fix

- `agent_bundle_import_service.py`: instructions take `item.status`, which the
  bundle parser already narrows to `published` / `draft` / `archived`.
  Queries keep `draft` / `published` and fall back to `draft` only for an
  unknown value.
- `agent_bundle_import_schema.py`: `publish_instructions` removed. The model
  doesn't forbid extra fields, so an older client that still sends it gets a
  200 and the key is ignored.
- `ImportAgentWizardModal.vue`: toggle, its state and the payload key removed.
  `agentImport.publishLabel` / `publishHint` removed from all 10 locale catalogs.

After the fix: `test_agent_bundle_import.py`, `test_instruction_export.py` and
`tests/e2e/test_agent_yaml_apply.py` pass together (17 passed).

## What this proves / regression notes

- A round trip keeps the status of every instruction and query. Both tests fail
  if the import goes back to forcing `draft`.
- Behaviour change (intended): a bundle from someone else now brings its Active
  instructions in Active. They only apply to the new agent the import creates.
- Not covered: the Git-sync import path (`instruction_sync_service`), which is
  a separate code path and was not changed.
