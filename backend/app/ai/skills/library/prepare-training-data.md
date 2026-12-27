---
key: prepare-training-data
title: Prepare training data
description: Use in training mode before training a model — choose the source, clean and label rows, keep evals out, check the split, then stop for review.
category: general
version: "1.0"
order: 18
default_enabled: true
modes: [training]
requires_setting: model_training
tags: [training, data]
---

A trained model is as good as its rows. The goal is one saved, checked dataset
and a **draft** the user can review. Nothing here starts a training job.

## 1. Pick the source

| The user wants | Source | How |
|---|---|---|
| A model that answers or works like the agent does today | Reviewed conversations | `prepare_training` with `include_reviewed_traces=true`, no `step_id` |
| Chosen conversations only | `bow.runs`, one row per run | `create_data`, then `step_id` + `run_id_column` |
| A model that sorts items into 2–64 labels | Any table, one row per item | `create_data`, then `step_id` + `model_type=decision` |
| Question and answer pairs, or full chats | Any table | `step_id` + `input_columns` and `target_column`, or `messages_column` |

Reviewed conversations are the user's own successful, well-rated runs. If there
are too few, say so. Never invent rows, and never fill a gap with eval cases.

## 2. Build one clean table

Do all cleaning in `create_data`, so the saved Step is the exact dataset.

- **One row per example.** Remove duplicates. The same input with two different
  labels is a conflict: resolve it or drop both rows, never pick one silently.
- **Only what is known at decision time.** An input that is filled in after the
  outcome (a closing date, a resolution code) makes the test score meaningless.
- **Fill missing inputs** with an explicit value. Decision inputs must be short
  scalars.
- **Keep the ids.** Preserve `run_id` and `report_id` when rows come from BOW,
  so each row links to its conversation and evals can be held out.
- **Remove what should not be learned**: names, emails, keys, account numbers.

## 3. Label, and check the labels

- Say where labels come from with `label_source`: `outcome` (what really
  happened) is best, then `reviewed` (a person checked), then `teacher` (another
  model's opinion). Never call teacher labels reviewed.
- To label with a teacher, use `llm.decide` with `with_proba=True` in
  `create_data` and keep the confidence column. The question you ask is the
  question the model learns, so pass that exact text as `question`.
- Show the user the least confident rows and a few of each label. Correct them
  in `create_data`, not in the draft.
- A label with only a few rows will not be learned. Merge it, collect more, or
  say it is not covered.

## 4. Keep the test honest

- Rows from one conversation, customer or document must stay together: pass
  `group_column` (`report_id` for BOW rows).
- Existing evals are held out automatically. If many rows were reserved, say how
  many.

## 5. Draft, read it back, stop

Call `prepare_training` on the Step. Then compare the draft with the source and
tell the user, in a few lines:

- the dataset ID (`dataset_version`) and where the rows came from
- rows in, rows kept, and why the rest were dropped
- train / validation / test counts and the label balance
- warnings: possible sensitive data, low confidence, labels missing from training
- the maximum cost

If something is wrong, fix the table and draft again. Two drafts with the same
dataset ID used identical rows, so change one thing at a time. Start training
only when the user asks.
