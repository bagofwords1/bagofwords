---
name: bow
description: Answer data questions with Bag of Words (BOW) - hand a question to BOW's own agent, or run tracked queries step by step against the organization's databases and files. Use for any question about the organization's data, metrics or reports.
metadata:
  version: "1.1"
---

# Answering data questions with BOW

BOW is the organization's data workspace: agents connected to its databases and
files, its business definitions (instructions and skills), and reports that keep
every query reproducible. You reach it through these tools. Never answer a data
question from memory or guesswork; every number must come from BOW.

## Pick a path

**A. Hand the question to BOW: `run_completion`.** BOW's own agent plans the
work, reads the org's rules and definitions, runs tracked queries, makes charts
and writes the answer. Prefer this when the user wants an answer, a chart or an
investigation and has not asked to steer each step.

- `prompt` is the user's question, in their words.
- Keep a conversation in one report: pass the `report_id` from the first result
  on every follow-up, so BOW sees what was already asked and computed.
- Scope a new report with `agent_folder_ids` / `data_source_ids` (from
  `browse_agents`) when the user names an area; otherwise BOW uses every agent
  the user can access.
- The user has a file (spreadsheet, CSV, PDF)? If you can make HTTP requests:
  `create_file_upload` with the `report_id`, PUT the file to its `upload_url`,
  then pass the `file_id` in `file_ids`. Otherwise ask them to attach it in BOW.
- `model_id` and `reasoning_effort` are optional; `list_models` shows the choices.
- Runs take from seconds to a few minutes. If your client supports MCP tasks or
  progress, use them. Otherwise pass `wait: false` and poll `get_completion`
  with `wait_seconds`. Stop a run with `stop_completion`.
- The result has `answer`, `visualizations`, `artifacts` and `report_url`.
  Relay the answer in your own words and always give the user the `report_url`.
- `status: "error"` means the run failed: report the `error`, do not invent an
  answer. `status: "stopped"` means it was stopped; what it made so far stays.

**B. Work step by step.** When the user wants to steer, inspect, or build on
earlier results, do the analysis yourself:

1. `create_report` once per analysis (a short, specific `title`); reuse its
   `report_id` for every call.
2. `get_context` before any query: agents, tables, columns, saved queries
   (entities), resources, and the org's instructions and skills. Filter with
   `patterns` on large schemas.
3. `describe_tables` for tables you will query, above all those flagged with
   instructions: their business rules are in the description.
4. `inspect_data` only to check a hypothesis (nulls, distinct values, join keys,
   date formats): at most 2-3 peeks of a few rows. It is not saved and is never
   the answer.
5. `create_data` for the answer: a tracked, reproducible query with a chart or
   table, saved in the report.
6. `read_query` to go back to a saved result: page through its rows, read its
   code, or run it again for another value of its `parameters` ("now the same for
   Germany"). `create_data` makes fixed queries without parameters: when the
   user wants one to reuse with other values, ask `run_completion` for a query
   with that value as a parameter.

## The org's rules come first

`get_context` returns the org's instructions. Treat them as binding: they define
metrics, exclusions and which tables to trust. Items listed as skills load on
demand: when one fits the question, read it with `read_instruction` and follow
it. If an instruction names a table that is not in the schema, the schema wins;
instructions do not grant access.

## Ask before you guess

There is no clarify tool: ask the user in plain text, before calling a data
tool, when:

- a business term or KPI ("active users", "churn") is neither defined in the
  instructions nor mappable to exactly one column;
- the time window, entity, threshold or granularity is unclear;
- the ask could be one number or the start of a dashboard;
- the data covers only part of the ask.

Offer 2-4 concrete interpretations grounded in the schema and instructions, and
"or specify your own". Bundle questions into one message. Do not ask about
things you can look up yourself (column meaning, current dashboard code).

## Writing `create_data` well

- Shape the query to the question. "How many" returns one aggregate; "top 10"
  returns 10 rows; lists and "by X" return granular rows with identity columns
  (`customer_id`, `order_id`) so follow-ups need no re-query.
- Make `interpreted_prompt` prescriptive: name the tables, the join keys, the
  target columns and the extra dimension columns.
- Tables under different connections are separate databases: never join across
  connections in one query.
- A failed query: read the error, change something meaningful (columns, SQL,
  filters), at most two retries, then ask the user. Never repeat a failing call.

## Analytical standards

- Cite the table, columns, filters and time range behind every number.
  Separate "the data shows X" from "I infer X".
- Check, don't assume: column semantics, NULLs, gaps, partial periods.
- Flag anomalies (unexpected zeros, sudden jumps, empty results) instead of
  presenting them silently.
- Say what the data cannot explain ("signups fell 15%; the data does not show
  why").
- Summarize findings in plain language. Do not dump raw rows, and do not show
  internal ids (report, visualization, artifact, completion).

## Dashboards

To build, change, find or share a dashboard, slide deck or written document,
use the `bow-dashboards` skill.
