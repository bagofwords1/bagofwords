# Feedback loop for training an agent model from a report

For the current decision-model workflow, see [training through chat with Qwen and llm.decide](decision-model-training.md). This earlier report records the original implementation.

An agent admin can focus a training report on agents they manage, review a dataset, start a SageMaker training job, and inspect its scorecard after reloading the report. Deploying attaches the adapter to a compatible shared base. Enabling selects the model for that agent in Auto. Retiring the adapter clears its routing assignments.

## Trace selection and scorecard regressions

On the local stack, completed sign-in investigations had a reviewed user prompt and a terminal planner decision. Reading the judge from the assistant completion skipped these rows. The terminal answer may also live in the planner’s assistant field. The extraction query in `backend/app/services/model_training/service.py:72` joins the execution to the parent prompt, checks the persisted review, and selects the terminal answer. It checks the agents exposed during execution. A trace that also exposed a personal connector was excluded in the live run.

On reloading a completed training report, the scorecard was folded inside generic tool activity. Adding the training tools to `frontend/composables/useRunActivity.ts:174` preserves their cards as standalone deliverables.

## Loop A — isolated SQLite

From a development checkout with the backend dependencies installed, run the following. The tests use a temporary database and substitute the external AWS boundary.

```sh
cd backend
.venv/bin/python -m pytest -q tests/e2e/test_chat_model_training.py tests/unit/test_model_router.py \
  tests/e2e/test_eval_run_create.py tests/e2e/test_eval_drafts.py
```

The tests exercise dataset creation, grouped splits, reviewed trace provenance, agent scope, repeated training submissions, job completion, deploy, separate enable, Auto routing, explicit model selection, scope changes and retirement.

## Loop B — localhost and AWS

1. Configure the AWS connection in Settings → Models. Supply an S3 bucket, execution role, immutable base revision and compatible shared base inference component. Use a role with permission to train, read training telemetry and manage adapters on this endpoint.
2. Create two private agents in separate folders. Give one a synthetic managed-device and MFA policy. Give the privileged agent the additional requirement of a valid approval. Create 12 separate new reports per agent, send distinct fictional sign-in records and let the configured model answer. Obtain and persist response-quality reviews through the product judge.
3. Create four separate eval cases per agent with explicit expected dispositions. Run the suites on the incumbent. Keep these prompts, their originating reports and eval executions out of training.
4. Open a training report per agent. Focus the agent and ask the planner to prepare a dataset from its reviewed traces. Inspect sample answers and split counts. Ask it to start that draft. Compare the S3 input manifest’s execution IDs against the reviewed localhost executions. Each of the two live manifests had 10 train, one validation and one test row.
5. Reload the training report. Compare the displayed loss, generation speed and score against the run API and AWS training output. The same version and scorecard should appear under Settings → Models. Accuracy is exact normalized text match on held-out responses. Existing eval suites provide a separate behavioral check.
6. Ask the planner to deploy the version and then enable it on its QA agent. Send an Auto completion with that agent focused and check the model recorded on the execution. Run the same held-out suite. Undeploy, check that the assignment disappears, then remove the experiment endpoint and verify its absence in SageMaker.

A one-example holdout exercises the pipeline. Use independently reviewed cases and per-class errors to judge quality. The larger synthetic benchmark showed why this matters. The privileged policy adapter lowered validation loss and escalated all 60 benign cases.

## Localhost scorecard

The managed-device version used ten optimizer steps. The dashed line contains the two validation observations. Its held-out exact match was 0/1. The ROI calculation charges the version for the whole shared host and uses the monthly volume and incumbent cost supplied in chat.

![Managed-device training scorecard with measured loss, throughput, held-out results and projected ROI](assets/chat-model-training/scorecard.png)

### Serving container setup

For the US East (N. Virginia) run, the training revision was `989aa7980e4cf806f80c7fef2b1adb7bc71aa306` of `Qwen/Qwen2.5-1.5B-Instruct`. The base SageMaker inference component requests one accelerator. Each adapter component references the base component and the trained S3 artifact. Invoke the shared endpoint with the adapter's `InferenceComponentName`.

The deployment experiment exposed two container startup failures. With DJL LMI 15 and the unpinned cachetools installed in the image, vLLM's LoRA cache raised an attribute error referencing `_LRUCache__update`. Packaging `cachetools==5.5.2` in the model archive fixed that error. Providing both an HF model in the startup environment and a second model in the model store caused two vLLM engines to start on the same T4 and exhaust its memory. Define the checkpoint once in the model store. Use the endpoint’s configured serving context for live requests and the smaller training context for SFT examples.

### Auto and the planner context

The direct endpoint smoke test passed before the full report did. The first routed report sent a 56,870-token request to a 32,768-token endpoint. Keep the user's evidence and system instructions. Compact tool-schema documentation while preserving tool names, property names, types, enums, required fields and other validation. When SageMaker rejects a wider catalog for context length, retry with the agent's BI tools, discovery tools and model router. The generalist remains a routing target. The live Auto requests then completed on their assigned SageMaker adapters. The usage records identified the deployed component and contained about 30,600 input tokens for each request.

To verify a routed response, check the terminal system completion, successful agent execution and SageMaker planner usage on the same report. A model name stamped on a failed completion does not prove inference. The separate forced `route_model` check called the product tool, rebuilt the planner's LLM, then invoked the corresponding deployed adapter.

In the live check, each adapter passed one of its four product evals. The incumbent passed all eight. Both adapters answered a separate Auto request with a successful system completion and recorded SageMaker usage. The full agent turns took about 26 seconds. On short streaming probes, observed median decode rates were 39.6 and 52.4 output tokens/s respectively (two requests per adapter).
