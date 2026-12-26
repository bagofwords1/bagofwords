"""One context budget for the planner prompt — contract tests.

  - every threshold derives from the RECEIVING model's window, in order
  - the token anchor calibrates the estimate with the provider's count
  - the last-resort trim never cuts the rolling summary or the opening
    exchange, and drops whole oldest conversation lines first
  - history decay keeps ids while shrinking older messages
  - the governor runs the ladder in order: nothing below the cheap threshold,
    decay before folding, at most one synchronous fold per run
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.ai.context.context_budget import (
    TokenAnchor,
    budget_for,
    estimate_planner_input_tokens,
)
from app.ai.context.context_hub import trim_context_to_budget
from app.ai.context.sections.messages_section import MessageItem, MessagesSection


def _model(window):
    m = MagicMock()
    m.context_window_tokens = window
    return m


# ------------------------------------------------------------------ budget


def test_threshold_ratios_overridable_for_testing(monkeypatch):
    monkeypatch.setenv("BOW_CONTEXT_SUMMARIZE_RATIO", "0.3")
    monkeypatch.setenv("BOW_CONTEXT_CHEAP_RATIO", "0.2")
    monkeypatch.setenv("BOW_CONTEXT_TARGET_RATIO", "0.1")
    b = budget_for(_model(100_000))
    assert b.summarize_at == int(b.usable * 0.3)


# ------------------------------------------------------------------ anchor


@pytest.mark.parametrize("actual,estimate,later", [(30_000, 21_000, 25_000), (9_000, 12_000, 14_000)])
def test_anchor_calibrates_estimate_with_provider_count(actual, estimate, later):
    a = TokenAnchor()
    assert a.measure(later) == later  # no evidence yet → the estimate
    a.record(actual, estimate)
    assert a.measure(estimate) == actual
    assert a.measure(later) == later + (actual - estimate)


def test_estimate_counts_transcript_or_observations_not_both():
    transcript = MagicMock()
    transcript.turns = [1]
    transcript.tokens.return_value = 5_000
    pi = SimpleNamespace(messages_context="x" * 3_000, past_observations=[{"a": "b" * 300}], transcript=transcript)
    assert estimate_planner_input_tokens(pi) == 1_000 + 5_000


# ------------------------------------------------------------------ trim


def _section(n_lines: int, *, summary: str, opening: str) -> MessagesSection:
    head = [MessageItem(role="user", timestamp="09:00", text=opening)]
    body = []
    for i in range(n_lines):
        body.append(MessageItem(
            role="user" if i % 2 == 0 else "system",
            timestamp="10:00",
            text=f"line-{i} " + ("detail " * 60),
        ))
    return MessagesSection(items=head + body, history_summary=summary, head_count=1)


@pytest.mark.parametrize("n_lines,window", [(60, 12_000), (200, 12_000), (400, 14_000)])
def test_trim_never_cuts_summary_or_opening_exchange(n_lines, window):
    summary = "SUMMARY-SENTINEL " + ("fact " * 400)
    opening = "OPENING-SENTINEL what are my sales"
    rendered = _section(n_lines, summary=summary, opening=opening).render()
    pi = SimpleNamespace(messages_context=rendered, past_observations=None, last_observation=None)
    trim_context_to_budget(pi, model_context_window=window)

    out = pi.messages_context
    assert len(out) < len(rendered)
    assert "SUMMARY-SENTINEL" in out and out.count("fact ") == summary.count("fact ")
    assert "OPENING-SENTINEL" in out
    assert f"line-{n_lines - 1} " in out          # newest kept
    assert "line-0 " not in out                    # oldest dropped first
    # Whole lines only: every surviving conversation line is complete.
    body = out.split("<conversation>")[1].split("</conversation>")[0]
    for line in body.strip().split("\n")[1:]:
        assert line.startswith(("User", "Assistant")), line[:40]


# ------------------------------------------------------------------ governor


def _agent(window: int, *, anchor_offset: int = 0):
    import app.ai.agent_v2 as agent_v2_mod

    agent = object.__new__(agent_v2_mod.AgentV2)
    agent.model = _model(window)
    agent.small_model = _model(window)
    agent.report = MagicMock()
    agent._context_budget_factor = 1.0
    agent._ctx_anchor = TokenAnchor(offset=anchor_offset, known=True)
    agent._ctx_anchor_loaded = True
    agent._sync_fold_done = False
    agent._history_reload_pending = False
    agent._compaction_attempted = False
    agent._schedule_background_fold = MagicMock()
    agent.transcript = SimpleNamespace(turns=[], history_turn_count=0)
    agent.context_hub = MagicMock()
    agent.context_hub.get_view.return_value = SimpleNamespace(warm=SimpleNamespace(messages=None))
    return agent


def _planner_input(chars: int):
    return SimpleNamespace(messages_context="m" * chars, transcript=None, past_observations=None)


def test_governor_decays_history_before_folding():
    """Over the cheap threshold, a cheap rung that brings the prompt back
    under budget means no synchronous LLM fold — only a background one."""
    agent = _agent(100_000)
    agent._sync_fold = AsyncMock()
    b = budget_for(agent.model)
    items = [MessageItem(role="system", timestamp="10:00", text=f"Tool: x → query_id: q-{i} " + "z" * 7_000) for i in range(40)]
    sec = MessagesSection(items=items)
    pi = SimpleNamespace(messages_context=sec.render(), transcript=None, past_observations=None)
    # Size the anchor so the full render lands between cheap and summarize.
    est = estimate_planner_input_tokens(pi)
    agent._ctx_anchor = TokenAnchor(offset=int((b.cheap_at + b.summarize_at) / 2) - est, known=True)

    stats = asyncio.run(agent._govern_context(pi, sec))
    assert any(r.startswith("history_decay") for r in stats["rungs"])
    assert stats["after"] < stats["before"]
    agent._schedule_background_fold.assert_called_once()
    agent._sync_fold.assert_not_called()


def test_governor_folds_synchronously_once_per_run_when_over_summarize():
    agent = _agent(100_000)
    b = budget_for(agent.model)
    folded = MessagesSection(items=[MessageItem(role="user", text="recent ask")], history_summary="short summary")

    async def _fake_fold(mode="auto_sync"):
        agent.context_hub.get_view.return_value = SimpleNamespace(warm=SimpleNamespace(messages=folded))
        return {"status": "compacted"}

    agent._sync_fold = AsyncMock(side_effect=_fake_fold)
    pi = _planner_input((b.summarize_at + 5_000) * 3)
    stats = asyncio.run(agent._govern_context(pi, None))
    agent._sync_fold.assert_awaited_once()
    assert "short summary" in pi.messages_context
    assert stats["after"] < b.summarize_at

    # Still over budget on the next request of the same run: no second fold.
    pi2 = _planner_input((b.summarize_at + 5_000) * 3)
    asyncio.run(agent._govern_context(pi2, None))
    agent._sync_fold.assert_awaited_once()


def test_governor_uses_a_finished_background_fold_without_another_llm_call():
    agent = _agent(100_000)
    agent._sync_fold = AsyncMock()
    agent._sync_fold_done = True
    agent._history_reload_pending = True
    folded = MessagesSection(items=[MessageItem(role="user", text="recent")], history_summary="bg summary")

    async def _reload():
        agent._history_reload_pending = False
        return SimpleNamespace(warm=SimpleNamespace(messages=folded))

    agent._reload_history_after_fold = AsyncMock(side_effect=_reload)
    b = budget_for(agent.model)
    pi = _planner_input((b.summarize_at + 5_000) * 3)
    asyncio.run(agent._govern_context(pi, None))
    agent._reload_history_after_fold.assert_awaited_once()
    agent._sync_fold.assert_not_called()
    assert "bg summary" in pi.messages_context


@pytest.mark.parametrize("with_summary", [False, True])
def test_trim_cuts_single_line_history_without_touching_summary(with_summary):
    """History with no line boundaries (one giant line) is still trimmed —
    oldest characters first — and a pinned summary still survives."""
    summary_block = "<history_summary>\nSUMMARY-SENTINEL\n</history_summary>\n" if with_summary else ""
    body = "OLDEST" + ("m" * 200_000) + "NEWEST"
    text = f"{summary_block}<conversation>{body}</conversation>" if with_summary else body
    pi = SimpleNamespace(messages_context=text, past_observations=None, last_observation=None)
    trim_context_to_budget(pi, model_context_window=20_000)
    out = pi.messages_context
    assert len(out) < len(text)
    assert "NEWEST" in out and "OLDEST" not in out
    assert ("SUMMARY-SENTINEL" in out) == with_summary


def test_trim_never_cuts_a_summary_only_history():
    summary = "<history_summary>\nSUMMARY-SENTINEL " + ("fact " * 3000) + "\n</history_summary>"
    pi = SimpleNamespace(messages_context=summary, past_observations=None, last_observation=None)
    trim_context_to_budget(pi, model_context_window=12_000)
    assert pi.messages_context == summary


def test_governor_folds_when_the_live_window_drops_rows_even_under_budget():
    """Short turns never reach the token thresholds; a full live window must
    still trigger a fold, or the oldest turns vanish unsummarized."""
    agent = _agent(200_000)
    folded = MessagesSection(items=[MessageItem(role="user", text="recent")], history_summary="window summary")

    async def _fake_fold(mode="auto_sync", max_tail_rows=None):
        assert max_tail_rows and max_tail_rows > 0
        agent.context_hub.get_view.return_value = SimpleNamespace(warm=SimpleNamespace(messages=folded))
        return {"status": "compacted"}

    agent._sync_fold = AsyncMock(side_effect=_fake_fold)
    section = MessagesSection(items=[MessageItem(role="user", text="hi")], dropped_count=3)
    pi = _planner_input(300)
    asyncio.run(agent._govern_context(pi, section))
    agent._sync_fold.assert_awaited_once()
    assert "window summary" in pi.messages_context

    # A child never folds the parent's window.
    child = _agent(200_000)
    child._is_sub_agent = True
    child._sync_fold = AsyncMock()
    asyncio.run(child._govern_context(_planner_input(300), section))
    child._sync_fold.assert_not_called()


@pytest.mark.parametrize("cache_read,cache_write", [(150_000, 0), (0, 150_000), (100_000, 40_000)])
def test_anthropic_cached_input_counts_toward_the_measured_prompt(cache_read, cache_write):
    """Anthropic reports cache reads/writes outside prompt_tokens; the anchor
    must calibrate against the whole prompt the provider processed."""
    from app.ai.context.context_budget import total_input_tokens
    usage = SimpleNamespace(prompt_tokens=5_000, cache_read_tokens=cache_read, cache_creation_tokens=cache_write)
    total = 5_000 + cache_read + cache_write
    assert total_input_tokens(usage, "anthropic") == total
    # Other providers already include the cache in prompt_tokens.
    assert total_input_tokens(SimpleNamespace(prompt_tokens=total, cache_read_tokens=cache_read), "openai") == total

    agent = _agent(200_000)
    agent._ctx_anchor = TokenAnchor()
    agent._last_request_estimate = 60_000
    agent._last_planner_prompt_tokens = None
    agent._run_efficiency = MagicMock()
    agent._is_sub_agent = False
    agent.model.provider = SimpleNamespace(provider_type="anthropic")
    agent.context_hub.metadata = SimpleNamespace(section_sizes={}, total_tokens=0)
    agent._publish_context_metadata_to_view = MagicMock()
    decision = SimpleNamespace(metrics=SimpleNamespace(token_usage=usage))
    agent._record_planner_token_metadata_from_decision(decision)
    assert agent._last_planner_prompt_tokens == total
    assert agent._ctx_anchor.measure(60_000) == total


def test_persisted_anchor_is_one_requests_actual_and_estimate():
    """A later request that never reports usage (stopped run) must not pair
    its estimate with the previous request's actual."""
    from app.services.context_compaction_service import ContextCompactionService

    agent = _agent(200_000)
    agent._ctx_anchor = TokenAnchor()
    agent._ctx_anchor_pair = None
    agent._last_planner_prompt_tokens = None
    agent._run_efficiency = MagicMock()
    agent._is_sub_agent = False
    agent.report_id = "r1"
    agent.model.provider = SimpleNamespace(provider_type="openai")
    agent.context_hub.metadata = SimpleNamespace(section_sizes={}, total_tokens=0)
    agent._publish_context_metadata_to_view = MagicMock()

    agent._last_request_estimate = 20_000  # request A
    agent._record_planner_token_metadata_from_decision(
        SimpleNamespace(metrics=SimpleNamespace(token_usage=SimpleNamespace(prompt_tokens=64_000)))
    )
    agent._last_request_estimate = 45_000  # request B: stopped, no usage

    class _S:
        async def __aenter__(self):
            return "session"
        async def __aexit__(self, *a):
            return False
    agent._session_maker = lambda: _S()
    calls = []

    async def _record(session, report_id, tokens, estimate):
        calls.append((tokens, estimate))
    from unittest.mock import patch
    with patch.object(ContextCompactionService, "record_prompt_anchor", side_effect=_record):
        asyncio.run(agent._persist_ctx_anchor())
    assert calls == [(64_000, 20_000)]
