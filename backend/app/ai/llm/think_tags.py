"""Separate ``<think>`` reasoning that leaks into an OpenAI-compatible text stream.

Reasoning models served behind OpenAI-compatible endpoints (vLLM, SGLang,
gateways) are expected to return their reasoning in ``reasoning_content`` /
``reasoning`` and only the answer in ``content``. That split is done by the
server's reasoning parser, and it slips: a chat template that opens
``<think>`` inside the prompt leaves the model's reasoning ending in a bare
``</think>`` with no opening tag, and some servers return whole
``<think>...</think>`` blocks as content. Either way the user saw the model's
planning, tag included, as the answer.

``ThinkTagSplitter`` splits streamed content into visible text and reasoning.
Tags may arrive split across chunks (``</th`` + ``ink>``), so a trailing
fragment that could still become a tag is held until the next chunk.

A bare ``</think>`` only says what came before it once it arrives, so
``StreamTextRouter`` holds the opening of the content for a bounded number of
characters (``think_hold_chars``) and streams normally after that. A leak is
caught when its ``</think>`` falls inside that window; text already shown is
never taken back.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

OPEN_TAG = "<think>"
CLOSE_TAG = "</think>"

# Segment kinds returned by ThinkTagSplitter.feed / flush.
TEXT = "text"            # visible text
REASONING = "reasoning"  # text inside an explicit <think>...</think> block
THINK_END = "think_end"  # an explicit block just closed
LEAK_END = "leak_end"    # a </think> with no opening tag: the text before it was reasoning

Segment = Tuple[str, str]

# How much of a response's opening content is held while a bare ``</think>``
# could still turn it into reasoning. Small by default: most models never
# write the tag, and every held character delays the first visible one.
HOLD_CHARS = 400
# Families whose chat template opens ``<think>`` inside the prompt, so a
# server-side reasoning parser that slips leaves the whole reasoning in the
# content, ending in a bare ``</think>`` (a 3.2k-character leak was seen live
# on Nemotron 3.5 Super). They get a longer window.
THINK_TEMPLATE_HOLD_CHARS = 4000
_THINK_TEMPLATE_FAMILIES = re.compile(r"nemotron|qwen|deepseek|glm|minimax")
# Families whose reasoning format has no ``<think>`` tag at all (gpt-oss
# reasons in harmony channels, Gemma 4 in its own thought channel; Claude and
# OpenAI's GPT models never put reasoning in the content). A bare ``</think>``
# from them is not a leak, so their answer streams from the first character.
_NO_THINK_TAG_FAMILIES = re.compile(r"^(?:gpt-oss|gemma[-_ ]?4(?![\d.])|claude|gpt-[45])")


def think_hold_chars(model_id: Optional[str]) -> int:
    """The hold window for a model (its capability id, any gateway namespace)."""
    key = (model_id or "").strip().lower().rsplit("/", 1)[-1]
    if _THINK_TEMPLATE_FAMILIES.search(key):
        return THINK_TEMPLATE_HOLD_CHARS
    if _NO_THINK_TAG_FAMILIES.search(key):
        return 0
    return HOLD_CHARS


def _partial_tag_suffix(text: str, tags: Tuple[str, ...]) -> int:
    """Length of the longest end of ``text`` that is a proper prefix of a tag."""
    best = 0
    for tag in tags:
        for k in range(min(len(tag) - 1, len(text)), 0, -1):
            if text.endswith(tag[:k]):
                best = max(best, k)
                break
    return best


class ThinkTagSplitter:
    """Stateful splitter for one response's content stream."""

    def __init__(self) -> None:
        self._inside = False
        self._pending = ""

    def feed(self, text: str) -> List[Segment]:
        buf = self._pending + (text or "")
        self._pending = ""
        out: List[Segment] = []
        while buf:
            if self._inside:
                i = buf.find(CLOSE_TAG)
                if i >= 0:
                    out.append((REASONING, buf[:i]))
                    out.append((THINK_END, ""))
                    self._inside = False
                    buf = buf[i + len(CLOSE_TAG):]
                    continue
                keep = _partial_tag_suffix(buf, (CLOSE_TAG,))
                out.append((REASONING, buf[: len(buf) - keep]))
                self._pending = buf[len(buf) - keep:]
                break
            i_open, i_close = buf.find(OPEN_TAG), buf.find(CLOSE_TAG)
            if i_open >= 0 and (i_close < 0 or i_open < i_close):
                out.append((TEXT, buf[:i_open]))
                self._inside = True
                buf = buf[i_open + len(OPEN_TAG):]
                continue
            if i_close >= 0:
                out.append((TEXT, buf[:i_close]))
                out.append((LEAK_END, ""))
                buf = buf[i_close + len(CLOSE_TAG):]
                continue
            keep = _partial_tag_suffix(buf, (OPEN_TAG, CLOSE_TAG))
            out.append((TEXT, buf[: len(buf) - keep]))
            self._pending = buf[len(buf) - keep:]
            break
        return [(kind, s) for kind, s in out if s or kind in (THINK_END, LEAK_END)]

    def flush(self) -> List[Segment]:
        """What is still held at the end of the stream (never a whole tag)."""
        rest, self._pending = self._pending, ""
        if not rest:
            return []
        return [(REASONING if self._inside else TEXT, rest)]


class StreamTextRouter:
    """Turn one response's reasoning-field and content deltas into events.

    * Reasoning-field text and explicit ``<think>`` blocks become reasoning
      events.
    * The first ``hold_chars`` characters of visible text are held: a bare
      ``</think>`` arriving while they are held turns them into reasoning (the
      leak), with or without a reasoning field. Past the window, a tool call,
      the end of an explicit block or the end of the stream, held text is
      released as the answer and later text streams as it comes. A bare
      ``</think>`` after that is dropped; released text stays the answer.

    The ``*_events`` methods return the events to emit, in order.
    """

    def __init__(self, hold_chars: int = HOLD_CHARS) -> None:
        self._splitter = ThinkTagSplitter()
        self._hold_chars = max(0, int(hold_chars))
        self._held = ""
        self._released = False
        self._active = False
        self._reasoning_text = ""

    # ── reasoning ────────────────────────────────────────────────────────
    def _reason(self, text: str) -> list:
        from app.ai.llm.types import ReasoningDeltaEvent, ReasoningStartEvent

        if not text:
            return []
        out = []
        if not self._active:
            out.append(ReasoningStartEvent())
            self._active = True
        self._reasoning_text += text
        out.append(ReasoningDeltaEvent(text=text))
        return out

    def _close_reasoning(self) -> list:
        from app.ai.llm.types import ReasoningCompleteEvent

        if not self._active:
            return []
        self._active = False
        text, self._reasoning_text = self._reasoning_text, ""
        return [ReasoningCompleteEvent(text=text)]

    def _visible(self, text: str) -> list:
        from app.ai.llm.types import TextDeltaEvent

        if not text:
            return []
        if not self._released:
            self._held += text
            if len(self._held) < self._hold_chars:
                return []
            # Past the window a leak is no longer plausible: this is the answer.
            return self.release_events()
        return self._close_reasoning() + [TextDeltaEvent(text=text)]

    def release_events(self) -> list:
        """Held text is the answer after all (window passed, a tool call follows,
        an explicit block closed, or the stream ended)."""
        from app.ai.llm.types import TextDeltaEvent

        self._released = True
        held, self._held = self._held, ""
        out = self._close_reasoning()
        if held:
            out.append(TextDeltaEvent(text=held))
        return out

    # ── public feed ──────────────────────────────────────────────────────
    def reasoning_events(self, text: str) -> list:
        return self._reason(text)

    def content_events(self, text: str) -> list:
        return self._segments(self._splitter.feed(text))

    def tool_call_events(self) -> list:
        """Called before the first event of a tool call."""
        return self.release_events()

    def finish_events(self) -> list:
        out = self._segments(self._splitter.flush())
        return out + self.release_events()

    def _segments(self, segments: List[Segment]) -> list:
        out: list = []
        for kind, text in segments:
            if kind == REASONING:
                out += self._reason(text)
            elif kind == THINK_END:
                out += self.release_events()
            elif kind == LEAK_END:
                # Only text still held can be the leak; once text has been
                # shown as the answer, a later bare tag is just dropped.
                if not self._released:
                    held, self._held = self._held, ""
                    out += self._reason(held)
                    self._released = True
            else:
                out += self._visible(text)
        return out
