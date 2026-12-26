from sqlalchemy import Column, String, JSON, ForeignKey, Boolean, Integer, Float
from sqlalchemy.orm import relationship
from app.models.base import BaseSchema

# Assumed context window for a custom model whose model_id matches nothing in
# the catalog and whose admin set no explicit size. A NULL window quietly
# degrades every window-derived budget (prompt trim, compaction thresholds,
# transcript decay, fallback candidate selection), so custom models get a
# default instead; admins can adjust it per model in settings. 200k matches
# DEFAULT_TOKEN_BUDGET (context trim) and the compaction service's assumed
# window, and is a safe middle ground: most hosted models are ≥200k, and if
# the real window is smaller the overflow handler's budget-shrink retry now
# converges after one rejected call.
DEFAULT_CUSTOM_MODEL_CONTEXT_WINDOW = 200_000

# Model kinds that never chat: every query that picks a model for a chat or
# agent run excludes them.
TRANSCRIPTION_KIND = "transcription"
NON_CHAT_MODEL_KINDS = ("decision", TRANSCRIPTION_KIND)
# Agent models can chat only through an authorized agent assignment.
GENERAL_CHAT_EXCLUDED_KINDS = (*NON_CHAT_MODEL_KINDS, "agent")

LLM_MODEL_DETAILS = [
    {
        # https://developers.openai.com/api/docs/models/gpt-6.2-sol
        "name": "GPT-6.2 Sol",
        "model_id": "gpt-6.2-sol",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": True,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-6.3-astra
        # Replaces GPT-6.2 Astra at the same rates and window. Not the default:
        # it costs 4x Sol, so moving an org onto it is the admin's call.
        "name": "GPT-6.3 Astra",
        "model_id": "gpt-6.3-astra",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 8.00,
        "output_cost_per_million_tokens_usd": 40.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-6.2-astra
        "name": "GPT-6.2 Astra",
        "model_id": "gpt-6.2-astra",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 8.00,
        "output_cost_per_million_tokens_usd": 40.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-6-astra
        "name": "GPT-6 Astra",
        "model_id": "gpt-6-astra",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 10.00,
        "output_cost_per_million_tokens_usd": 50.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-6-sol
        "name": "GPT-6 Sol",
        "model_id": "gpt-6-sol",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-6.1-sol
        # Successor to GPT-6 Sol at the same $2/$10 and 1.05M window; GPT-6 Sol
        # stays because it is still served and not deprecated. Unlike GPT-6 Sol
        # it has no reasoning effort "none" (reasoning._FAMILIES), and cached
        # input is $0.10 — 0.05x (pricing._OPENAI_READ_RATE_OVERRIDES).
        "name": "GPT-6.1 Sol",
        "model_id": "gpt-6.1-sol",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        # https://openai.com/index/introducing-gpt-6-1-terra/
        # Successor to GPT-5.6 Terra at half its price: $1/$5, cached input
        # $0.05 — 0.05x (pricing._OPENAI_READ_RATE_OVERRIDES).
        "name": "GPT-6.1 Terra",
        "model_id": "gpt-6.1-terra",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 1.00,
        "output_cost_per_million_tokens_usd": 5.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-6-luna
        # Small default: half GPT-5.6 Luna's input price and under half its
        # output price, for the same 1.05M window.
        "name": "GPT-6 Luna",
        "model_id": "gpt-6-luna",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": True,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 0.10,
        "output_cost_per_million_tokens_usd": 0.50
    },
    {
        # https://developers.openai.com/api/docs/guides/decisions
        # Decision model (typed questions in, probabilities out — never chat).
        # Same wire id as the chat GPT-6 Luna above, served on POST /v1/decisions;
        # the catalog key differs so the two rows never collide. Input-only
        # pricing: Decisions charges $0.10/M uncached input, output is free.
        "name": "GPT-6 Luna Decisions",
        "model_id": "gpt-6-luna-decisions",
        "provider_type": "openai",
        "model_kind": "decision",
        "api_model_id": "gpt-6-luna",
        "decision_format": "openai",
        "max_questions": 400,
        "question_types": ["predicate", "choice", "score"],
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "input_cost_per_million_tokens_usd": 0.10,
        "output_cost_per_million_tokens_usd": 0.0
    },
    {
        "name": "GPT-5.6 Sol",
        "model_id": "gpt-5.6-sol",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 4.00,
        "output_cost_per_million_tokens_usd": 20.00
    },
    {
        "name": "GPT-5.6 Terra",
        "model_id": "gpt-5.6-terra",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 12.00
    },
    {
        "name": "GPT-5.6 Luna",
        "model_id": "gpt-5.6-luna",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 0.20,
        "output_cost_per_million_tokens_usd": 1.20
    },
    {
        "name": "GPT-5.5",
        "model_id": "gpt-5.5",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1050000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 30.00
    },
    {
        "name": "GPT-5.4",
        "model_id": "gpt-5.4",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 400000,
        "input_cost_per_million_tokens_usd": 2.50,
        "output_cost_per_million_tokens_usd": 15.00
    },
    {
        "name": "GPT-5.4 Mini",
        "model_id": "gpt-5.4-mini",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 400000,
        "input_cost_per_million_tokens_usd": 0.75,
        "output_cost_per_million_tokens_usd": 4.50
    },
    {
        "name": "GPT-5.2",
        "model_id": "gpt-5.2",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 400000,
        "input_cost_per_million_tokens_usd": 1.75,
        "output_cost_per_million_tokens_usd": 14.00
    },
    {
        # Successor to Claude Fable 5.1 at a lower price: $8/$40 per million
        # (5.1 is $10/$50), same 1M window and 128K output. 5.1 and 5 stay in
        # the catalog because they are still served. Selectable but not a
        # default: it is still 2x Opus 5.5 and 4x the Sonnet 5.5 default, so
        # moving an org onto it is the admin's cost decision.
        # https://platform.claude.com/docs/en/about-claude/pricing
        #
        # No client changes needed: the ``fable-5`` substring tags
        # (_NO_SAMPLING_PARAM_TAGS, reasoning.py) give it adaptive thinking and
        # no temperature, and ``fable-5-2`` is already in
        # _REJECTS_FORCED_TOOL_CHOICE_TAGS (forced tool_choice is a 400 here).
        # Cache reads are 0.025x base ($0.20) — see
        # pricing._ANTHROPIC_READ_RATE_OVERRIDES.
        "name": "Claude Fable 5.2",
        "model_id": "claude-fable-5-2",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 8.00,
        "output_cost_per_million_tokens_usd": 40.00
    },
    {
        # Predecessor of Claude Fable 5.2. Same tier, price and
        # 1M window as Claude Fable 5, which stays in the catalog because it is
        # still served. Selectable but not a default: at $10/$50 per million it
        # is 2x Opus 5 and 5x the Sonnet 5.5 default, so moving an org onto it
        # is a cost decision for the admin, not a catalog one.
        #
        # No client changes were needed for it: the ``fable-5`` substring tags
        # in the Anthropic client (_NO_SAMPLING_PARAM_TAGS) and in agent_v2
        # (_effort_to_thinking_config) already match ``claude-fable-5-1``, so it
        # correctly gets adaptive thinking and no temperature. Its one breaking
        # change vs Fable 5 — forced tool use (``tool_choice`` ``any``/``tool``)
        # returns a 400. The forced build step asks for one; the Anthropic
        # client sends ``auto`` instead to the models listed in
        # _REJECTS_FORCED_TOOL_CHOICE_TAGS (this one included).
        "name": "Claude Fable 5.1",
        "model_id": "claude-fable-5-1",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 10.00,
        "output_cost_per_million_tokens_usd": 50.00
    },
    {
        "name": "Claude Fable 5",
        "model_id": "claude-fable-5",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 10.00,
        "output_cost_per_million_tokens_usd": 50.00
    },
    {
        # Successor to Claude Sonnet 5.5 at the same price, window and output
        # limit. Selectable but not the default: Sonnet 5.5 keeps that.
        # https://platform.claude.com/docs/en/models/sonnet-5-6/migration-guide
        #
        # Same request rules as 5.5 except reasoning "off": ``between_tools``
        # is a 400 here, so claude_off_params sends adaptive at low effort.
        # An unset effort runs at the API default "medium" (5.5: "high").
        "name": "Claude Sonnet 5.6",
        "model_id": "claude-sonnet-5-6",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        # Successor to Claude Sonnet 5 and the Anthropic default: same 1M
        # window and 128K output, $2/$10 per million. Cache reads are 0.05x
        # ($0.10) — see pricing._ANTHROPIC_READ_RATE_OVERRIDES.
        #
        # Client handling rides on the existing ``sonnet-5`` substring tags:
        # _NO_SAMPLING_PARAM_TAGS drops temperature (non-default values 400),
        # and _effort_to_thinking_config sends adaptive thinking. We never send
        # ``{type: "disabled"}`` (a 400 here) — effort "off" sends
        # ``between_tools`` at low effort. Forced tool_choice also 400s: the
        # client sends ``auto`` here (_REJECTS_FORCED_TOOL_CHOICE_TAGS).
        "name": "Claude Sonnet 5.5",
        "model_id": "claude-sonnet-5-5",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": True,
        "is_default": True,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        # $2/$10 is now the standard price: Anthropic dropped the planned
        # 2026-09-01 increase to $3/$15.
        # https://platform.claude.com/docs/en/about-claude/pricing
        "name": "Claude Sonnet 5",
        "model_id": "claude-sonnet-5",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        # Successor to Claude Opus 5.5 at the same price, window and output
        # limit. Selectable but not a default: moving an org's default is the
        # admin's call. Requires 30-day data retention: an organization under
        # zero data retention gets a 400 and should enable Claude Opus 5.5.
        # https://platform.claude.com/docs/en/models/opus-5-6/migration-guide
        #
        # Same request rules as 5.5: ``opus-5`` in _NO_SAMPLING_PARAM_TAGS and
        # _effort_to_thinking_config, plus ``opus-5-6`` in
        # _REJECTS_FORCED_TOOL_CHOICE_TAGS, reasoning.claude_off_params and
        # pricing._ANTHROPIC_READ_RATE_OVERRIDES (0.05x cache reads).
        "name": "Claude Opus 5.6",
        "model_id": "claude-opus-5-6",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 4.00,
        "output_cost_per_million_tokens_usd": 20.00
    },
    {
        # Successor to Claude Opus 5, cheaper per token ($4/$20) with the same
        # 1M window and 128K output. Superseded by Claude Opus 5.6, so it ships
        # disabled; Anthropic still serves it.
        #
        # Client handling rides on existing substring tags: ``opus-5`` in
        # _NO_SAMPLING_PARAM_TAGS drops temperature, and in agent_v2's
        # _effort_to_thinking_config it gets adaptive thinking (budget_tokens
        # and ``disabled`` both 400 here; effort "off" omits the param, which
        # runs adaptive). Forced tool_choice also 400s: the client sends ``auto`` here (_REJECTS_FORCED_TOOL_CHOICE_TAGS).
        # Its 0.05x cache-read rate lives in pricing._ANTHROPIC_READ_RATE_OVERRIDES.
        "name": "Claude Opus 5.5",
        "model_id": "claude-opus-5-5",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 4.00,
        "output_cost_per_million_tokens_usd": 20.00
    },
    {
        "name": "Claude Opus 5",
        "model_id": "claude-opus-5",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 25.00
    },
    {
        "name": "Claude Opus 4.8",
        "model_id": "claude-opus-4-8",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 25.00
    },
    {
        # Successor to Claude Haiku 4.5: 1M window, 128K output, $0.10/$0.50
        # for prompts up to 100K tokens ($0.50/$2.50 above, applied by
        # pricing.long_context_multipliers). Cache reads/writes use the standard 0.1x / 1.25x / 2x, so no
        # pricing override. Adaptive thinking only (budget_tokens 400s), effort
        # low..max with API default "medium"; non-default temperature 400s
        # (``haiku-5`` in _NO_SAMPLING_PARAM_TAGS). The Anthropic small
        # default (took over from Haiku 4.5).
        "name": "Claude Haiku 5.5",
        "model_id": "claude-haiku-5-5",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": True,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 0.10,
        "output_cost_per_million_tokens_usd": 0.50
    },
    {
        "name": "Claude 4.5 Haiku",
        "model_id": "claude-haiku-4-5-20251001",
        "provider_type": "anthropic",
        "is_preset": True,
        "is_enabled": False,
        "is_small_default": False,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 200000,
        "max_output_tokens": 64000,
        "input_cost_per_million_tokens_usd": 1,
        "output_cost_per_million_tokens_usd": 5.00
    },
    # Google retires model ids aggressively, and a retired id is a hard 404
    # ("This model models/X is no longer available to new users") that no retry
    # or fallback can heal. gemini-3-pro-preview was shut down outright;
    # gemini-2.5-pro / gemini-2.5-flash still appear in Google's model list but
    # reject any project that had not already used them, which is every new
    # install. Prefer stable ids over preview ones for the defaults.
    {
        "name": "Gemini 3.6 Flash",
        "model_id": "gemini-3.6-flash",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": True,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 1.50,
        "output_cost_per_million_tokens_usd": 7.50
    },
    {
        # Flagship, stable (GA 2026-10-13). Not the default: switching a
        # provider's default is a product call, and this costs well above Flash.
        "name": "Gemini 4 Argon",
        "model_id": "gemini-4-argon",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        # Standard list price from 2026-12-01; until then Google bills an
        # introductory $2.00 / $10.00.
        "input_cost_per_million_tokens_usd": 4.00,
        "output_cost_per_million_tokens_usd": 20.00
    },
    {
        # GA 2026-11-18, $3.00 / $15.00 with no long-prompt tier. Same Gemini 4
        # surface as Argon (thinking_level only, GEMINI_LEVEL_ONLY_PREFIXES), so
        # no client changes. Not a default: that is a product call.
        # https://ai.google.dev/gemini-api/docs/pricing
        "name": "Gemini 4 Neon",
        "model_id": "gemini-4-neon",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 3.00,
        "output_cost_per_million_tokens_usd": 15.00
    },
    {
        # GA 2026-11-10. Like Argon, the standard list price applies from
        # 2026-12-01; until then Google bills an introductory $2.00 / $10.00.
        "name": "Gemini 4 Carbon",
        "model_id": "gemini-4-carbon",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 4.00,
        "output_cost_per_million_tokens_usd": 20.00
    },
    {
        # GA 2026-11-12, $1.50 / $7.50 (the Flash price point, also on the free
        # tier). Selectable, not a default.
        "name": "Gemini 4 Hydrogen",
        "model_id": "gemini-4-hydrogen",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 1.50,
        "output_cost_per_million_tokens_usd": 7.50
    },
    {
        # Stable (GA 2026-09-02), already the Vertex default; it was missing on
        # the Gemini Developer API. Standard price from 2027-01-01, like 3.6
        # Flash; until then Google bills an introductory $0.75 / $3.75.
        "name": "Gemini 3.8 Flash",
        "model_id": "gemini-3.8-flash",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 1.50,
        "output_cost_per_million_tokens_usd": 7.50
    },
    {
        # Preview channel, superseded by the stable Gemini 4 Argon. Selectable,
        # but deliberately not a default: a preview id is what got shut down.
        "name": "Gemini 3.1 Pro Preview",
        "model_id": "gemini-3.1-pro-preview",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        # Tiered: $4.00 / $18.00 above a 200k-token prompt, applied by
        # pricing.long_context_multipliers.
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 12.00
    },
    {
        "name": "Gemini 3.5 Flash-Lite",
        "model_id": "gemini-3.5-flash-lite",
        "provider_type": "google",
        "is_preset": True,
        "is_enabled": True,
        "is_small_default": True,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 0.30,
        "output_cost_per_million_tokens_usd": 2.50
    },
    # Google Cloud Vertex AI. A deliberately small, curated subset rather than
    # a mirror: what a project can actually call depends on which publisher
    # models its admin enabled in Model Garden and on per-base-model quota, so
    # the catalog cannot be authoritative here. It exists so that a new
    # provider has a default to test the connection against and something to
    # preselect; everything else is added as a custom model (vertex model ids
    # are admin-owned — see EDITABLE_MODEL_ID_PROVIDER_TYPES).
    #
    # The ids are intentionally the same strings the first-party catalogs use,
    # so the same model has one name across providers. LLMModel._get_static_details
    # matches on model_id alone and will resolve such a duplicate to the
    # first-party entry — harmless, because Vertex list pricing matches
    # first-party for both families.
    {
        "name": "Gemini 3.8 Flash",
        "model_id": "gemini-3.8-flash",
        "provider_type": "vertex",
        "is_preset": True,
        "is_enabled": True,
        # Gemini carries both defaults: it is the cheapest verified-working
        # family here, and unlike the Pro channel its ids are not previews.
        "is_default": True,
        "is_small_default": True,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        "input_cost_per_million_tokens_usd": 1.50,
        "output_cost_per_million_tokens_usd": 7.50
    },
    {
        # The Pro tier has no stable id — as on the Gemini Developer API, it is
        # preview-only. Selectable but deliberately not a default: the previous
        # id (gemini-3-pro-preview) already 404s on Vertex, which is exactly the
        # failure a default must not be exposed to.
        "name": "Gemini 3.1 Pro Preview",
        "model_id": "gemini-3.1-pro-preview",
        "provider_type": "vertex",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": True,
        "context_window_tokens": 1048576,
        "max_output_tokens": 65536,
        # Tiered: $4.00 / $18.00 above a 200k-token prompt, applied by
        # pricing.long_context_multipliers.
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 12.00
    },
    {
        "name": "Claude Sonnet 5.5",
        "model_id": "claude-sonnet-5-5",
        "provider_type": "vertex",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "max_output_tokens": 128000,
        "input_cost_per_million_tokens_usd": 2.00,
        "output_cost_per_million_tokens_usd": 10.00
    },
    {
        "name": "Claude Sonnet 5",
        "model_id": "claude-sonnet-5",
        "provider_type": "vertex",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "supports_vision": True,
        "context_window_tokens": 1000000,
        "input_cost_per_million_tokens_usd": 3.00,
        "output_cost_per_million_tokens_usd": 15.00
    },
    # Third-party MaaS models (xai/grok-*, zai-org/glm-*, meta/llama-*) are
    # deliberately NOT in the catalog: each needs its own Model Garden
    # enablement before it resolves at all, and they carry no list price we can
    # report. The OpenAI-compatible transport that serves them is still wired
    # (see LLM._build_vertex_client) — add one as a custom model to use it.
    # TypeSafe Jev — decision-only provider (System One). Pinned release, not
    # the moving `jev-latest` alias, so behavior changes only with a catalog
    # update. Source: https://docs.typesafe.ai/models.md — $0.042 per million
    # input tokens ($42/Btok), output free; 64k context per request (262k with
    # the long-context header); no separate limit on the number of questions.
    {
        "name": "Jev 1.14",
        "model_id": "jev-1.14.0",
        "provider_type": "typesafe",
        "model_kind": "decision",
        "decision_format": "systemone",
        # Throughput, measured 2026-12-14 (docs/feedback-loops/
        # 2026-12-14-sandbox-llm-decisions-v2.md): with a pooled HTTP client,
        # 48 requests in flight served 200-430 req/s at p50 ~95 ms and never
        # returned 429; past ~64 in flight the server only queues (p95 8 s at
        # 256). No rate cap: the limiter backs off on 429 if an account has one.
        "max_concurrency": 48,
        "max_questions": 1000,
        "question_types": ["predicate", "choice", "score"],
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": False,
        "context_window_tokens": 64000,
        "input_cost_per_million_tokens_usd": 0.042,
        "output_cost_per_million_tokens_usd": 0.0
    },
    # Image-generation models (produce images), not chat models. Gated by
    # supports_image_generation; consumed by LLM.generate_image / the
    # generate_image tool, which prefers them in this order. They replace
    # gpt-image-1, which OpenAI shuts down on 2026-12-01; dropping it from the
    # catalog disables it on preset providers at the next sync.
    # Priced per token: text input $5/M, image output $30/M (image input, $8/M,
    # only applies to edits, which are not wired). Same price for all four.
    {
        # https://developers.openai.com/api/docs/models/gpt-image-2.6-sunburst
        # Newest image models (2026-11-04), same price as 2.5. Listed first so
        # generate_image prefers them; they take the same generations params.
        "name": "GPT Image 2.6 Sunburst",
        "model_id": "gpt-image-2.6-sunburst",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": False,
        "supports_image_generation": True,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 30.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-image-2.6-flare
        "name": "GPT Image 2.6 Flare",
        "model_id": "gpt-image-2.6-flare",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": False,
        "supports_image_generation": True,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 30.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-image-2.5-sunburst
        "name": "GPT Image 2.5 Sunburst",
        "model_id": "gpt-image-2.5-sunburst",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": False,
        "supports_image_generation": True,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 30.00
    },
    {
        # https://developers.openai.com/api/docs/models/gpt-image-2.5-flare
        "name": "GPT Image 2.5 Flare",
        "model_id": "gpt-image-2.5-flare",
        "provider_type": "openai",
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": False,
        "supports_image_generation": True,
        "input_cost_per_million_tokens_usd": 5.00,
        "output_cost_per_million_tokens_usd": 30.00
    },
    # Speech-to-text models (model_kind "transcription"), not chat models:
    # consumed by LLM.transcribe, which turns a voice message into the text the
    # agent reads. The older gpt-4o-transcribe, gpt-4o-mini-transcribe and
    # whisper-1 shut down on 2027-02-26, so they are not listed.
    {
        # https://developers.openai.com/api/docs/models/gpt-transcribe
        # Priced per minute of audio ($0.0045), not per token. The API reports
        # usage as seconds of audio, which LLM.transcribe records as the
        # prompt-token count: the input rate below is the price of one million
        # seconds (0.0045 / 60 * 1e6), so the cost console shows real dollars.
        "name": "GPT Transcribe",
        "model_id": "gpt-transcribe",
        "provider_type": "openai",
        "model_kind": TRANSCRIPTION_KIND,
        "is_preset": True,
        "is_enabled": True,
        "is_default": False,
        "is_small_default": False,
        "supports_vision": False,
        "input_cost_per_million_tokens_usd": 75.00,
        "output_cost_per_million_tokens_usd": 0.0
    }
]

class LLMModel(BaseSchema):
    __tablename__ = "llm_models"
    
    name = Column(String, nullable=False)
    model_id = Column(String, nullable=False)  # The actual model ID used with the provider
    is_custom = Column(Boolean, default=False)  # Whether this is a custom model ID
    config = Column(JSON, nullable=True)  # Model-specific configurations
    is_preset = Column(Boolean, default=False, nullable=False)  # If True, cannot be deleted
    is_enabled = Column(Boolean, default=True, nullable=False)  # Can be disabled but not deleted
    is_default = Column(Boolean, default=False, nullable=False)  # If True, this is the default model for the organization
    is_small_default = Column(Boolean, default=False, nullable=False)  # Optional small default model per organization
    is_restricted = Column(Boolean, default=False, nullable=False)  # If True, usable only by granted principals (plus admins/org defaults). EE feature.
    supports_vision = Column(Boolean, default=False, nullable=False)  # Effective flag: whether model accepts image inputs
    # Manual admin override for vision. NULL = follow the catalog (LLM_MODEL_DETAILS); True/False = admin-set,
    # persisted across catalog re-syncs. `supports_vision` above is the resolved value inference reads.
    supports_vision_override = Column(Boolean, nullable=True)
    # Whether the model *produces* images (image-generation models like gpt-image-2.5-sunburst),
    # as opposed to supports_vision which is about accepting image *inputs*. Resolved
    # from the catalog on sync; gates LLM.generate_image and the generate_image tool.
    supports_image_generation = Column(Boolean, default=False, nullable=False)
    # Manual admin override for image generation. NULL = follow the catalog; True/False
    # = admin-set (e.g. marking a custom model as an image model), persisted across
    # catalog re-syncs. `supports_image_generation` above is the resolved value.
    supports_image_generation_override = Column(Boolean, nullable=True)
    # "chat" (default), "agent", "decision" or "transcription". Decision models answer
    # typed questions with calibrated probabilities (POST /v1/decisions or
    # /v1/systemone); transcription models turn speech into text
    # (LLM.transcribe). Neither is ever offered for chat: every chat-model
    # query filters on GENERAL_CHAT_EXCLUDED_KINDS. Settings for the
    # decision wire format live in ``config`` (see app.ai.llm.decisions).
    model_kind = Column(String(16), nullable=False, default="chat", server_default="chat")
    # Token limits
    context_window_tokens = Column(Integer, nullable=True)  # Max prompt+completion tokens
    # Manual admin override for the context window. NULL = follow the catalog (LLM_MODEL_DETAILS);
    # a value = admin-set (e.g. a Bedrock deployment capped at 100k), persisted across catalog
    # re-syncs. `context_window_tokens` above is the resolved value the agent's token budget reads.
    context_window_tokens_override = Column(Integer, nullable=True)
    max_output_tokens = Column(Integer, nullable=True)  # Max model output tokens
    # Pricing (USD per million tokens)
    input_cost_per_million_tokens_usd = Column(Float, nullable=True)
    output_cost_per_million_tokens_usd = Column(Float, nullable=True)
    # Manual admin pricing overrides. NULL = follow the catalog (LLM_MODEL_DETAILS);
    # a value = admin-set via the pricing endpoint (e.g. a negotiated or corrected
    # rate), persisted across catalog re-syncs. The two columns above stay the
    # resolved values the cost console and Auto-router savings math read.
    input_cost_per_million_tokens_usd_override = Column(Float, nullable=True)
    output_cost_per_million_tokens_usd_override = Column(Float, nullable=True)
    
    provider_id = Column(String, ForeignKey('llm_providers.id'), nullable=False)
    provider = relationship("LLMProvider", back_populates="models", lazy="selectin")
    organization_id = Column(String, ForeignKey('organizations.id'), nullable=False)
    organization = relationship("Organization", back_populates="llm_models", lazy="selectin")

    @property
    def is_decision(self) -> bool:
        return (self.model_kind or "chat") == "decision"

    @property
    def is_transcription(self) -> bool:
        return (self.model_kind or "chat") == TRANSCRIPTION_KIND

    # Pricing helpers -----------------------------------------------------
    def _get_static_details(self) -> dict | None:
        for detail in LLM_MODEL_DETAILS:
            if detail.get("model_id") == self.model_id:
                return detail
        return None

    def get_input_cost_rate(self) -> float | None:
        if self.input_cost_per_million_tokens_usd is not None:
            return float(self.input_cost_per_million_tokens_usd)
        detail = self._get_static_details()
        if detail:
            return detail.get("input_cost_per_million_tokens_usd")
        return None

    def get_output_cost_rate(self) -> float | None:
        if self.output_cost_per_million_tokens_usd is not None:
            return float(self.output_cost_per_million_tokens_usd)
        detail = self._get_static_details()
        if detail:
            return detail.get("output_cost_per_million_tokens_usd")
        return None
