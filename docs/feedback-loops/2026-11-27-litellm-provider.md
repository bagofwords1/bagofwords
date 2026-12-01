# LiteLLM provider — feedback loop

How to check the LiteLLM provider end to end against a real LiteLLM proxy, and
what the check showed on 2026-11-28 (LiteLLM 1.111.0).

## Setup

1. A proxy with mock models, so no upstream key is needed. `config.yaml`:

   ```yaml
   model_list:
     - model_name: sonnet-5-5
       litellm_params: {model: bedrock/us.anthropic.claude-sonnet-5-5-v1:0, mock_response: "ok"}
     - model_name: gpt-5-5
       litellm_params: {model: openai/gpt-5.5, api_key: sk-fake, mock_response: "ok"}
     - model_name: embed
       litellm_params: {model: openai/text-embedding-3-small, api_key: sk-fake}
   general_settings:
     master_key: sk-local-test
   ```

   ```bash
   uvx --from 'litellm[proxy]' litellm --config config.yaml --port 4000 --detailed_debug
   ```

2. The stack (`tools/agent/boot_stack.sh`) and an admin (`tools/agent/seed_org.py`).
   Set `BOW_ENCRYPTION_KEY` to a fixed value when the sync job is run from a second
   process (step 5): without it each process invents its own key and cannot read
   the stored proxy key.

3. Use `http://127.0.0.1:4000` as the base URL, not `http://localhost:4000`.
   The pinned egress transport connects to the first address a name resolves to;
   on a host where `localhost` is `::1` first and the proxy listens on IPv4 only,
   the connection fails. The Custom provider behaves the same way.

## The loop

1. **Shapes.** `GET /model_group/info`, `/model/info`, `/v1/models` with the master key.
   The chat models carry `max_input_tokens`, `input_cost_per_token`, `supports_reasoning`;
   the embedding model has `mode: embedding`.
2. **Discover and add.** Settings → LLM → Add Provider → LiteLLM → Load models. The
   embedding model is not listed. Add the two chat models. The stored rows carry the
   context window, per-million prices and `config.litellm.underlying_model`.
3. **Effort on the wire.** Model card → Reasoning → Test at each level, and read the
   proxy log for the request body.
4. **Refresh.** Add a model to `config.yaml` and remove another, restart the proxy,
   Refresh models: the first shows **New**, the second **Not on LiteLLM** with Remove.
   Stop the proxy and refresh: the unreachable message, every model unchanged.
5. **Automatic sync**, without waiting an hour (never shorten the interval in code):

   ```bash
   cd backend && uv run python -c "import asyncio, main; from app.services.litellm_sync_service import sync_opted_in_providers as j; print(asyncio.run(j()))"
   ```

   `import main` is needed: the ORM mappers resolve only when every model is imported.

## What it showed

| Check | Result |
|---|---|
| Listing shapes match the parsers | yes; token counts arrive as floats, `supported_reasoning_efforts` as a list or null |
| Non-chat models are not offered | yes |
| `sonnet-5-5` at Fast / low / medium / high / max | proxy received `reasoning_effort` low / low / medium / high / max; LiteLLM mapped them to adaptive thinking with `output_config.effort` |
| `gpt-5-5` at Fast / low / medium / high / max | none / low / medium / high / xhigh |
| A model that is the org small default | always runs as Fast (existing policy), whatever level is tested |
| Refresh statuses, add, by-hand remove | as designed; removing a model the proxy still serves is refused |
| Proxy stopped | `llm.litellm_unreachable`; no model changed |
| Job: quiet run | nothing added; a model the admin left unticked stays out |
| Job: a model and the default model leave the proxy | run 1 removes nothing and reports the default; run 2 removes the model, keeps the default; after the default moves, the next run removes it |
| Job: a pruned model returns, a never-seen model appears | both added with their facts |
| Job: proxy stopped | status `ok: false`, `llm.litellm_unreachable`; no model changed |

Notes on LiteLLM itself, seen in this run:

- LiteLLM 1.111.0 reports no price and a 200k window for
  `bedrock/us.anthropic.claude-sonnet-5-5-v1:0`; Bag of Words then shows "no price".
- A proxy with no database answers an unknown key with HTTP 400 ("No connected db"),
  so the error shown is "did not answer like a LiteLLM proxy", not "refused the key".
  A proxy with a database answers 401.

Not covered by this loop: a real upstream call (the models are mocked), and saving
from the browser dialog (add and remove were driven through the API).
