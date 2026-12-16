# Feedback loop — train a decision model through chat from bow.runs

An agent admin can prepare labels in a saved query, train a Qwen decision head from that Step, inspect the scorecard, deploy it and score another table with `llm.decide`. All actions start in a Train conversation. The data table has no training controls.

## Root cause (validated)

At merge commit `0b647fffe`, `backend/app/services/model_training/decision.py:7-11,47-52` hashed features and fitted three logistic regressions. `backend/app/ai/tools/implementations/model_training.py:85` exposed a separate predict tool. The deployed classifier had no path through the typed model catalog in the code sandbox. The group shuffle in `backend/app/services/model_training/steps.py:55-67` preserved duplicate inputs if they appeared in different reports.

## Loop A — deterministic reproduction

From a fresh checkout, use the backend development environment. The tests use temporary SQLite databases. They require no inference credentials or checkpoint.

```sh
cd backend
uv sync --frozen --extra dev --no-install-project
.venv/bin/python -m pytest tests/unit/test_decision_training.py tests/e2e/test_decision_chat.py \
  tests/e2e/test_step_models.py tests/e2e/test_chat_model_training.py \
  tests/unit/test_training_actions.py tests/unit/test_model_router.py \
  tests/unit/test_sandbox_llm*.py --db=sqlite --disable-warnings -q
```

In a DevBox skip the sync and use the provisioned environment. Use `bow-stack` for stack operations. Keep the SQLite test flag.

With the first two regression cases applied to the merge commit, the encoder boundary was missing and the 30 distinct inputs survived twice.

```text
AttributeError: ...decision... has no attribute 'encode_batch'
E       assert 60 == 30
```

## The fix

- The planner creates a saved Step through `create_data` or reads an existing one. The training service validates access, filters BOW evaluation sources where provenance is available, rejects conflicting targets and snapshots the selected columns. Preserve `run_id`, `report_id`, `eval` and `prompt` when preparing history. Group by report to keep a conversation in one split. A new Step requires a new draft.
- `decision.py` uses the last contextual state of the pinned, frozen Qwen2.5-0.5B-Instruct checkpoint. Each task learns a two-layer head. Only training rows determine normalization. Validation loss selects the checkpoint. Test rows provide the scorecard. Existing classifier runs need retraining.
- `jobs.py` saves progress outside the chat transaction. `registry.py` publishes a restricted decision model. The sandbox verifies scope, deployment, question, columns and labels before consulting its answer cache. Deploying alone leaves Auto unchanged. Enabling a prompt router additionally requires eligible model IDs as labels.
- The chat card exposes class balance, comparison coverage, loss, throughput, quality and optional active compute estimates. Interactive examples stay behind the training permissions.

The final focused run passed all 49 tests. The completion test sends requests to the report completions API. It scripts the planner and code generator, and substitutes a deterministic encoder. It runs the actual saved query sandbox, training, registry, scoring and retirement machinery. The Step tests cover truncated previews, scope changes, cache hits, selection among eligible chat models and fallback. The broader test run also included `tests/e2e/rbac/test_decision_model_access.py` and `tests/e2e/rbac/test_decision_models.py` and passed 91 tests before the final focused additions.

## Loop B — real history and inference

Use a disposable, migrated copy of a BOW database with real history. The replay writes queries, models and training runs, and retires its deployment on exit. Use a private Train report owned by an admin with all contributing agents focused. Enable LLM functions in code and configure a local OpenAI-compatible teacher. Keep credentials in the normal backend environment. The test used Gemma 3 1B on loopback. Set `BOW_DATABASE_URL` to the copy, `REPORT` to that report ID and `FILTER` to a BOW Diagnosis filter such as `agent:"Music Store"`.

```sh
cd backend
: "${BOW_DATABASE_URL:?use a disposable copy}" "${REPORT:?choose a training report}" "${FILTER:?choose an agent}"
export BOW_DATABASE_URL PYTHONPATH="$PWD" TOKENIZERS_PARALLELISM=false
uv sync --frozen --extra dev --extra decision-training --no-install-project
.venv/bin/alembic upgrade head
for mode in teacher outcome; do
  flag=""
  if [ "$mode" = outcome ]; then flag="--outcome"; fi
  .venv/bin/python ../tools/agent/verify_decision_training.py --report "$REPORT" \
    --filter "$FILTER" --teacher gemma3:1b --hourly 1 --volume 10000 --baseline 0.002 $flag
done
```

In a DevBox use an isolated project environment for the extra and a disposable copy for the replay. Never point this script at the running application database. The optional Docker build argument is `--build-arg INSTALL_DECISION_TRAINING=true`. Allow the first download of the pinned checkpoint or provision it in the Hugging Face cache. One backbone is loaded per worker process.

The local database copy had 929 runs. The filter yielded 243 runs and 169 distinct prompts. The following checks used prompt-only inputs. They execute saved query code and call the registered tools directly, without a planner.

| Task | Train / validation / test | Held-out metric | Majority | Macro F1 |
| --- | --- | --- | --- | --- |
| Three or more calls, teacher labels | 134 / 17 / 17 | 14/17 agreement | 10/17 | 0.824 |
| Would the agent call create_data, recorded outcome | 132 / 17 / 17 | 13/17 accuracy | 10/17 | 0.764 |

One prompt was reserved for an existing eval. The second task also dropped two incomplete tool histories. Its training loss went from 0.693 to 0.333 and validation loss from 0.693 to 0.409. A local run took 13.6 s including encoding, at 428 input tokens/s and 41 ms per case during warm batched inference. Both replays scored six rows through the deployed model and retired it. These smoke rows may overlap training and contribute nothing to the reported scores. A fresh environment synced from the lockfile reproduced both holdout counts and both six-row inference checks. Both deployments finished in the retired state.

## What this proves and what remains unverified

The teacher in the first task saw two precomputed usage buckets. Identical inputs share answers in `llm.decide`. In the second it saw tool names and returned usable comparisons for only 54 of 166 examples, including six test rows. Missing comparisons stay missing. The recorded outcome was the training target. Neither experiment measures overall agent success or establishes a production lift. The 17-case holdouts are small.

The hourly rate, monthly volume and baseline price in the command are illustrative inputs. Estimates exclude idle time, data preparation, labeling, hosting and operations. No AWS job was launched. Hosted planner credentials failed authentication, so free-form planner behavior remains unverified. The deterministic and live loops exercise complementary boundaries.

[Outcome scorecard](../../media/pr/chat-model-training/outcome.png) renders the measured aggregates in the chat component with the illustrative cost inputs. Raw prompts and report identifiers are omitted.

[Before](../../media/pr/chat-model-training/before.png) · [After](../../media/pr/chat-model-training/after.png) · [Training flow](../../media/pr/chat-model-training/flow.gif) · [Hebrew](../../media/pr/chat-model-training/he.png). These are rendered chat-card fixtures with synthetic examples to avoid exposing private prompts.
