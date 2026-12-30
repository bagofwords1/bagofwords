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

    def of(self, instruction_id: str) -> List[Suggestion]:
        return [s for s in self.suggestions if s.instruction_id == instruction_id]


async def load_pending(ctx, live_ids: set) -> Pending:
    """The source's waiting changes the cloner may see, oldest first."""
    from app.services.instruction_service import InstructionService

    db, org, isvc = ctx.db, ctx.organization, InstructionService()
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

    out = Pending(hidden=len(waiting - visible))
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
    proposed = {s.instruction_id for s in out.suggestions}
    out.new = [r for i, r in rows.items() if i in proposed and i not in live_ids]
    return out


def _verdicts(s: Suggestion, new_id: str, base_text: str, text: str) -> List[dict]:
    """The hunks already accepted or rejected in a half-reviewed suggestion.
    A hunk's key is made from its text, so when an @mention of the source was
    rewritten the same hunk has another key on the copy: match by position."""
    from app.services.text_hunks import compute_hunks

    mine = [r for r in s.build.rejected_hunks or [] if r.get("instruction_id") == s.instruction_id]
    if not mine:
        return []
    old = compute_hunks((s.base.text if s.base else "") or "", s.version.text or "")
    new = compute_hunks(base_text, text)
    keys: Dict[str, str] = {}
    if len(old) == len(new):
        for a, b in zip(old, new):
            keys[a.key] = keys[a.unscoped_key] = b.key
    # A __settled__ marker names the proposal it closed. One found here closed
    # an earlier proposal (the suggestion is still live): it means nothing now.
    return [{**r, "instruction_id": new_id, "key": keys.get(r.get("key"), r.get("key"))}
            for r in mine if "proposed_version_id" not in r]


async def add_pending_builds(ctx, pending: Pending, base_build_id: Optional[str],
                             versions: Dict[str, InstructionVersion]) -> List[str]:
    """One waiting build on the clone per source build. ``versions`` maps each
    source version (proposals and baselines) to its copy."""
    from app.services.build_service import BuildService, _generate_build_title

    db, org_id, bs = ctx.db, str(ctx.organization.id), BuildService()
    by_build: Dict[str, List[Suggestion]] = {}
    for s in pending.suggestions:
        by_build.setdefault(str(s.build.id), []).append(s)
    new_ids = {str(i.id) for i in pending.new}
    created = []
    for group in by_build.values():
        src = group[0].build
        added = sum(s.instruction_id in new_ids for s in group)
        verdicts = []
        for s in group:
            base = versions[str(s.base.id)] if s.base else None
            verdicts += _verdicts(s, ctx.instruction_map[s.instruction_id],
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
        created.append(str(build.id))
    await db.flush()
    return created


async def announce(db, organization_id: str, build_ids: List[str]) -> None:
    """Put the copied changes in the clone's Review feed, as a submit does.
    After the clone committed: the feed's service commits on its own."""
    from app.services.review_producers import emit_instruction_suggestions_for_build

    for bid in build_ids:
        await emit_instruction_suggestions_for_build(db, organization_id, await db.get(InstructionBuild, bid))
    await db.commit()
