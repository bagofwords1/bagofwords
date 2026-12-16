# Dashboard filter fails on a saved single choice

A dashboard originally took one region. After an edit it takes multiple regions. Opening the existing link with `?qp_region=East` should keep East selected and allow a second choice.

## Root cause

The editor restored a scalar directly from the URL. Stored query results and defaults could also retain a scalar after a declaration changed to a list. The query runner accepted that shape, but the filter called `.map` on the string and failed before the user could change it.

## Local replay

With local test dependencies, browser and vendored scripts installed, run from the repository root.

```sh
(cd frontend && node --test tests/unit/{artifactFilterUpgrade,artifactFrameRefreshInPlace,viewerInput}.mjs)
(cd backend && TESTING=true .venv/bin/python -m pytest --db=sqlite -q tests/unit/test_data_app_contracts.py)
```

In a disposable checkout, retain the new tests and restore the application files from `9be08b2c` to see the three frontend failures. The frame test returned `'East'` instead of `['East']`. The browser reported `(props.selected || []).map is not a function`. Shared dashboard defaults had the same shape mismatch.

## Fix and evidence

- `frontend/utils/viewerInput.ts:20` wraps a saved scalar for a list declaration. The editor uses this helper at `frontend/components/dashboard/ArtifactFrame.vue:3368`. Shared views use it when seeding applied and default values.
- `backend/app/services/artifact_payload.py:384` applies the same rule to stored values in previews. Null, existing arrays and other parameter types keep their shape.
- `frontend/public/libs/artifact-globals.js:2209` accepts a scalar directly and ignores null selections in older generated controls.

All 30 focused frontend checks passed after the fix. The frame test changes the declaration, reopens the saved link and restores both selections on the next load. The browser test checks the actual messages sent after adding West and clearing all. The server preview uses stored inputs and cannot see a private tab's URL.
