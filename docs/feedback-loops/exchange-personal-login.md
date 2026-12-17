# Feedback loop — Personal Exchange sign-in for every role

An administrator opening a per-user Exchange connector should see Sign in until they save their own Windows login. Replacing or deleting it must change which mailbox they can open.

## Root cause

The admin fallback in `backend/app/services/user_data_source_credentials_service.py:354` on the base revision reported system access without checking whether this policy permits it. The runtime made the same choice in `backend/app/services/connection_service.py:3826`. The management dialog in `frontend/components/EditConnectionModal.vue:160` only offered OAuth sign-in.

## Reproduce and verify

Use the backend development environment and the simulated EWS server bundled with the tests.

```sh
cd backend
TESTING=true .venv/bin/python -m pytest --db=sqlite -q tests/e2e/test_exchange_onprem.py -k personal_exchange
```

With the regression test alone, the admin case failed with `AssertionError: assert 'system' == 'none'`. The member case passed. The expanded test checks both roles with and without existing connection credentials.

## Fix and coverage

The registry flag for per-user connections without a shared login now governs status, management and user credential resolution. An anonymous reachability probe can still check the server challenge. Shared background indexing retains its separate scope.

The four cases check the active connector list, personal reads, replacement and sign-out. The admin cases also check management identity and the saved connection test. See [before](../../media/pr/exchange-personal/before-en.png), [after](../../media/pr/exchange-personal/after-en.png) and the [component flow](../../media/pr/exchange-personal/flow.gif). These are isolated Vue components with synthetic responses. A live Exchange deployment is outside this loop.
