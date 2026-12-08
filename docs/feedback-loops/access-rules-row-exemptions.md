# Access rules: row-filter exceptions (users, groups, roles)

**Ask:** a connection's access rules filter a table per person (e.g. an
`owner_email` column matched to the reader's email, or a grant table). A
few members — auditors, finance, a named user — should be excluded from that
filtering and see every row, on any connector (QVD, Postgres, MSSQL, …).

## Root cause

There was no way to express "everyone is filtered except these people".
`CompanyPolicy` (`backend/app/data_sources/fabric_company_rls.py`) only had
per-table rules plus a default rule, and `protect_query` always injected the
row predicate. Admins could only work around it by adding grant rows for every
company/value to each exempt person — which breaks as soon as a new value
appears, and can't target a group or role.

## The fix

- **Policy:** `CompanyPolicy.row_exemptions` — up to 100 `RowExemption`
  entries `{principal_type: user|group|role, principal_id}`. Strict schema
  (no extra fields, id pattern, no duplicates). Existing policies parse
  unchanged (`()`).
- **Matching:** `row_exemption(policy, identity)` matches by **id only**
  against `Identity.user_id` / `group_ids` / `role_ids`. Group or role
  *names* never match; an identity without a `user_id` never matches.
- **Scope — rows only:** `protect_query` drops the row predicate for an exempt
  reader. Column limits, hidden tables (no rule), the grant table, and the
  single-SELECT surface all still apply. The no-access explanation never fires
  for an exempt reader.
- **Executors:** SQLite and DuckDB re-validate the policy catalog per
  statement; the grant-key type check now runs only when the grant table is
  part of the statement (an exempt statement doesn't join it).
- **Publish checks:** `check_row_exemptions` refuses to publish when a listed
  user, group or role no longer exists in the org (`PolicyMappingError`, live
  policy untouched). The activation audit entry lists the exemptions.
- **Query history:** the stored protected statement is prefixed
  `/* row filters skipped: exception for <type> <id> */` so reviewers can see
  why a query was unfiltered.
- **Preview API:** `_preview_access_rules` returns `row_exemption` for the
  previewed reader.
- **UI:** `ConnectionAccessRules.vue` gets a "Row filter exceptions" card
  (add member/group/role picker, list with type icons and member counts,
  warning for groups synced from an identity provider, error for principals
  that no longer exist), a preview note ("Sees every row: exception for …"),
  and a publish-dialog line. Strings in `locales/{en,es,he}.json`.

## Loop A — unit + e2e (deterministic)

```bash
cd backend
BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true \
  uv run pytest tests/unit/test_access_row_exemptions.py -q
# 10 passed   (SQLite, DuckDB, QVD via qvd2parquet, malformed input, no-op policy)

BOW_ACCESS_MUTABLE_FIXTURE=1 BOW_ACCESS_POSTGRESQL='{…}' BOW_ACCESS_MSSQL='{…}' \
  uv run pytest tests/e2e/test_access_row_exemptions.py -q
# 3 passed   (sqlite, postgresql, mssql — 40 members each)

cd ../frontend && node --test tests/unit/accessRules.mjs
# pass 12, fail 0
```

The e2e test seeds 40 members and exempts: user 0, the Auditors group
(members 1–3), and the Finance role (assigned to member 4 and to the
Controllers group, members 5–6). Per dialect it checks every member's preview
row count, that `margin` stays hidden for exempt readers, that joining or
leaving a group takes effect without republishing, that a deleted group blocks
publish with 400 and leaves the live policy intact, that a member can't edit
the policy (403/404), that the built-in admin role can be exempted, that
removing all exemptions filters everyone again, and the history marker.

**Mutation check:** with the exemption short-circuit disabled in
`protect_query`, 3 unit tests fail and the e2e fails with `assert 1 == 84` —
restored, all green.

**Regression sweep:** 145 access-rule unit tests and 488 tests across the
policy/viewer suites pass; integration revocation suite 21 passed, 3 skipped
(Oracle, no server).

## Loop B — live stack on PostgreSQL + MSSQL, 40 people

`tools/agent/access_row_exemptions_live.py` drives a real backend:

```bash
python tools/agent/access_row_exemptions_live.py serve    # sandbox backend, rls/custom_roles license
python tools/agent/access_row_exemptions_live.py seed     # org, admin + 40 named members, groups/roles,
                                                          # pg public.* and mssql dbo.* orders/invoices/grants,
                                                          # publishes the policy with exemptions
python tools/agent/access_row_exemptions_live.py verify   # previews every member on both warehouses
```

`verify`: 40 members × 2 warehouses, **FAILURES: 0**. Exempt members see all
84 orders and 25 invoices; everyone else sees only their own 1–3 orders and
the invoices their grants allow (one member with no grants sees 0).

Screenshots were driven with Playwright against `yarn dev` on that backend
(`media/pr/access-row-exemptions/`):

| Before | After |
|---|---|
| ![before](../../media/pr/access-row-exemptions/before-list.png) | ![after](../../media/pr/access-row-exemptions/after-list.png) |
| ![before preview](../../media/pr/access-row-exemptions/before-preview-exempt.png) | ![after preview](../../media/pr/access-row-exemptions/after-preview-exempt-panel.png) |

Also: `after-add-picker.png`, `after-exemptions-synced.png`,
`after-preview-filtered-panel.png`, `after-publish-dialog.png`,
`after-exemptions-he.png` (Hebrew, RTL). Browser console: no errors.

## What this proves

- One policy list exempts a user, everyone in a group, or everyone holding a
  role, on file connectors (SQLite/DuckDB/QVD) and on Postgres and MSSQL.
- Exemptions only lift row filters; column limits and hidden tables still
  hold, so an exception can't be used to read the grant table or a margin
  column.
- Matching by id means renaming a group, or creating one named like an id,
  can't grant access; a deleted principal blocks publish instead of silently
  lingering.
- Group membership changes apply on the next query, without republishing.
