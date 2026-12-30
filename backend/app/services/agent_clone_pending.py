"""Instruction changes still waiting for approval, for an agent clone (copy).

A waiting change is a build that is neither live nor finished, holding a new
version of an instruction: an edit of a live one, or an instruction that was
never live. Each one the source shows in review gets a counterpart on the
clone, waiting too, in a build of its own: approving or rejecting it on one
agent leaves the other alone.

What counts as waiting, and who may see it, is what the review screen says
(review_hunks and the "N pending" badge's visibility filter), so changes that
were rejected, voided or already applied are not brought back.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sqlalchemy import insert, select, update

from app.models.build_content import BuildContent
from app.models.instruction import Instruction, instruction_data_source_association as ids_assoc
from app.models.instruction_build import InstructionBuild
from app.models.instruction_version import InstructionVersion


@dataclass
class Suggestion:
    instruction_id: str
    build: InstructionBuild
    version: InstructionVersion
    # What the change was written against; None for a brand-new instruction.
    base: Optional[InstructionVersion]


@dataclass
class Pending:
    suggestions: List[Suggestion] = field(default_factory=list)
    # Instructions of the source that have never been live.
    new: List[Instruction] = field(default_factory=list)
    # How many instructions have a change the cloner may not see.
    hidden: int = 0
    # The source's instructions, by id (what ``new`` is picked from).
    rows: Dict[str, Instruction] = field(default_factory=dict)

    def of(self, instruction_id: str) -> List[Suggestion]:
        return [s for s in self.suggestions if s.instruction_id == instruction_id]

    def set_live(self, live_ids: set) -> None:
        """Which proposed instructions are not live: known once the live ones
        were read under the lock."""
        proposed = {s.instruction_id for s in self.suggestions}
        self.new = [r for i, r in self.rows.items() if i in proposed and i not in live_ids]


async def load_pending(ctx, stale: Optional[Pending] = None) -> Pending:
    """The source's waiting changes the cloner may see, oldest first.

    Working out what is still open is the slow part of a clone (a word-level
    rebase per suggestion), so the caller reads this BEFORE it locks the main
    build, and again (``stale``: the first read) only when main moved in
    between."""
    from app.services.instruction_service import InstructionService

    db, org, isvc = ctx.db, ctx.organization, InstructionService()
    for build in {id(s.build): s.build for s in (stale.suggestions if stale else [])}.values():
        # Read again: the session would hand back the verdicts it already holds.
        db.expire(build)
    rows = {str(i.id): i for i in (await db.execute(
        select(Instruction)
        .join(ids_assoc, ids_assoc.c.instruction_id == Instruction.id)
        .where(ids_assoc.c.data_source_id == ctx.source_id, Instruction.organization_id == str(org.id),
               Instruction.deleted_at.is_(None))
        .order_by(Instruction.created_at, Instruction.id)
    )).scalars().all()}
    waiting = {str(i) for i in await isvc.get_pending_change_instruction_ids(
        db, org, ctx.user, candidate_ids=list(rows), verify=False)}
    visible = await isvc._visible_pending_instruction_ids(db, org, ctx.user, waiting)

    out = Pending(hidden=len(waiting - visible), rows=rows)
    for iid in (i for i in rows if i in visible):
        review = await isvc.review_hunks(db, iid, organization=org, current_user=ctx.user)
        for s in (review or {}).get("suggestions", []):
            build = await db.get(InstructionBuild, s["build_id"])
            base_id = await isvc._build_base_version_id(db, build, iid)
            out.suggestions.append(Suggestion(
                instruction_id=iid, build=build,
                version=await db.get(InstructionVersion, s["proposed_version_id"]),
                base=await db.get(InstructionVersion, str(base_id)) if base_id else None,
            ))
    out.suggestions.sort(key=lambda s: (s.build.created_at, s.build.build_number or 0))
    return out


def _boundary_map(old_text: str, new_text: str, spans: List[tuple]) -> tuple:
    """Where each token boundary of ``old_text`` falls among the tokens of
    ``new_text``, its copy with the mentions in ``spans`` rewritten: (start
    side, end side). A mention is one piece: a boundary inside one has no
    exact place on the copy, so a range that starts there opens at the
    mention's start and one that ends there closes at its end."""
    from bisect import bisect_left, bisect_right

    from app.services.text_hunks import _tokenize

    def offsets(text: str) -> List[int]:
        out = [0]
        for token in _tokenize(text):
            out.append(out[-1] + len(token))
        return out

    there = offsets(new_text)
    lo, hi = [], []
    for x in offsets(old_text):
        start = end = x + sum((d - c) - (b - a) for a, b, c, d in spans if b <= x)
        for a, b, c, d in spans:
            if a < x < b:
                start, end = c, d
        # Onto the copy's token boundaries, outwards.
        lo.append(max(bisect_right(there, start) - 1, 0))
        hi.append(min(bisect_left(there, end), len(there) - 1))
    return lo, hi


def _verdicts(ctx, s: Suggestion, new_id: str, base_text: str, text: str) -> List[dict]:
    """The hunks already accepted or rejected in a half-reviewed suggestion.
    A hunk's key is made from its text and place, so when an @mention of the
    source was rewritten the same hunk has another key on the copy, and the
    diff can even split or join hunks differently (always, when the change is
    to the mention itself). Same number of hunks: they are the same ones, in
    order. Otherwise a decision is carried over by place, a rewritten mention
    counting as one place: a hunk of the copy is decided when it sits where
    decided hunks of the source sat, and only there. One that also covers an
    undecided change stays open, so nothing is hidden from the reviewer."""
    from app.services.agent_clone_service import remapped_mention_spans
    from app.services.text_hunks import _legacy_oversized_key, compute_hunks

    mine = [r for r in s.build.rejected_hunks or [] if r.get("instruction_id") == s.instruction_id]
    # A __settled__ marker names the proposal it closed. One found here closed
    # an earlier proposal (the suggestion is still live): it means nothing now.
    mine = [r for r in mine if "proposed_version_id" not in r]
    if not mine:
        return []
    old_base, old_text = (s.base.text if s.base else "") or "", s.version.text or ""
    old, new = compute_hunks(old_base, old_text), compute_hunks(base_text, text)
    by_key = {r.get("key"): r for r in mine}
    legacy = _legacy_oversized_key(old_base, old_text)
    hunk_keys = {k for h in old for k in (h.key, h.unscoped_key)} | ({legacy} if legacy else set())
    # Decisions that aren't about a text hunk (a status or load-mode change).
    out = [{**r, "instruction_id": new_id} for r in mine if r.get("key") not in hunk_keys]
    if legacy and legacy in by_key:
        # The whole proposal was decided as one (documents too long to split).
        return out + [{**by_key[legacy], "instruction_id": new_id, "key": h.key} for h in new]
    if len(old) == len(new):
        # The same hunks, in the same order.
        return out + [{**r, "instruction_id": new_id, "key": b.key}
                      for a, b in zip(old, new) for r in [by_key.get(a.key) or by_key.get(a.unscoped_key)] if r]
    lo, hi = _boundary_map(old_base, base_text, remapped_mention_spans(old_base, ctx))
    spans = [(lo[h.base_lo], hi[h.base_hi], by_key.get(h.key) or by_key.get(h.unscoped_key)) for h in old]
    for h in new:
        # Ranges that overlap. An insertion is an empty range: it matches by
        # touching, give or take the space it may sit before or after.
        over = [r for a, b, r in spans
                if (a < h.base_hi and h.base_lo < b)
                or ((a == b or h.base_lo == h.base_hi) and a - 1 <= h.base_hi and h.base_lo <= b + 1)]
        if over and all(over):
            out.append({**over[0], "instruction_id": new_id, "key": h.key})
    return out


async def announced(db, organization_id: str, build_ids: List[str]) -> set:
    """The builds whose change has an item in the Review feed. A draft still
    being written has none, nor does a change its author could publish: their
    copies wait on the clone the same way, without being announced."""
    from app.models.review_item import ACTIVE_STATUSES, TYPE_INSTRUCTION_SUGGESTION, ReviewItem

    if not build_ids:
        return set()
    return {str(b) for b in (await db.execute(
        select(ReviewItem.build_id).where(
            ReviewItem.organization_id == organization_id, ReviewItem.type == TYPE_INSTRUCTION_SUGGESTION,
            ReviewItem.build_id.in_(build_ids), ReviewItem.status.in_(list(ACTIVE_STATUSES)),
            ReviewItem.deleted_at.is_(None))
    )).scalars().all()}


async def add_pending_builds(ctx, pending: Pending, base_build_id: Optional[str],
                             versions: Dict[str, InstructionVersion]) -> Dict[str, str]:
    """One waiting build on the clone per source build. ``versions`` maps each
    source version (proposals and baselines) to its copy. Returns source build
    id -> its counterpart."""
    from app.services.build_service import BuildService, _generate_build_title

    db, org_id, bs = ctx.db, str(ctx.organization.id), BuildService()
    by_build: Dict[str, List[Suggestion]] = {}
    for s in pending.suggestions:
        by_build.setdefault(str(s.build.id), []).append(s)
    new_ids = {str(i.id) for i in pending.new}
    created: Dict[str, str] = {}
    for group in by_build.values():
        src = group[0].build
        added = sum(s.instruction_id in new_ids for s in group)
        verdicts = []
        for s in group:
            base = versions[str(s.base.id)] if s.base else None
            verdicts += _verdicts(ctx, s, ctx.instruction_map[s.instruction_id],
                                  (base.text if base else "") or "", versions[str(s.version.id)].text or "")
        source = "ai" if src.source == "ai" else "user"
        build = InstructionBuild(
            id=str(uuid.uuid4()), build_number=await bs._get_next_build_number(db, org_id),
            # Never "draft": the next edit (or the same training session)
            # reuses an open draft, and would ride along with the clone's.
            # For the same reason it isn't tied to the source's agent run.
            status="pending_approval", source=source, is_main=False, base_build_id=base_build_id,
            organization_id=org_id, created_by_user_id=str(ctx.user.id), description=src.description,
            rejected_hunks=verdicts or None, added_count=added, modified_count=len(group) - added,
            title=_generate_build_title(source, added=added, modified=len(group) - added),
        )
        db.add(build)
        await db.flush()
        total = await bs._copy_contents_bulk(db, base_build_id, str(build.id), False) if base_build_id else 0
        for s in group:
            iid = ctx.instruction_map[s.instruction_id]
            change = {"instruction_version_id": str(versions[str(s.version.id)].id), "is_change": True,
                      "base_version_id": str(versions[str(s.base.id)].id) if s.base else None}
            if s.instruction_id in new_ids:
                await db.execute(insert(BuildContent), [{"build_id": str(build.id), "instruction_id": iid, **change}])
            else:
                await db.execute(update(BuildContent).where(
                    BuildContent.build_id == str(build.id), BuildContent.instruction_id == iid,
                ).values(**change).execution_options(synchronize_session=False))
        build.total_instructions = total + added
        created[str(src.id)] = str(build.id)
    await db.flush()
    return created


async def announce(db, organization_id: str, build_ids: List[str]) -> None:
    """Put the copied changes in the clone's Review feed, as on the source.
    After the clone committed: the feed's service commits on its own."""
    from app.services.review_producers import emit_instruction_suggestions_for_build

    for bid in build_ids:
        await emit_instruction_suggestions_for_build(db, organization_id, await db.get(InstructionBuild, bid))
    await db.commit()
