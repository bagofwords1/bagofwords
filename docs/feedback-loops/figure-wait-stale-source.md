# Feedback Loop — "When create data is working and citation shows the visual, it takes a really long time until the visual is loaded"

A figure placed in an answer (`{{show:<visualization id>}}`, drawn by
`frontend/components/markdown/ChatFigure.vue`) stayed on its loading outline
for 12 s during a live run, then drew. Reported to happen on PostgreSQL. The
claim validated here: the outline waits for `viz_pending` to clear, the
refinement that clears it arrives within ~1 s, but on PostgreSQL the figure
reads a copy of the tool execution that the refinement never reaches, so it
waits out the full `VIZ_WAIT_MS` cap.

## Root cause (validated)

- `create_data` ends with `viz_pending: true` and refines its chart in the
  background (`docs/feedback-loops/viz-inference-background.md`). The figure
  holds its outline while `te.result_json.viz_pending` is set, capped at
  `VIZ_WAIT_MS = 12000` (`ChatFigure.vue:164-183`, `:568`).
- The figure reads `source.toolExecution`, the tool execution captured when
  its block's citation source was built. The report page memoized those
  sources per block under the key `${te.id}:${te.status}:${te.created_step_id}:${result_json ? 1 : 0}`
  (`frontend/pages/reports/[id]/index.vue`, `citationSources`).
- `block.upsert` replaces a block's `tool_execution` with a new object
  (`Object.assign(existing, merged)`, `index.vue` `case 'block.upsert'`).
  Same id, status, step and result → **same key**, so the memo kept the source
  on the **old** object.
- `visualization.refined` clears `viz_pending` on the object the block holds
  **now** (`applyVizRefinement(blk.tool_execution, …)`), and so does the
  server's second announcement after its commit. The figure's old copy never
  loses the flag → outline until the 12 s cap.
- Why PostgreSQL: there the tool execution row is written by a background
  task, so its `block.upsert` reaches the browser **after** `tool.finished`
  (which already built the source on the client's own copy). On SQLite the
  write is synchronous and its upsert arrives **before** `tool.finished`; the
  source is then built on the final object and the bug does not show.

Ruled out on the way: the refinement itself is fast (0.5–0.9 s after
`tool.finished` on Haiku 5.5, `viz_refine_probe.py`), and the row hydration
(`GET /api/steps/{id}`) answers in < 0.5 s.

## Loop A — deterministic reproduction (no external services)

```bash
cd frontend && node tests/unit/citationSourceMemo.mjs
```

`tests/unit/citationSourceMemo.mjs` drives the page's memo
(`createBlockSourceMemo`, now in `composables/useCitations.ts`) the way a live
run does: build the source, replace the block's tool execution (three
variants: the server's copy, the copy with its step, a copy that passes
through another status first), clear `viz_pending` on what the block holds,
then require the source to hold that object. It also requires an unchanged
block to keep its memoized source (no re-describe per streamed token).

Before the fix:

```
AssertionError [ERR_ASSERTION]: case 1: the source follows a replaced execution
```

## Loop B — live confirmation (real model, PostgreSQL)

```bash
# Postgres 16 from the sandbox's packages (no Docker needed)
P=/usr/lib/postgresql/16/bin; D=/var/tmp/bowpg; mkdir -p $D && chown postgres $D
su postgres -c "$P/initdb -D $D/data -A trust -U postgres && $P/pg_ctl -D $D/data -o '-p 5433 -k /tmp' -l $D/log start"
psql -h /tmp -p 5433 -U postgres -c "create database bow_agent"

TEST_DATABASE_URL=postgresql://postgres@localhost:5433/bow_agent tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo
ANTHROPIC_API_KEY=… HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
cd ../frontend && node ../tools/agent/figure_latency_probe.mjs 4
```

`tools/agent/figure_latency_probe.mjs` asks in the composer like a user and
records, on one clock in the page, the run's SSE events (from a tee of its
own stream) and each figure's `data-state` changes. Per figure it prints
`wait_ms` (appeared → ready). A figure ready ~12 000 ms after it appeared,
long after its `visualization.refined`, missed the refinement.
`SHOT=<png>` captures the first figure 2 s after it appears; `PROMPT=` sets
the question (the model does not place a figure in every answer).

| | runs with figures | figures | `wait_ms` |
|---|---|---|---|
| PostgreSQL, before | 3 of 4 (+1 `SHOT` run) | 7 | 11 995 – 12 030, every one |
| PostgreSQL, after | 4 of 12 (+6 of 10 `SHOT` runs) | 14 | 0 – 466, one at 1 879 |
| SQLite, before (control) | 3 of 3 | 5 | 0 – 375 |

Event order in every PostgreSQL run: `tool.finished` → `block.upsert` →
`visualization.refined` (×2); in every SQLite run `block.upsert` →
`tool.finished` → `visualization.refined`.

Two seconds after the figure appeared (PostgreSQL):

| Before | After |
|---|---|
| ![before](assets/figure-wait/before-2s.png) | ![after](assets/figure-wait/after-2s.png) |

## The fix

`createBlockSourceMemo` (`frontend/composables/useCitations.ts`) rebuilds a
block's sources when the block holds a **different tool-execution object**,
not only when the key changes; the report page uses it in place of its inline
cache. Loop A after the fix:

```
citationSourceMemo: ok
```

`useCitations.mjs` and `figureModel.mjs` still pass. The figure, the
citation chip, its preview and "Open in panel" all read the source, so they
all now follow the live tool execution.

## What this proves / regression notes

- The 12 s wait was the outline's safety cap firing, not a slow refinement:
  the refinement had arrived ~11 s earlier, on an object the figure no longer
  read.
- Found on the way, separate from this report: on **SQLite**, APScheduler's
  synchronous job store runs on the event loop, and a pass (every 15 s, the
  `scheduled_export_tick`) that meets the write lock of a running agent waits
  out the busy timeout, freezing every request and SSE stream for ~5 s
  (captured with `py-spy dump`: `SQLAlchemyJobStore.update_job` on
  `MainThread`). Not fixed here.
