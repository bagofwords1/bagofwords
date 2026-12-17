# Feedback loop — optional comparison on a decision model's test set

An agent admin can ask for comparisons when drafting a decision model, or select **Compare models** in its Train chat after training. Both use the same frozen test split. A plain training request makes no baseline calls. Deployment and Auto routing remain separate decisions.

## Root cause (validated)

At `4a8e87f85`, `backend/app/services/model_training/schema.py:43-44` rejected additional fields on the draft. `backend/app/ai/tools/implementations/model_training.py:14-16` omitted the compare action. Existing baseline columns could score predictions prepared in advance. Adding a new baseline to a completed run had no tool path.

## Loop A — deterministic reproduction

In a fresh checkout run the following from the repository root. In a DevBox use the provisioned environment and skip the sync. Tests use temporary SQLite databases.

```sh
cd backend
uv sync --frozen --no-install-project --extra dev
.venv/bin/python -m pytest tests/unit/test_training_comparisons.py tests/e2e/test_decision_chat.py \
  tests/unit/test_decision_training.py tests/e2e/test_step_models.py tests/e2e/test_chat_model_training.py \
  tests/unit/test_training_actions.py tests/unit/test_model_router.py tests/unit/test_sandbox_llm*.py \
  --db=sqlite -q --disable-warnings
cd ../frontend
node --test tests/unit/useRunActivity.mjs
```

Before the fix the two schema cases failed with missing `compare_models` and an invalid action.

```text
Input should be 'train', 'cancel', 'status', 'deploy', 'enable' or 'undeploy'
2 failed
```

After the fix the backend suite reported 53 passed, and the frontend activity test passed. The completion test scripts the planner, code generation, encoder and baseline responses. It checks no baseline inference on draft, automatic comparison after training, post-deployment comparison via chat, identical held-out inputs, cache reuse, disagreements, member denial, subsequent inference and retirement.

## The fix

- Use `train_model(compare_models=[...])` to schedule a comparison after successful decision training. The draft includes estimated costs when prices are available. Alternatively use `model_training_run(action="compare", run_id=..., compare_models=[...])`. The picker sends this intent through the chat. Up to eight model selections are accepted per request.
- The training author needs manage access to all contributing agents. The original Train report must still cover those agents. The comparison worker rechecks model availability, permissions, question type and fingerprint. It uses the existing sandbox policy, usage accounting and answer cache. The single-choice form of `llm.decide` is `llm.classify`. Both use the same normalized question and cache key.
- Only the frozen input columns, task question and possible class names go to each provider. The selected model version is cached within the immutable run. Test prompts are resolved from the encrypted dataset for author-only disagreement review, capped at 20 examples. Summary APIs omit row predictions.
- Background comparisons update the card independently of deployment status. Failed or interrupted comparisons can be requested again. Accuracy uses every test case as denominator. Missing answers reduce coverage and suppress savings projections. Teacher labels produce agreement scores. Time per case is amortized over uncached batches. Prices use configured token rates and observed usage. Unknown prices stay blank. Savings compare variable inference costs at the supplied volume and exclude idle infrastructure.

## Loop B — live confirmation

Follow the [decision model replay setup](decision-model-training.md#loop-b--real-history-and-inference) on a disposable copy. The selected comparison provider receives actual held-out prompts. This run kept those prompts on the local machine using an Ollama endpoint. Inside the backend environment run

```sh
.venv/bin/python ../tools/agent/verify_decision_training.py --report "$REPORT" \
  --filter "$FILTER" --teacher gemma3:1b --outcome --compare-model gemma3:1b \
  --volume 10000 --hourly 1
```

The local replay used 166 distinct examples from historical runs after filtering and eval reservation. Ground truth came from actual tool calls. The task was predicting whether an agent would call `create_data` from the prompt. The teacher column in the preparation query used tool names, so it is separate from the prompt-only comparison.

The initial nested reply format produced zero usable answers from the local 1B model. A flat response on the entire test set still left 15 unanswered on one run. With a maximum of eight cases per batch the final uncached replay measured

| Model | Correct / total | Answered | Time per case |
|---|---:|---:|---:|
| Local Qwen decision head | 13 / 17 | 17 / 17 | 48 ms |
| Local Gemma 3 1B | 8 / 17 | 15 / 17 | 300 ms |

There were five disagreements on answered cases. The replay repeated the comparison, checked reuse, deployed Qwen, scored six rows through `llm.decide` and retired the deployment. The toy hourly rate tests estimates only. The local provider has no configured token price.

## Evidence and limits

[Before](../../media/pr/chat-model-training/compare-before.png) · [Picker](../../media/pr/chat-model-training/compare-picker.png) · [Results](../../media/pr/chat-model-training/compare-after.png) · [Hebrew](../../media/pr/chat-model-training/compare-he.png) · [Flow](../../media/pr/chat-model-training/compare-flow.gif)

Playwright exercised the actual card with synthetic HTTP responses and a chat callback. Haiku and Sonnet figures in these screenshots are illustrative. The live loop uses real inference and invokes the registered tools directly. No hosted benchmark or unscripted planner run is claimed. The sample is small and the local model's coverage varied.
