# Feedback loop: Builder / Regular seat limits

Licenses can now cap **Builder** and **Regular** seats separately
(`max_builder_users`, `max_regular_users`), next to the existing `max_users`.
BOW classifies every member, shows the usage, and refuses any change that newly
exceeds a cap with a 402 that names the cap that was hit.

## Counting rule (`backend/app/core/seats.py`)

A member is **Regular** when all of their effective permissions
(`resolve_permissions`) fall inside this allowlist. Any permission outside it
makes them a **Builder**.

| Scope | Allowed for Regular |
|---|---|
| Org | `DEFAULT_MEMBER_PERMISSIONS` + `use_agent_sandbox` |
| data_source | `view`, `view_schema`, `query` |
| folder | `view`, `browse` |
| project | `view`, `manage` |
| sandbox_environment | `use` |
| llm_model | `use` |

- App users are Regular.
- Pending invites are classified by the role and groups staged on them.
- Service accounts hold no seat.
- Classification is bulk: seven queries per org, no per-member resolver call.
  A test asserts it equals `seat_type(resolve_permissions(...))` for every member.

## Enforcement

- **The guard.** A session-level commit guard (`install_seat_guard`) works in three steps:
  1. It snapshots usage before the first flush that touches seat-relevant rows.
  2. At commit it locks the org row on Postgres (`FOR NO KEY UPDATE`) and recounts.
  3. It refuses the commit when a capped count is above its cap *and* higher than before.
  - Orgs already over a cap are grandfathered, and demotions always pass.
  - This one guard covers invites, CSV import, role assignments, role-definition
    edits, group membership, grants and agent creation.
- **IdP and signup paths** skip a refused membership instead of failing the whole sync:
  - LDAP sync and OIDC group sync count the skip (`seat_limit_skipped`).
  - Domain signup and chat auto-provisioning also skip.
  - SCIM user creation pre-checks the seat for the role.

## Sandbox run (license signed with a dev keypair, never the production key)

| Step | Result |
|---|---|
| Activate license (total 10, builders 2, regulars 3) | Accepted; Seats shows 1/2, 3/3, 4/10 |
| Invite a member while regulars are full | `402 license.regular_seat_limit`, localized toast |
| Invite an admin (builders 1→2) | 200 |
| Invite another admin | `402 license.builder_seat_limit` |
| Replacement license (builders 4) | Caps update immediately; the same admin invite succeeds |
| Legacy license (`max_users` only) | Per-type caps show unlimited; only the total is enforced |

| Before | After |
|---|---|
| ![](../../media/pr/seat-types/before-license.png) | ![](../../media/pr/seat-types/after-license.png) |
| ![](../../media/pr/seat-types/before-members.png) | ![](../../media/pr/seat-types/after-members.png) |

![Regular cap toast](../../media/pr/seat-types/regular-full-result.png)
![Builder cap](../../media/pr/seat-types/builder-full-result.png)
![Renewed license](../../media/pr/seat-types/renewed-license.png)
![Legacy license](../../media/pr/seat-types/legacy-license.png)

## Tests

- `tests/unit/test_license_limits.py`: claim parsing with a dev-signed RS256 key.
- `tests/e2e/rbac/test_seat_types.py`: allowlist cast, bulk-vs-resolver parity, promotion/demotion.
- `tests/e2e/rbac/test_seat_limits_enforced.py` covers:
  - grant, admin role and role-definition edits;
  - group promotion and pending invites;
  - regular cap 0 and 2, the total cap, and unlimited;
  - grandfathering, and seats moving on promotion or demotion;
  - the OIDC and LDAP skip;
  - Postgres concurrency, mutation-checked: without the lock both commits pass.
- Results:
  - SQLite: 32 passed, 1 skipped (the concurrency test needs Postgres).
  - Postgres: 33 passed.
  - Adjacent suites (rbac, org isolation, LDAP, OIDC, SCIM, membership, import, license): 2357 passed.
  - 6 setup errors in `test_list_files_persist_per_user.py` come from the container's `REQUESTS_CA_BUNDLE`, not from this change.

## Limits

- An IdP sync skips membership by membership, so which members get skipped
  when a cap is reached depends on the order of the sync.
- On SQLite, concurrent safety relies on its single writer.
- The licensor side (issuing the two claims, rejecting `max_builder_users=0`,
  carrying them over on renewal) lives in `bow-licensor`, which this change does not touch.
