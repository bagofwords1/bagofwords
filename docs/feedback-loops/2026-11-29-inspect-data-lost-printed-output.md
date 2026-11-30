# Feedback loop — inspect_data loses what the inspection printed

**Report.** In live runs with Claude Haiku 5.5, sub-agents inspecting small SQLite
agents logged `code sandbox: done … rows=None` followed by `rows=1`. The tool row was
`success` ("Inspection finished for: …"), yet the sub-agent said "No query results
were returned" and finished `blocked`. The stored `execution_log` held only the
soft-failure text "Code executed but returned None or an empty DataFrame (0 columns)…".
Other runs ended "Inspection failed for: …" on correct single-agent SQL.

## Root cause

Two defects, one in each layer. Neither is in the sandbox hand-back:
`runner.py` logs `rows=None` exactly when the child sent `kind: "none"`, and that is
what `child.py` `_result_frame` sends when `generate_df` returns `None` or a
non-DataFrame.

1. **The prompt allows what the executor rejects.**
   `backend/app/ai/agents/coder/coder.py:1225`, the inspection prompt, says:
   *"**Return**: The inspected dataframe or `None`. The `print()` output is the primary
   deliverable."* But the soft-failure guard in
   `backend/app/ai/code_execution/code_execution.py` (`generate_and_execute_stream_v2`,
   the "returned None or an empty DataFrame (0 columns)" branch) treats any
   frameless return as a stub that never queried. It discards the attempt, printed rows
   included, and regenerates. With the default `limit_code_retries` of 2 this either
   uses up the retry (`rows=None`, then `rows=1`) or fails a correct inspection when
   both attempts print and return `None`.
   Rerunning "the exact generated program" by hand did not show this, because the
   stored `code` is the *last* attempt's code: attempt 1's code survives only in the
   retry feedback.
2. **The observation kept the longer log, not the successful one.**
   `backend/app/ai/tools/implementations/inspect_data.py` built `details` from the
   streamed `stdout` events, which include the retry feedback, and replaced them with
   the final `execution_log` only `if len(full_log) > len(output_log)`. The retry
   feedback (~420 chars) is longer than a 3-row peek, so the retry's rows never
   reached the planner. `backend/app/ai/tools/mcp/inspect_data.py` had the same merge.

## Fix

- `generate_and_execute_stream_v2(..., printed_output_is_result=False)`: when a caller
  opts in (both inspect_data tools), an attempt that returned no frame counts as a
  success when it printed something of its own *and* read data: a query that did not
  fail, or a file. A stub that never touches the source is still soft-failed and
  regenerated. `create_data` and `write_csv` keep the strict guard.
- `execution_log` and `exec_df` are reset at the start of each execution attempt, so
  the reported stdout always comes from the attempt that produced it.
- inspect_data: on success, `details` and `execution_log` come from the successful
  attempt's stdout. If nothing was printed, a 5-row preview of the returned frame is
  used instead. On success after retries, `retry_summary` says so. A failure keeps the
  streamed errors and appends the last attempt's stdout.

## Run the loop

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
.venv/bin/pytest tests/unit/test_inspect_data_printed_output.py -q -o log_cli=true --log-cli-level=INFO
```

`tests/unit/test_inspect_data_printed_output.py` drives the real `InspectDataTool`
(the real `Coder.generate_inspection_code` with a scripted LLM) against a real SQLite
file, with code running in the subprocess sandbox (log: `landlock=applied`,
`rows=None` for the print-and-return-None attempt).

| Test | Before | After |
|---|---|---|
| print + `return None` / `return {"orders": df}` → one attempt, rows in `details` | **fail**: regenerated twice, "Inspection failed" | pass |
| failed attempt → retry (frame / None) → `details` holds the retry's rows | **fail**: `details` = only the error/soft-failure text | pass |
| frame returned, nothing printed → preview in `details` | **fail**: "No output produced." | pass |
| stub that never queries → still regenerated with soft-failure feedback | **fail**: soft-failure text hid the retry's rows | pass |

Before = the same test run against the code with `code_execution.py` and
`inspect_data.py` reverted.
