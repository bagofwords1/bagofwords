# Feedback loop: new tables activate themselves, per agent

**Request.** A new table on a connection joined every agent switched off, and a
manager had to notice it and tick it. An agent can now activate new tables by
itself, per connection, narrowed with `*` patterns, and tells its managers when it did.

## Behaviour under test

| Situation at refresh | Result |
|---|---|
| Rule off (default) | New table is added inactive, nobody is notified |
| Matches include, not exclude | Active; managers get "N new tables activated on X" |
| Doesn't match | Added inactive, silent; listed in the page's banner |
| Turned off by a manager, dropped, re-created | Stays off |
| Table removed or changed in the same refresh | Still reads "schema changed"; the new tables are listed separately |
| Agent had no active table | Managers are still notified |
| Previous notification dismissed | The next activation notifies again |
| Crawl made with one person's sign-in, or a BOW custom table | Never activated |

Policy: `backend/app/services/new_table_policy.py`. It is applied in
`DataSourceService.sync_domain_tables_from_connection` and stored in
`data_source_connection_settings.settings["new_tables"]` (no migration).

## Reproduce

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py
```

1. Start a throwaway PostgreSQL with schemas `analytics` and `raw`, and create an
   agent on it. A second connection (SQLite) shows that the setting is per connection.
2. Agent → Tables → cog next to Reload. Turn Warehouse on, include `analytics.*`,
   exclude `*salaries*, *_tmp`, Save.
3. `CREATE TABLE analytics.shipments`, `CREATE VIEW analytics.revenue_by_region`,
   `CREATE TABLE analytics.load_tmp`, `CREATE TABLE raw.sessions`, then Reload.
4. Expect the first two active, the last two inactive, one notification.

Reload reports each connection separately: wait for all of them before asserting.

Tests:

```bash
cd backend && TESTING=true BOW_DATABASE_URL=sqlite:///db/unused_test.db \
  uv run pytest --db=sqlite tests/unit/test_new_table_policy.py tests/e2e/test_auto_activate_new_tables.py
cd frontend && node --experimental-strip-types tests/unit/newTables.mjs
```

## What the loop found and fixed

- The agent tree beside the table list kept its old copy after a save or a reload.
- On a narrow page the settings panel was cut off at the left edge.
- In Hebrew, connection names in the panel drifted away from their icons.

## Evidence

`media/pr/auto-activate-new-tables/`: `before-tables.png`, `after-settings.png`,
`after-reload.png`, `after-notification.png`.

## Not covered

No LLM was configured, so an agent answering a question from an auto-activated
table was not exercised; it reads the same `is_active` flag as a hand-ticked one.
