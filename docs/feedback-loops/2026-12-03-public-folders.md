# Public folders: inherited state, move warning, excluded items

Folders can be public: every workspace member views them as if shared as Viewer.
That access already flowed down to inheriting subfolders and agents, but three
places did not say so:

1. **Move preview.** `PUT /folders/items/{kind}/{id}/placement` with `preview`
   compared only grant rows, so moving an agent or folder into a public folder
   (directly or through an inheriting subfolder) reported "Inherited access
   stays the same" while the move opened it to the whole organization.
2. **Children.** A subfolder of a public folder showed its Public toggle off and
   no "Everyone" row, though every member could query it.
3. **What stays out.** Nothing told a manager that limited-access subfolders and
   agents with their own access list are not opened by public.

## Behavior now (Drive-like)

- The move preview adds an "Everyone in the organization: — → Can query" line
  (or the reverse when moving out). It is shown even when the rest of the
  audience is hidden from the mover: a public folder is visible to every member,
  so naming it leaks nothing. Limited-access items get no line, since the move
  does not open them.
- `GET /folders` returns `public_via: {id, name}` (nearest public ancestor
  reached through inheriting folders, only if the caller can view it) and, for
  managers only, `public_excluded: {folders, agents}` counted across the whole
  inheriting branch.
- Folder settings: inherited public shows the toggle on and locked, with
  "Public because {name} is public", and an "Everyone in the organization · Via
  {name}" row. A notice lists limited-access subfolders and agents left out
  whenever the folder is effectively public.

## Loop

Sandbox: `tools/agent/boot_stack.sh --dev`, `seed_org.py`, then a seed script
through the API: `Analytics` (public) → `Sales` → `EMEA`, a limited-access
`Compensation`, agents `Revenue`, `EMEA pipeline`, `Payroll` (own access list),
and a private `Finance team` folder with `Budget`.

- API layer: `GET /api/folders` returned `public_via=Analytics` for Sales and
  EMEA, none for Compensation; `public_excluded` `{folders:1, agents:1}` on
  Analytics.
- UI: Playwright signed in as the seeded admin, opened Analytics and Sales, and
  previewed moving `Finance team` into `Analytics / Sales / EMEA`. Captured with
  the change stashed (before) and applied (after), plus Hebrew (RTL).
  Screenshots: `media/pr/ai-busy-knuth-q0h5yf/`.
- Tests: `backend/tests/e2e/rbac/test_public_folders.py` (4 tests). With the
  previous `routes/folders.py`, the two new tests fail; with the change, all
  pass. Folder/RBAC suites touching placement and folders: 157 passed, 1 skipped
  (SQLite).

Not run: PostgreSQL, frontend type check/lint, the full e2e suite.

Gotcha: stashing backend code under the running `--reload` backend hung the
reload ("Waiting for background tasks"); restart the stack instead of waiting.
