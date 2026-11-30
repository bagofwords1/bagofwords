# Verify data tools in delegated runs

Both `investigate` and `validate` can save tracked queries, write CSVs and submit rows to eligible lists. Their goal instructions and stored profile names still distinguish the two kinds of run.

Before this change, at `5af79e95c:backend/app/ai/sub_agent_profiles.py:79`, the default organization setting left `investigate` missing all three tools. With the same setting, `validate` was missing none. Both profiles now use the same allowlist in `backend/app/ai/sub_agent_profiles.py`.

Run the regression checks on SQLite with a scripted model:

```sh
cd backend
TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db uv run pytest -q --db=sqlite \
  tests/unit/test_sub_agent_data_catalog.py \
  tests/unit/test_sub_agent_prompts.py \
  tests/e2e/rbac/test_sub_agent_list_submit.py
```

The catalog check exercises the registry's sub-agent mode filter for both profiles. The list test delegates one child of each type in separate reports, observes the list-specific tool in the planner catalog, then reads the saved row back through the API. Each child finishes with one row saved. The child catalog excludes list schema editing and further delegation.
