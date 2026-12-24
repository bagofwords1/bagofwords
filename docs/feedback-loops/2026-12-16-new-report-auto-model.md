> **Later change:** with the router off, the unpinned pick is now labelled
> "Default · <model name>" instead of "Auto". What is sent and stored is
> unchanged. The script below checks the new labels, so its output differs from
> the runs recorded here.

# Feedback Loop — "for new reports, always show Auto in PromptBoxV2; for old reports, keep the selection"

The ask: a new report should open with the model picker on **Auto** every time.
An existing report should keep the model stored on it. Before this change,
Auto was offered and preselected only when the org's Auto model router
(`model_routing`, Enterprise) was on. With the router off (the default, and
the only state a community install can be in), the home page and the draft
page opened on the user's or org's default model. Sending the first prompt
then **pinned that model on the new report** (`reports.model_id`), so later
changes to the default never reached it.

## Root cause (validated)

- `frontend/components/prompt/PromptBoxV2.vue` `loadModels()`: with no
  `initialModel`, the box picked `AUTO` only `if (routingOn.value)`. Otherwise
  it picked `is_user_default` → `is_inherited_default` → `is_default` →
  `models[0]`, a concrete model id.
- `PromptBoxV2.vue` `createReport()`: `if (payload.model_id) body.model_id = …`.
  A concrete id is truthy, so the new report row got that model pinned.
  Auto maps to `null` and sends nothing.
- `PromptBoxV2.vue` picker: `:show-auto="routingOn"`. The Auto row was hidden
  with the router off, so the user could not get back to "unpinned".
- Backend: `model_id = null` is already valid either way.
  `CompletionService` resolves it per run (`completion_service.py`,
  `_resolve_completion_models`). It routes when the router is on, and otherwise uses
  `get_default_model_for_report` → user default → org default. No backend
  change is needed.

## Loop A — deterministic reproduction (stub LLM, router off)

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo
uv run python ../tools/agent/setup_stub_llm.py          # "Stub", org default
# add a second, non-default model ("Stub B") so "kept" ≠ "fell back to default":
#   POST /api/llm/providers {name:"Stub B", provider_type:"custom", models:[{model_id:"stub-b", name:"Stub B", ...}]}
uv run uvicorn --app-dir ../tools/agent stub_llm:app --port 9099 &   # optional: lets the sent prompt complete
cd ../frontend && node ../tools/agent/verify_new_report_auto_model.mjs
```

The script marks onboarding done and then checks each case through the real UI.
It creates the "old" reports through the API. Observed **before** the fix:

```
router on: false; models: Stub, Stub B
FAIL  home shows Auto  — label="Stub"
FAIL  new report (draft) shows Auto  — label="Stub"
FAIL  picker lists Auto
FAIL  sent new report is not pinned to a model  — POST body model_id="ef078474-…"; report.model_id="ef078474-…"
FAIL  new report still shows Auto after send  — label="Stub"
PASS  old pinned report keeps its model  — label="Stub B", expected "Stub B"
FAIL  old unpinned report shows Auto  — label="Stub"
6 check(s) FAILED
```

## The fix

- `PromptBoxV2.vue` `loadModels()`: a stored, still-enabled `initialModel`
  wins (old reports, and the existing watcher applies it once the report
  loads). Anything else opens on `AUTO`, whether the router is on or off.
- `PromptBoxV2.vue` picker: Auto is always listed. Its sub-line is
  `prompt.modelAutoHint` ("Router picks the best model") when the router is
  on, and the new `prompt.modelAutoDefaultHint` ("Uses your default model")
  when it is off.
- `ModelPickerPanel.vue`: new optional `autoHint` prop. Other callers fall
  back to the router wording, so nothing changes for them.
- `locales/*.json`: `prompt.modelAutoDefaultHint` added to all 10 catalogs.
  The key-drift counts per catalog are unchanged.

Observed **after**:

```
router on: false; models: Stub, Stub B
PASS  home shows Auto  — label="Auto"
PASS  new report (draft) shows Auto  — label="Auto"
PASS  picker lists Auto  — Auto Uses your default model
PASS  sent new report is not pinned to a model  — POST body model_id=undefined; report.model_id=null
PASS  new report still shows Auto after send  — label="Auto"
PASS  old pinned report keeps its model  — label="Stub B", expected "Stub B"
PASS  old unpinned report shows Auto  — label="Auto"
ALL CHECKS PASSED
```

With the stub LLM running, the prompt sent from the new report completes on
the org default and the report stays unpinned:

```
report 253c0b64-… model_id None
user success stub
system success stub
```

## What this proves / regression notes

- New reports (home, `/reports/new`) open on Auto, and sending from them leaves
  `reports.model_id` null. The default is resolved per run on the server, so a
  later change to the user or org default reaches these reports.
- Old reports that have a model stored keep it. Old reports with nothing stored
  were already running on the default, and now show that as "Auto" rather
  than the default model's name.
- With the router on, nothing changes: that path already opened on Auto. It is
  not exercised here because enabling `model_routing` needs the Enterprise
  license.
- The scheduled-task and trigger forms embed the same box. A task with no
  stored model now shows Auto and saves `model_id = null`; before, re-saving
  it pinned the default. Both forms already map Auto to `null` through
  `getModel()`.
