# Feedback Loop — "the agent has no way to list or search saved queries"

With more than a handful of saved queries on an agent, the chat agent saw only
the few that shared a word with the ask, padded with the most recent. The rest
did not exist for it: it rebuilt them, or said they were not there. It could
open a saved query (`describe_entity`), not look for one.

## What was built

1. **Index in the prompt.** The best 5 keyword matches are shown in full. Every
   other saved query on the run's agents is listed by title and parameter names
   (newest 200) in `<saved_query_index>`. It carries no stored rows, and says
   `INCOMPLETE LIST: N more…` when it is cut.
   `backend/app/ai/context/builders/entity_context_builder.py`,
   `backend/app/ai/context/sections/entities_section.py`
2. **`search_saved_queries` tool.** Plain text, glob or time-bounded regex over
   title, description, slug and former names. Any term matches; `*` lists all,
   in pages. No code or rows.
   `backend/app/ai/tools/implementations/search_saved_queries.py`
3. **Its card in the chat**: `frontend/components/tools/SearchSavedQueriesTool.vue`.

Both read the same catalog query (`EntityContextBuilder.catalog_rows`), so they
agree on scope and access: the run's agents, published or the user's own, and
nothing that also reads an agent the user cannot reach.

## Loop A — deterministic

```bash
cd backend
uv run pytest tests/e2e/test_entity_context_discovery.py \
  tests/e2e/test_search_saved_queries_tool.py \
  tests/unit/test_entities_reach_prompt.py --db=sqlite
```

The two e2e files were also run on PostgreSQL 16 (`--db=external`): 41 passed.

## Loop B — the real agent, through the UI

A small, low-cost model, on the demo Music Store agent. The seed creates four
queries that really run (English, Hebrew, German, one with a parameter) and
then 250 newer ones that bury them.

```bash
cd backend && uv run python ../tools/agent/saved_query_search_seed.py 250
node tools/agent/saved_query_search_live.mjs /tmp/live --name list --prompt "What saved queries do we have? List them all."
```

| Asked | Base (`f251a9b8`) | Now |
|---|---|---|
| "What saved queries do we have? List them all." | names 5 of 254 as if they were all | three pages of `*`, says 254 |
| מה ההכנסות בכל מדינה? (revenue per country) | writes a new query | reuses "הכנסות לפי מדינה" |
| "Which countries are we losing customers in? … saved query for churn" | reuses "Customer attrition by country" | same |
| "Zeig mir den Umsatz pro Monat" | not run | reuses "Übersicht Umsatz" |
| "How many Jazz tracks are in our catalog?" | not run | reuses "Catalog depth" with `genre=Jazz` |
| Hebrew: search for revenue, in English and German too | no tool | one search, both titles found |
| "Is there a saved query about satellite telemetry?" | no tool | one search, 0 of 254, says so |
| "all fleet or vendor reports numbered in the 100s" | no tool | globs, 50 found; read "100s" as 100–299 |

Each prompt was run once or twice per build, so this shows the behaviour, not a
success rate.

### Defects the loop found, and their fixes

- **A cut index read as the whole catalog.** `shown="200" total="254"` was not
  enough: the model told the user it had listed everything. The index now says
  so in words, first, and the guidance says to search before claiming that a
  saved query does not exist.
- **13 search terms failed the call** (limit 10; several differed only in case).
  Terms are de-duplicated and capped instead.
- **Pages looked alike** in the chat. The header now carries the range
  ("1–100 of 254").
- **Right-to-left:** a Latin description jumped to the far edge, and the count
  landed inside the search terms.

| Before | After |
|---|---|
| ![](../../media/pr/search-saved-queries/before-list.png) | ![](../../media/pr/search-saved-queries/after-list.png) |

Parameters: ![](../../media/pr/search-saved-queries/after-parameters.png)
Hebrew: ![](../../media/pr/search-saved-queries/after-hebrew.png)

The card was also checked in dark mode, at phone width, on a shared
conversation (`/c/<token>`), and by keyboard.

## Not covered

- Inflected words are not stemmed ("ההעברות" does not match "העברות"): they rely
  on the model reading the index.
- One model. Small-context profiles, where the tool is itself searchable, are
  covered by the catalog tests only.
- Live runs were done as an admin; member access is covered by Loop A.
