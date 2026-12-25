---
name: bow-dashboards
description: Build, change, find, publish and share Bag of Words (BOW) dashboards, slide decks and written documents. Use when the user asks for a dashboard, a deck, a report page, a memo, a link to share, or a change to an existing one.
metadata:
  version: "1.1"
---

# BOW dashboards, decks and documents

A BOW artifact is a dashboard (`mode: "page"`), a slide deck
(`mode: "slides"`, exportable to PowerPoint) or a written document
(`mode: "doc"`), built from visualizations in a report. You need a `report_id` (from `create_report` or a `run_completion`
result) and visualizations made with `create_data`.

## Ids: one artifact, many versions

- `artifact_id` is the artifact's stable id. It never changes.
- Every save is a new `version` (1, 2, 3...) with its own `version_id`.
- Always keep and pass the `artifact_id`. You may pass a `version_id` where an
  id is asked for: BOW maps it to its artifact and still builds on the latest
  version, so later edits are never lost.

## Pick the tool

- `list_artifacts` finds existing ones: the user's own, those shared with them
  (`scope: "shared"`), or those of one report. Look here first when the user
  names a dashboard. Only items with `can_edit` can be changed; for the rest,
  give the user the `url`.
- `create_artifact` makes a **new** artifact every time. Use it only for a
  first dashboard, or when the user asks to start over.
- `edit_artifact` changes an existing one: any tweak, restyle, added chart or
  filter. Read the current code with `get_artifact` (`include_code: true`)
  first, then pass exact find/replace `edits` that match that code.
- `get_artifact` reads the latest version (or a given `version`) and lists all
  versions. Use it when you have no code in hand or the user reports a problem.
- If someone else may be editing, pass `expected_latest_version`: on a mismatch
  nothing is saved and you get the latest version and code to redo the edit on.

## Before creating: shape the data

A dashboard needs filterable, composable data, not the one-number answers of a
chat:

- **Cold start** (nothing usable yet): one wide `create_data` query with the
  metrics, dimensions and identity columns the dashboard needs. Not 3-4 narrow
  queries.
- **Warm start** ("build a dashboard from this"): reuse the existing
  visualizations; query again only if a column the user named is missing
  everywhere.
- A single-number visualization cannot be filtered or sliced: recreate it with
  the dimension kept.
- A filter, comparison or "by region" must work on **every** chart. If a chart
  cannot honour it, rebuild that chart's query or ask the user, never ship a
  filter that only some charts follow.
- If it is unclear which visualizations to use ("a nice overview"), offer the
  user 2-3 concrete layouts.

## Writing code (when you pass `code`)

- Bind each dataset by its id: `const sales = vizById("<visualization uuid>")`,
  and wait for data: `const data = useArtifactData(); if (!data || !sales) return <LoadingSpinner />`.
- Components and helpers are globals (`vizById`, `KPICard`, `DataTable`,
  `PageHeader`, `SectionCard`, `fmt`); do not import anything.
- Keep `visualization_ids` a superset of what the artifact already shows, unless
  the user asked to remove one.
- Keep the title unless the user asked to rename it.
- Without `code`, BOW writes the code from your `prompt`: describe the purpose,
  layout, charts, filters and style in it.

## Documents

For a report, memo or analysis in prose, write the markdown yourself and pass it
to `create_artifact` with `mode: "doc"` (no `prompt` needed).

- Create the data first, then embed each chart live with
  `{{viz:<visualization_id>}}` on its own line. Do not paste its rows as a table.
- Name the table, filters and time range behind every number.
- To change one, read its `markdown` with `get_artifact`, then call
  `edit_artifact` with find/replace `edits`, or with the full `markdown` for a
  rewrite. `edit_instruction` does not apply to documents.

## Publish and share

`artifact_settings` publishes an artifact, sets who can open its link and
refreshes its data on a schedule. With only `report_id` and `artifact_id` it
reads the current state.

- Publish or share only when the user asked for it. Ask who should see it if
  they did not say: named people (`share_with`) or everyone in the organization
  (`visibility: "internal"`).
- The link serves the published version: after an edit, publish again.
- Public links are made in BOW itself, not here. Say so if the user wants one.

## After saving

- Give the user the `url` from the result.
- A change that needs new data: `create_data` first, then `edit_artifact` with
  the `artifact_id` **and** the new `visualization_ids`, adding a section that
  renders them.
- `send_email`, when listed, sends a report or dashboard to people.
