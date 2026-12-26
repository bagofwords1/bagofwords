"""Cached-token pricing, keyed on the model family rather than the account.

Cache rates are a property of the model FAMILY, not of the provider account that
serves it. Claude bills cache reads at 0.1x the input rate and cache writes at
1.25x (5-minute TTL) or 2x (1-hour TTL) whether it is reached through the
first-party API, Google Vertex, Azure AI Foundry or Amazon Bedrock. Pricing on
``LLMProvider.provider_type`` therefore got three routes wrong at once:

  * Claude on Vertex (``provider_type == "vertex"``) matched no branch at all,
    so every cached token was priced at $0;
  * Claude on Azure Foundry (``provider_type == "azure"``) took the OpenAI
    branch and *subtracted* a 50% discount from a cost that never included
    those tokens, because Anthropic excludes cache reads from ``input_tokens``;
  * Claude on Bedrock and Gemini had no branch at all.

The second axis is how a provider REPORTS cached tokens, which decides whether
they must be added to the bill or are already inside it:

  * Anthropic-family responses report ``cache_read_input_tokens`` and
    ``cache_creation_input_tokens`` ALONGSIDE ``input_tokens`` — the cached
    tokens are excluded from the uncached count, so each is billed separately.
  * OpenAI-family responses report ``prompt_tokens_details.cached_tokens`` as a
    SUBSET of ``prompt_tokens`` — the cached tokens are already billed at full
    rate, so the discount is applied as a rebate.

Getting that distinction wrong is the single most common cause of a cost
console that disagrees with the provider's invoice, so it is modelled
explicitly here rather than left to a per-branch comment.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from app.ai.llm.reasoning import OPENAI_WIRE_PROVIDER_TYPES
from app.utils.llm_provider_types import is_openai_compatible

# Model families. The name is the billing behavior, not the vendor: a Claude
# model served by Bedrock is ANTHROPIC here because that is how its tokens price.
ANTHROPIC = "anthropic"
OPENAI = "openai"
GOOGLE = "google"
UNKNOWN = "unknown"

# TTL labels. The Anthropic cache-write rate depends on which one was used, and
# the response reports the split (usage.cache_creation.ephemeral_{5m,1h}_input_tokens),
# so this is read back from the provider rather than inferred from our config.
TTL_5M = "5m"
TTL_1H = "1h"


@dataclass(frozen=True)
class CacheRates:
    """Cached-token rates as multiples of the model's normal input rate.

    ``cached_inside_prompt_tokens`` is the normalization flag described in the
    module docstring: True means the provider already billed those tokens at
    full rate inside ``prompt_tokens`` and we owe a rebate; False means they are
    reported separately and we owe their cost.

    ``reports_cache`` is False for families whose client gives us no cache
    telemetry at all. It exists so a cache hit rate of 0 can be rendered as
    "not reported" instead of "caching is broken" — the two are
    indistinguishable from the token counts alone.
    """

    read: float
    write_5m: Optional[float]
    write_1h: Optional[float]
    cached_inside_prompt_tokens: bool
    reports_cache: bool

    def write_multiplier(self, ttl: str) -> Optional[float]:
        return self.write_1h if ttl == TTL_1H else self.write_5m


_RATES = {
    # Cache reads 0.1x, writes 1.25x at the 5-minute TTL and 2x at the 1-hour
    # TTL. Reported alongside input_tokens, so each is billed on its own.
    ANTHROPIC: CacheRates(
        read=0.10, write_5m=1.25, write_1h=2.00,
        cached_inside_prompt_tokens=False, reports_cache=True,
    ),
    # Legacy OpenAI default. GPT-6.2 has separate read and write pricing.
    OPENAI: CacheRates(
        read=0.50, write_5m=None, write_1h=None,
        cached_inside_prompt_tokens=True, reports_cache=True,
    ),
    # The Gemini client surfaces no cached-token counts today, so there is
    # nothing to price and nothing to report.
    GOOGLE: CacheRates(
        read=0.0, write_5m=None, write_1h=None,
        cached_inside_prompt_tokens=False, reports_cache=False,
    ),
    UNKNOWN: CacheRates(
        read=0.0, write_5m=None, write_1h=None,
        cached_inside_prompt_tokens=False, reports_cache=False,
    ),
}


def is_anthropic_model_id(model_id: Optional[str]) -> bool:
    """Whether a deployment name denotes an Anthropic model.

    Deployment names are admin-chosen, so this is a heuristic: Foundry and
    Bedrock default to a name carrying the family (``claude-haiku-4-5``,
    ``anthropic.claude-sonnet-5``), and a renamed deployment still matches as
    long as it keeps the family in the name.
    """
    name = (model_id or "").strip().lower()
    return "claude" in name or "anthropic" in name


def _is_gemini_model_id(model_id: Optional[str]) -> bool:
    name = (model_id or "").strip().lower()
    return "gemini" in name or "bison" in name or "gecko" in name


def resolve_family(provider_type: Optional[str], model_id: Optional[str] = None) -> str:
    """Billing family for a (provider, model) pair.

    The model id decides for every multi-vendor surface — Bedrock, Vertex,
    Azure and OpenAI-compatible gateways all serve more than one family, and a
    gateway alias fronting Claude prices as Claude no matter which wire protocol
    carried it.
    """
    ptype = (provider_type or "").strip().lower()
    if ptype == "anthropic":
        return ANTHROPIC
    if ptype == "google":
        return GOOGLE
    if is_anthropic_model_id(model_id):
        return ANTHROPIC
    if _is_gemini_model_id(model_id):
        return GOOGLE
    if ptype in ("openai", "azure", "bedrock", "vertex") or is_openai_compatible(ptype):
        # Bedrock and Vertex also serve first-party model families (Nova,
        # Gemini) that we have no cache telemetry for; those fall through to
        # the OpenAI-shaped rebate only when the client actually reports a
        # cached-token count, which today it does not.
        return UNKNOWN if ptype in ("bedrock", "vertex") else OPENAI
    return UNKNOWN


# Per-model cache-READ rates that differ from their family's. The family rate
# is the rule; this is the exception list, kept next to it so the two cannot
# drift apart.
#
# Claude Fable 5.1 and Claude Mythos 5.1 price a cache hit at 0.025x base input
# — $0.25/MTok against their $10 base — where the rest of the family pays 0.1x.
# Billing them at the family rate overstates every cached read on them by 4x,
# and cache reads dominate a long agent run, so the error lands hardest on the
# most expensive models we serve.
#
# Matched on the VERSION-QUALIFIED tag, never the family: Claude Fable 5 and
# Claude Mythos 5 really are 0.1x, so a bare "fable-5" or "mythos" would sweep
# them in and under-report their cost by 4x — the same bug reversed. An id
# matching nothing here keeps its family rate, which is the safe direction for
# a model we have not priced yet.
#
# Cache WRITES are unaffected: both bill at the family's 1.25x / 2x.
# https://platform.claude.com/docs/en/about-claude/pricing — "Cache hits and
# refreshes on Claude Fable 5.1 and Claude Mythos 5.1 are priced at 0.025x the
# base input price. All other models use the standard 0.1x multiplier."
_ANTHROPIC_READ_RATE_OVERRIDES = (
    # Fable/Mythos 5.2: $0.20/MTok against an $8 base — also 0.025x.
    (("fable-5-1", "mythos-5-1", "fable-5-2", "mythos-5-2"), 0.025),
    # Claude Opus 5.5 / 5.6: $0.20/MTok cache reads against a $4 base. Tagged
    # by version so Claude Opus 5 (0.1x) is not swept in.
    (("opus-5-5", "opus-5-6"), 0.05),
    # Claude Sonnet 5.5 / 5.6: $0.10/MTok against a $2 base. Claude Sonnet 5
    # stays at 0.1x.
    (("sonnet-5-5", "sonnet-5-6"), 0.05),
)


# OpenAI-family counterpart: here `read` is the cached price as a fraction of
# base input (the family default is 0.5). GPT-6 Sol lists cached input at
# $0.20 against $2 and GPT-6.1 Sol at $0.10 against $2. Matched on the id
# prefix; ids not listed keep the family rate until someone prices them.
# https://developers.openai.com/api/docs/models/gpt-6-sol
# https://developers.openai.com/api/docs/models/gpt-6.1-sol
_OPENAI_READ_RATE_OVERRIDES = (
    (("gpt-6.1-sol",), 0.05),
    # GPT-6.1 Terra: $0.05 cached against $1.
    # https://openai.com/index/introducing-gpt-6-1-terra/
    (("gpt-6.1-terra",), 0.05),
    (("gpt-6-sol",), 0.10),
)


def _openai_read_rate_override(model_id: Optional[str]) -> Optional[float]:
    name = (model_id or "").strip().lower().rsplit("/", 1)[-1]
    for prefixes, rate in _OPENAI_READ_RATE_OVERRIDES:
        if name.startswith(prefixes):
            return rate
    return None


def _anthropic_read_rate_override(model_id: Optional[str]) -> Optional[float]:
    name = (model_id or "").strip().lower()
    for tags, rate in _ANTHROPIC_READ_RATE_OVERRIDES:
        if any(tag in name for tag in tags):
            return rate
    return None


# Providers whose client always speaks the OpenAI wire format, whatever model
# is behind them. A Claude model reached through one (a LiteLLM or OpenRouter
# gateway) prices as Claude but reports usage OpenAI-shaped: cache reads and
# writes are already inside prompt_tokens. Every other provider serves Claude
# through the native Messages client (anthropic, azure, vertex) or Converse
# (bedrock), which report them beside it.
_OPENAI_WIRE_PROVIDERS = OPENAI_WIRE_PROVIDER_TYPES


def rates_for(provider_type: Optional[str], model_id: Optional[str] = None) -> CacheRates:
    rates = _family_rates(provider_type, model_id)
    if (provider_type or "").strip().lower() in _OPENAI_WIRE_PROVIDERS:
        return replace(rates, cached_inside_prompt_tokens=True)
    return rates


def cache_inside_prompt_tokens(provider_type: Optional[str], model_id: Optional[str] = None) -> bool:
    """Whether a usage row's prompt_tokens already counts its cache reads and
    writes (OpenAI wire format) or reports them beside it (Anthropic Messages,
    Bedrock Converse). The one rule token totals and cost both follow."""
    return rates_for(provider_type, model_id).cached_inside_prompt_tokens


def _family_rates(provider_type: Optional[str], model_id: Optional[str] = None) -> CacheRates:
    family = resolve_family(provider_type, model_id)
    rates = _RATES[family]
    # Anthropic-family only. `read` means different things per family — an
    # additive cost here, but the *cached price* behind a rebate for the
    # OpenAI family — so an Anthropic rate applied to an OpenAI-shaped
    # calculation would silently compute a 97.5% refund.
    if family == ANTHROPIC:
        override = _anthropic_read_rate_override(model_id)
        if override is not None:
            return replace(rates, read=override)
    if family == OPENAI:
        if is_gpt62_chat(model_id):
            return replace(rates, read=0.05)
        override = _openai_read_rate_override(model_id)
        if override is not None:
            return replace(rates, read=override)
    return rates


def is_gpt62_chat(model_id: Optional[str]) -> bool:
    name = (model_id or "").lower().rsplit("/", 1)[-1]
    return name in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra")


def long_context_pricing(model_id: Optional[str], prompt_tokens: int) -> bool:
    return prompt_tokens > 272_000 and is_gpt62_chat(model_id)


# Claude Haiku 5.5 is priced by prompt length: a request whose prompt is over
# 100,000 tokens pays 5x on everything — input, output, cache reads and cache
# writes ($0.10/$0.50 -> $0.50/$2.50 per MTok). "Prompt length" counts every
# input token, cache reads and writes included, and each request is priced on
# its own. Matched on the version tag so Haiku 4.5 (flat) is not swept in.
# https://platform.claude.com/docs/en/about-claude/pricing#long-context-pricing
_HAIKU_5_5_LONG_PROMPT_TOKENS = 100_000
_HAIKU_5_5_LONG_PROMPT_MULTIPLIER = 5.0


# Gemini 3.1 Pro (Preview) is tiered by prompt length: over 200K prompt tokens
# it bills $4.00 / $18.00 instead of $2.00 / $12.00 per MTok (2x input, 1.5x
# output). The Gemini 4 and Flash models have no such tier.
# https://ai.google.dev/gemini-api/docs/pricing
_GEMINI_3_1_PRO_LONG_PROMPT_TOKENS = 200_000


def _is_gemini_3_1_pro(model_id: Optional[str]) -> bool:
    return "gemini-3.1-pro" in (model_id or "").lower()


def _is_haiku_5_5(model_id: Optional[str]) -> bool:
    return "haiku-5-5" in (model_id or "").lower()


def long_context_multipliers(
    model_id: Optional[str],
    prompt_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> tuple[float, float]:
    """(input, output) price multipliers for a long prompt; (1, 1) otherwise.

    ``prompt_tokens`` is the provider's uncached-input count. For OpenAI it
    already includes cached tokens; for Anthropic it does not, so the cache
    tokens are added back to measure the prompt's real length.
    """
    if long_context_pricing(model_id, prompt_tokens):
        return 2.0, 1.5
    if _is_gemini_3_1_pro(model_id) and int(prompt_tokens or 0) > _GEMINI_3_1_PRO_LONG_PROMPT_TOKENS:
        # The Gemini client reports no cache split, so prompt_tokens is the
        # whole prompt.
        return 2.0, 1.5
    if _is_haiku_5_5(model_id):
        total = sum(max(int(n or 0), 0) for n in (prompt_tokens, cache_read_tokens, cache_write_tokens))
        if total > _HAIKU_5_5_LONG_PROMPT_TOKENS:
            return _HAIKU_5_5_LONG_PROMPT_MULTIPLIER, _HAIKU_5_5_LONG_PROMPT_MULTIPLIER
    return 1.0, 1.0


def cached_input_cost(
    rate_per_million: float,
    prompt_tokens: int,
    cache_read_tokens: int,
    cache_write_5m_tokens: int,
    cache_write_1h_tokens: int,
    provider_type: Optional[str],
    model_id: Optional[str] = None,
    cache_creation_tokens: int = 0,
    cache_write_12h_tokens: int = 0,
) -> float:
    """Input-token cost in USD, cached tokens priced by family and TTL.

    ``prompt_tokens`` is whatever the provider called uncached input. For an
    OpenAI-family response that number already includes the cached tokens, so
    the read rate is applied as a rebate; for an Anthropic-family response it
    does not, so the read and write rates are additive.
    """
    if not rate_per_million or rate_per_million <= 0:
        return 0.0
    rates = rates_for(provider_type, model_id)
    per_token = float(rate_per_million) / 1_000_000

    writes = max(
        int(cache_creation_tokens or 0),
        sum(max(int(n or 0), 0) for n in (cache_write_5m_tokens, cache_write_1h_tokens, cache_write_12h_tokens)),
    )
    input_multiplier, _ = long_context_multipliers(
        model_id, int(prompt_tokens or 0), int(cache_read_tokens or 0), writes
    )
    per_token *= input_multiplier

    cost = max(int(prompt_tokens or 0), 0) * per_token

    reads = max(int(cache_read_tokens or 0), 0)
    if reads:
        if rates.cached_inside_prompt_tokens:
            # Already charged at full rate inside prompt_tokens; refund the
            # difference between full price and the cached price.
            cost -= reads * per_token * (1.0 - rates.read)
        else:
            cost += reads * per_token * rates.read

    if is_gpt62_chat(model_id):
        # Writes are already included in input. Charge only the premium.
        writes_30m = max(cache_creation_tokens - cache_write_12h_tokens, 0)
        cost += (0.25 * writes_30m + 1.5 * cache_write_12h_tokens) * per_token

    for tokens, ttl in ((cache_write_5m_tokens, TTL_5M), (cache_write_1h_tokens, TTL_1H)):
        n = max(int(tokens or 0), 0)
        if not n:
            continue
        multiplier = rates.write_multiplier(ttl)
        if multiplier:
            # Inside prompt_tokens the write was already charged at full rate;
            # only the premium over it is owed.
            if rates.cached_inside_prompt_tokens:
                multiplier -= 1.0
            cost += n * per_token * multiplier

    return max(cost, 0.0)


def cache_hit_rate(
    prompt_tokens: int,
    cache_read_tokens: int,
    cache_creation_tokens: int,
    provider_type: Optional[str],
    model_id: Optional[str] = None,
) -> Optional[float]:
    """Share of input tokens served from cache, or None when unmeasurable.

    None means the family reports no cache telemetry — rendering that as 0%
    would be indistinguishable from caching being broken, which is the failure
    mode this return type exists to prevent.

    The denominator differs by family for the same reason the cost does: on an
    Anthropic-family response the cached tokens sit outside ``prompt_tokens``
    and have to be added back in; on an OpenAI-family response they are already
    inside it.
    """
    rates = rates_for(provider_type, model_id)
    if not rates.reports_cache:
        return None

    prompt = max(int(prompt_tokens or 0), 0)
    reads = max(int(cache_read_tokens or 0), 0)
    writes = max(int(cache_creation_tokens or 0), 0)

    total = prompt if rates.cached_inside_prompt_tokens else prompt + reads + writes
    if total <= 0:
        return None
    return min(reads / total, 1.0)
