"""Per-family model notes appended to the planner's system prompt.

A few open-weight families have habits the general prompt does not correct
(gpt-oss narrates instead of acting; Gemma 4 adds up rows it can see). Each
such family gets a short note file here; every other model, Claude and
OpenAI's hosted models included, gets nothing, so their prompts are unchanged.

The family comes from ``app.ai.llm.sampling.model_family`` (one source of
truth with the sampling defaults), resolved on the model's capability id. The
block depends only on the model, so the system prompt stays byte-stable per
model: one cache lineage each. ``features.model_notes: false`` in bow-config
turns the notes off.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional

from app.ai.llm.sampling import model_family

_DIR = Path(__file__).parent
_NOTE_FILES = {
    "gpt-oss": "gpt_oss.md",
    "gemma-4": "gemma_4.md",
}


@lru_cache(maxsize=None)
def _read_note(filename: str) -> str:
    return (_DIR / filename).read_text(encoding="utf-8").strip()


def _enabled() -> bool:
    try:
        from app.settings.config import settings

        return bool(settings.bow_config.features.model_notes)
    except Exception:
        return True


def model_notes_for(model_id: Optional[str]) -> str:
    """The note text for this model's family, or "" when it has none."""
    filename = _NOTE_FILES.get(model_family(model_id) or "")
    if not filename or not _enabled():
        return ""
    return _read_note(filename)


def model_notes_block(model_id: Optional[str]) -> str:
    """``<model_notes>`` block to append to a system prompt, or ""."""
    notes = model_notes_for(model_id)
    return f"\n\n<model_notes>\n{notes}\n</model_notes>" if notes else ""
