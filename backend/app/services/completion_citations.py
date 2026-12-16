"""The ``citations`` of completions returned by the completions API.

An answer keeps its ``{{cite:…}}`` / ``{{show:…}}`` markers as written (the
web report turns them into chips itself, frontend/composables/useCitations.ts).
Beside the text, each assistant completion lists the sources those markers
name (app.ai.citations.resolve_citations), so an API caller can render them
without re-implementing the lookup.

A turn asked with ``prompt.citations = false`` is plain prose: the planner is
not told about markers. Should one appear anyway (an earlier turn's answer in
the history has some), its text is returned without them and nothing is
listed.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy import select

from app.ai.citations import report_citation_index, resolve_citations, strip_citations

logger = logging.getLogger(__name__)

ASSISTANT_ROLE = "system"


def _block_texts(completion) -> list[str]:
    return [b.content or "" for b in (completion.completion_blocks or []) if getattr(b, "content", None)]


def citations_disabled(prompt: dict | None) -> bool:
    """The request turned citations off (``prompt.citations = false``)."""
    return isinstance(prompt, dict) and prompt.get("citations") is False


async def _head_prompts(db, parent_ids: Iterable[str]) -> dict[str, dict | None]:
    from app.models.completion import Completion

    ids = sorted({str(p) for p in parent_ids if p})
    if not ids:
        return {}
    rows = (await db.execute(select(Completion.id, Completion.prompt).where(Completion.id.in_(ids)))).all()
    return {str(row[0]): row[1] for row in rows}


async def attach_citations(db, completions: list) -> None:
    """Fill ``citations`` on every assistant completion in ``completions``
    (``CompletionV2Schema``, in place): the sources its markers name, or []
    when it names none. One lookup per report, and none at all when no
    answer holds a marker. Never raises: on a lookup failure the field is []
    and the text is returned as written."""
    from app.schemas.completion_v2_schema import CitationSchema

    assistant = [c for c in completions or [] if getattr(c, "role", None) == ASSISTANT_ROLE]
    for c in assistant:
        c.citations = []
    marked = [c for c in assistant if any("{{" in t for t in _block_texts(c))]
    if not marked:
        return
    try:
        prompts = await _head_prompts(db, (c.parent_id for c in marked))
    except Exception:
        logger.warning("citations: head prompt lookup failed", exc_info=True)
        return
    indexes: dict[str, dict] = {}
    for c in marked:
        if citations_disabled(prompts.get(str(c.parent_id))):
            for b in c.completion_blocks or []:
                if b.content and "{{" in b.content:
                    b.content = strip_citations(b.content)
            continue
        report_id = str(c.report_id)
        try:
            if report_id not in indexes:
                indexes[report_id] = await report_citation_index(db, report_id)
            c.citations = [CitationSchema(**entry) for entry in resolve_citations(_block_texts(c), **indexes[report_id])]
        except Exception:
            logger.warning("citations: lookup failed for completion %s", c.id, exc_info=True)
            c.citations = []


async def completion_citations(db, completion_id: str) -> list[dict]:
    """The citations of one stored assistant completion, from its blocks as
    saved: the payload of the ``completion.citations`` stream event. [] when
    it cites nothing or its request turned citations off."""
    from app.models.completion import Completion
    from app.models.completion_block import CompletionBlock

    row = (await db.execute(
        select(Completion.report_id, Completion.parent_id).where(Completion.id == str(completion_id))
    )).first()
    if row is None:
        return []
    report_id, parent_id = row
    rows = (await db.execute(
        select(CompletionBlock.content)
        .where(CompletionBlock.completion_id == str(completion_id))
        .order_by(CompletionBlock.block_index)
    )).all()
    texts = [r[0] for r in rows if r[0]]
    if not any("{{" in t for t in texts):
        return []
    if citations_disabled((await _head_prompts(db, [parent_id])).get(str(parent_id))):
        return []
    return resolve_citations(texts, **(await report_citation_index(db, report_id)))
