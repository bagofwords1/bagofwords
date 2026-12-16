# Train and score from saved Steps

For the current decision-model workflow, see [training through chat with Qwen and llm.decide](decision-model-training.md). This earlier report records the original implementation.

## Reproduce

On the training branch at `8fe02dba6`, the schema ignored Step references. From the backend directory run

```sh
.venv/bin/python -c 'from app.services.model_training.schema import PrepareDataset; s=PrepareDataset(name="test", agent_ids=["a"], step_id="step", model_type="decision", input_columns=["amount"], target_column="late"); assert s.model_dump().get("step_id")=="step"'
```

The assertion failed before the change. With the new schema it passes. A second failure appeared in the browser when a 5,000-row query trained on only 1,000 stored rows.

## Why

- `backend/app/services/model_training/schema.py:43` accepted question and answer pairs. The trainer had no source version or column mapping.
- `backend/app/services/model_training/steps.py:16` checks the report, current query version, viewer and agent access. For capped results it compares the saved row count with `info.total_rows` and uses the same authorized re-execution path as query paging in `backend/app/services/step_service.py:322`. The resulting training examples are frozen when the draft is created. A re-execution can read changed source values.
- `backend/app/services/model_training/trainer.py:11` now builds one supervised target per selected assistant action. Earlier tool results and explicitly masked failures supply context.
- `backend/app/services/model_training/service.py:515` creates a widget-backed prediction query. A bare query without its widget failed validation when reopening a report.

## Repeat the checks

Use a separate test database. From the backend directory run

```sh
.venv/bin/python -m pytest tests/e2e/test_step_models.py tests/e2e/test_chat_model_training.py tests/unit/test_training_actions.py tests/unit/test_model_router.py tests/unit/test_read_query_paging.py tests/unit/test_read_query_observation_code.py tests/e2e/rbac/test_decision_model_access.py tests/e2e/rbac/test_decision_models.py --db=sqlite -q
```

From the frontend directory run `node --test tests/unit/useRunActivity.mjs`. Observed 80 backend passes and one frontend suite pass.

In Train mode, focus a managed test agent. Ask for a saved table of 5,000 synthetic orders with backlog days, lead days and a noisy late flag. Create another 100 without labels. Ask to train a decision model using the first Step, excluding the flag and ID from inputs. Check that the split counts sum to 5,000, deploy, predict on the second Step, and open the returned query. Reload the report. Compare the Models scorecard with the training card and check that a retired run refuses new predictions.

## Observed results

The final browser run used Bedrock Haiku 4.5. Delivery forecast trained on 4,008 rows, selected regularization on 479 validation rows and scored 478/513 on test versus 308/513 for the majority class. ROC AUC was 0.983. The prediction query returned 100 rows. These data were synthetic.

Two separate SageMaker smoke jobs used a pinned Qwen2.5 0.5B Instruct checkpoint, 40 synthetic trajectories each, 64 updates, rank 8 and a 900-second limit per job. The orders and invoices adapters each matched two of eight held-out assistant actions versus zero for their base. Validation losses were 0.543 and 0.600. Generation speeds were 35.0 and 34.7 tokens/s. They consumed 306 and 301 billable seconds. Local inference loaded both adapters on the same base. Switching back to the first restored identical next-token logits. The temporary role and bucket were removed. No shared AWS hosting load test was performed.

A leave-one-out replay of the prior 20 Music Store cases used a binary classifier to predict whether a local model solved the task. With a 0.8 threshold it chose local only on MS-03, which both local candidates failed. Replay scored 11/20 against 12/20 for Haiku. No routing assignment was promoted. A larger blind agent evaluation and sustainable cost savings remain unverified.
