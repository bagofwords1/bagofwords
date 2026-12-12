# Dashboard UI and saved-page replay

A thumbnail can show the wrong total even when the open dashboard is correct. Save the time series before the goal in the page's binding list and create the two datasets in the opposite order. A report-order lookup then reads one goal row as a time series. The synthetic preview showed 0 for one period. The saved order gives 611 over 12 periods.

Both draft and published previews use the same ordering as exports in `backend/app/services/artifact_payload.py:105`. Check both callers in `backend/app/services/thumbnail_service.py:306` and `:395`. This correction applies with either flag value.

## Replay locally

Use the repository's test dependencies, local browser and vendored assets. From the repository root, with the comparison revision available locally, run the following in a disposable test checkout.

```sh
node frontend/tests/unit/artifactUI.mjs
run=$(mktemp -d)
(
  cd backend &&
  TESTING=true BOW_PARITY_DIR="$run" .venv/bin/python -m pytest --db=sqlite -q tests/e2e/test_artifact_legacy_parity.py
) &&
PARITY_MAIN=origin/main PARITY_BASE=HEAD node frontend/tests/replay/artifactLegacyParity.mjs "$run"
```

Without the output directory the backend samples three edits and checks thumbnail equality. With it, nine synthetic layouts each receive five edits. The browser compares the originals at 1440, 768 and 390 pixels, exercises the edited pages and opens their standalone exports. Inspect any mismatched captures in the temporary directory. The table case permits limited rounding differences. A nonvisual edit must preserve the draft image exactly and the published image must match.

## Rollout

New dashboards use UI v1 by default. Ordinary edits preserve the saved runtime and component versions, including absent fields. A full rebuild uses the current rendering runtime and retains the saved component version unless an upgrade is requested. Set `BOW_ARTIFACT_UI_V1=0` to disable new usage and upgrades. Keep the versioned assets available for existing pages. See `backend/app/services/artifact_ui.py` for the version selection rules.
