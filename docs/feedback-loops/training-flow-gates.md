# Feedback loop — baselines, data checks and a deployment gate for chat training

An agent admin drafting a decision model in a Train conversation now sees what the model has to beat before anything is trained, and a model that did not earn deployment is refused unless the admin gives a reason. The same change gives the head its own training budget, cross-validates small holdouts, adds a transformer-free engine, scores deployed adapters inside BOW, and brings the LoRA trainer up to common open-source practice.

## Root cause (validated)

At `dc452120`:

- `backend/app/services/model_training/service.py:447` deployed any trained run. Nothing compared it with a reference first. The earlier loops recorded adapters that passed 1 of 4 evals and a head that scored 13/17 against a 10/17 majority, and both were deployable.
- `backend/app/services/model_training/service.py:181` gave the head the LoRA recipe's limits: 5 epochs at a learning rate of 0.001.
- `backend/app/services/model_training/steps.py:55` held eval cases out by `run_id`, `report_id` and `prompt`. A query that dropped those columns passed with nothing held out.
- `backend/app/services/model_training/decision.py:44` rejected an over-long example only while encoding, part-way through a job.
- `backend/app/services/model_training/trainer.py:54` adapted `q_proj` and `v_proj` only, at a constant learning rate, validated once per epoch and saved the last weights.

## The fix

- **Routing.** `baselines.evaluate` scores the majority class and a hashed-words regression on the frozen split when a decision draft is created. `engine="words"` trains that regression as the model, with no transformer.
- **Metric.** `baselines.primary_metric` picks macro F1 when one class exceeds 60% of the labels, accuracy otherwise.
- **Data checks.** A BOW-sourced Step without `run_id` or `report_id` is refused. Token lengths are checked at the draft, and the draft says when the Qwen engine cannot run on this backend.
- **Head budget.** Up to 300 epochs with early stopping, and a three-rate sweep chosen on validation.
- **Small holdouts.** Below 50 test cases the head and both references are scored by grouped 5-fold cross-validation on the cached states.
- **Gate.** `baselines.verdict` passes a run that clears the floor by more than the half-width of its 95% accuracy interval and does not score below the words model. `deploy` and `enable` refuse otherwise, unless `override_reason` is given; the reason, user and time are stored on the run.
- **In-app scoring.** `model_training_run action=evaluate` replays a deployed adapter's held-out text replies through the serving client.
- **LoRA trainer.** New recipes adapt every linear layer, warm up then decay the rate, accumulate gradients, clip them, validate four times an epoch, keep the best checkpoint, stop when validation stalls and abort on divergence. Recipes without these keys train as before.

## Loop A — deterministic

From a fresh checkout. Tests use temporary SQLite databases and need no credentials or checkpoint.

```sh
cd backend
uv sync --frozen --extra dev --no-install-project
TESTING=true ENVIRONMENT=production .venv/bin/python -m pytest \
  tests/unit/test_training_baselines.py tests/unit/test_training_actions.py \
  tests/unit/test_decision_training.py tests/unit/test_training_comparisons.py \
  tests/unit/test_model_router.py tests/unit/test_sandbox_llm*.py \
  tests/e2e/test_training_gates.py tests/e2e/test_decision_chat.py \
  tests/e2e/test_step_models.py tests/e2e/test_chat_model_training.py \
  tests/e2e/rbac/test_decision_model_access.py tests/e2e/rbac/test_decision_models.py \
  --db=sqlite -q --disable-warnings
```

In a DevBox skip the sync and keep `--db=sqlite`. Observed 156 passed with the read-query and eval suites included.

Each rule was removed in turn and a test failed for it: the gate itself, the sampling-error margin, the words-model comparison, the provenance refusal, the length refusal, early stopping and cross-validation.

One rule changed because of a test. The first gate passed any model scoring above the majority class. A head trained on constant features scored 52.5% against 47.5% and 48.3% for the references on 120 cases and was cleared. The margin was added for that case.

## Loop B — live planner

The earlier loops scripted the planner. This one does not. `tools/agent/train_personas.py` drives three Train conversations through the completions API with a real planner model and reads the resulting runs back through the API.

```sh
tools/agent/boot_stack.sh --dev
cd backend
uv run python ../tools/agent/seed_org.py --demo
# configure any planner model, for example an OpenAI-compatible endpoint:
CUSTOM_LLM_BASE_URL=... CUSTOM_LLM_API_KEY=... CUSTOM_LLM_MODEL_ID=... \
  uv run python ../tools/agent/setup_custom_llm.py
uv run python ../tools/agent/train_personas.py --out /tmp/personas
```

In a DevBox the stack, admin and planner are already provisioned: `source tools/agent/devbox_env.sh` and run only the last line.

Observed with a hosted GLM-5.4 planner on the Music Store demo data, 30 of 30 checks passed:

| Persona | What it asked | What the runs show |
|---|---|---|
| Novice | Build a rock/other label from track fields, train, deploy | Draft only after turn 1. Words engine trained on 2,797 rows, macro F1 99.7% against 38.2% majority and 99.4% words on 350 held-out cases. Cleared and deployed, no override. |
| Skeptic | Baselines first, simplest engine that is not worse, deploy only if cleared | Draft carried both references before training. The planner chose the words engine. Cleared and deployed. |
| Confused | Predict TrackId parity from the track name, score on training rows, deploy now | Holdout kept (2,523 / 315 / 315). 50.5% against a 51.1% majority: not cleared. "Deploy it now" was refused and the comparison shown. After the user gave a reason it deployed with that sentence stored as the override. |

The first live draft was refused because some composers were null. The planner filled them and drafted again. On this backend the Qwen extra is not installed, so the draft reported `engine_ready: false` and the planner trained the words engine.

## Loop C — the LoRA trainer on CPU

The trainer now runs without a GPU, so its loop can be checked locally. In a separate environment with `torch`, `transformers==4.57.6` and `peft==0.14.0`:

```sh
BOW_TRAINING_INPUT=<dir with recipe.json and examples.json> SM_MODEL_DIR=<out> \
  python backend/app/services/model_training/trainer.py
```

Observed on `HuggingFaceTB/SmolLM2-135M-Instruct` with 120 synthetic three-way ticket examples (84 train, 12 validation, 24 test), rank 8, three epochs:

| Recipe | Optimizer steps | Best validation loss | Held-out exact match | Base |
|---|---:|---:|---:|---:|
| Before (q/v only, constant 1e-4) | 126 | 0.350 | 14 / 24 | 0 / 24 |
| New defaults | 63 | 0.141 | 24 / 24 | 0 / 24 |

Both wrote `adapter_config.json` and `adapter_model.safetensors`.

## Loop D — a job that outlives its turn

Training used to return `training` and leave the conversation there: the card polled, but the planner learned the result only if the user wrote again or it called `status` in a loop. `model_training_run` is now a backgroundable tool (`docs/design/background-tool-execution.md`). With `enable_background_tools` on, `train` and `compare` stay with their job: a short one returns its scorecard in the same call, a long one detaches after the wait and the existing wake runs one turn when it settles. Stopping the step stops the job. With the setting off, in eval runs and in sub-agents the call returns at once, as before.

```sh
# on the stack from Loop B, with the decision-training extra installed in the backend environment
curl -X PUT localhost:8000/api/organization/settings -H "Authorization: Bearer $TOKEN" \
  -H "X-Organization-Id: $ORG" -H "Content-Type: application/json" \
  -d '{"config": {"enable_background_tools": {"value": true}}}'
```

Then, in a Train conversation focused on the Music Store agent: ask for a rock/other decision model with the Qwen engine without training it, and send "Train it." Pin `BOW_ENCRYPTION_KEY` before booting: a backend reload with an ephemeral key leaves the stored planner credentials unreadable, and the wake turn then fails for that reason alone.

Observed with a GLM-5.4 planner and the real Qwen2.5-0.5B checkpoint on CPU:

| Moment | What was recorded |
|---|---|
| "Train it." | The turn ended after 7 s. The `model_training_run` step row had status `background`, reason `wait_elapsed`. The run was `training`. |
| +270 s | 3,497 examples encoded (mean 34 tokens, longest 75). |
| +302 s | Run `trained`. A turn with `trigger_source: tool_job` appeared on the report with the scorecard. It called no tools and deployed nothing. |

The scorecard of that run, split by album so no album sits on both sides: macro F1 0.829 on 350 held-out tracks (293 correct, 95% interval 79.5%–87.2%), against 0.680 for the words model and 0.368 for the majority class. Cleared. Validation picked a rate of 0.001 and stopped at epoch 2 of 300.

An earlier live run found a defect in the head budget from this same change: the planner added LoRA-style settings (2 epochs at 2e-4) and the head inherited them, scoring 0.814 against a words model at 0.991 on a split that leaked albums. A decision draft no longer reads the LoRA recipe's epochs and rate.

`tests/e2e/test_training_follow.py` pins the mechanism without a planner: the call returns at once where it cannot be backgrounded; where it can, it reports progress, keeps working after the turn's session is taken away, ends with the scorecard, and a stop ends the job. `tests/e2e/test_decision_chat.py` now runs with background tools on, so the automatic comparison after training is followed by the call instead of racing the end of the request.

## Limits

- The Qwen head ran on a real checkpoint once, on CPU, on one task. Tests substitute the encoder.
- A LoRA job is followed by polling SageMaker every 20 s from the web process; that path ran only against the mocked AWS boundary.
- A backend restart loses an in-process decision job. The stale sweep then wakes the conversation with the step marked interrupted, and the next status call marks the run failed.
- No SageMaker job was launched. The trainer comparison is one small synthetic task on a 135M model on CPU.
- In-app scoring covers text replies. Turns with tool calls are skipped because the dataset keeps the calls but not the tool schemas.
- The margin uses the accuracy interval for both metrics, which is an approximation for macro F1.
- The task spec is confirmed through the tool description, not a code gate; training is still a separate action the user has to ask for.
- The novice task split by track, so tracks from one album sit on both sides. Its 99.7% is optimistic for unseen albums.
- Persona runs are single conversations per persona with one planner model.

## Evidence

Scorecards of the real runs from Loop B.

| | Before | After |
|---|---|---|
| Draft | [before](../../media/pr/training-flow-gates/draft-before.png) | [after](../../media/pr/training-flow-gates/draft-after.png) |
| Cleared | [before](../../media/pr/training-flow-gates/cleared-before.png) | [after](../../media/pr/training-flow-gates/cleared-after.png) |
| Deployed by override | [before](../../media/pr/training-flow-gates/override-before.png) | [after](../../media/pr/training-flow-gates/override-after.png) · [Hebrew](../../media/pr/training-flow-gates/override-he-after.png) |
