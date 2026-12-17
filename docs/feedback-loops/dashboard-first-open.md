# First open reports “UI is not defined”

A tab can outlive a deployment. The synthetic replay opens a newly generated page with the previous iframe and with the current iframe. It records the first render result without refreshing or regenerating.

## Root cause

In revision `2d157a56e`, `frontend/components/dashboard/ArtifactFrame.vue:1330` forwards only the rendering runtime. Its `frontend/utils/artifactIframe.ts:243` has no component library in the script list. Even with a correctly versioned API response, the first component reference fails. The current iframe reads the additional UI version and loads the library.

## Local replay

With the repository test dependencies, browser and vendored libraries installed, run from the repository root. The comparison revision must be available locally.

```sh
out=$(mktemp -d)
git show 2d157a56e:frontend/utils/artifactIframe.ts > "$out/artifactIframe.ts"
git show 2d157a56e:frontend/public/libs/artifact-globals.js > "$out/artifact-globals.js"
(cd backend && TESTING=true BOW_FIRST_OPEN="$out" .venv/bin/python -m pytest --db=sqlite -q tests/e2e/test_create_artifact_replaces.py -k first_open)
node frontend/tests/replay/artifactFirstOpen.mjs "$out" "$out"
```

To reproduce the failure in a disposable copy, keep the replay tests and restore the application files touched by the fix from `c1138a15`. The API test writes synthetic payloads before its compatibility assertion. Run the browser command even when that assertion fails.

## Fix and result

`backend/app/services/artifact_ui.py:28` supplies a blocking library script in the response copy for browser fetches without the new capability header. It skips the compiled shortcut for that copy. The original code, compiled cache and older dashboards stay unchanged. The response varies by both headers.

Before the fix the current iframe reported `ready` and the old one reported `ARTIFACT_ERROR: UI is not defined`. After the fix both reported `ready` with the same screenshot. This verifies a mixed-version deployment with an older tab that sends fetch metadata. It cannot establish which assets any particular browser had cached.
