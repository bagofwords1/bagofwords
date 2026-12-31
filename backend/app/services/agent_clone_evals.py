"""Evals for an agent clone: copy or leave out, never share.

A case that targets the source gets a copy that targets the clone instead, with
the same checks and status (a draft stays a draft). Never shared: a case on two
agents runs against both at once, and only people who manage both see it. A
case that also targets other agents keeps them, and is left out when the cloner
may not manage evals there: they can't see that case, so it is only counted.
Not copied: agent-less cases (they already run against the clone), cases in a
suite a folder owns (they are the folder's), and runs with their results.

Copies are filed on the clone's shelf, in suites of its own. They never join
the source's suite: running a suite takes authority over every case in it, so
a clone that is "only me" would lock everyone else out. A copied suite is named
"<suite> (<clone>)", as an imported agent's is: YAML import, apply and export
find a suite by its name alone. It is not put in the folders the original is
shown in, which would show an "only me" agent's evals there.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Dict

from sqlalchemy import select

from app.core.eval_scope import _targets_agent, _targets_no_agent, can_edit_case, eval_agent_scope
from app.models.eval import DEFAULT_DRAFTS_SUITE_NAME, TestCase, TestSuite

# Where the original came from: conversations with the source.
_NOT_COPIED = ("source_completion_id", "source_agent_execution_id", "source_feedback_id")


def _remap_prompt(prompt: Any, ctx) -> Any:
    from app.services.agent_clone_service import remap_entity_ids, remap_mention_text, remap_mentions

    if not isinstance(prompt, dict):
        return prompt
    out = {**prompt, "mentions": remap_mentions(prompt["mentions"], ctx)} if prompt.get("mentions") else dict(prompt)
    for key in ("content", "text"):
        if isinstance(prompt.get(key), str):
            out[key] = remap_entity_ids(remap_mention_text(prompt[key], ctx, prompt.get("mentions")), ctx)
    return out


def _rename_keys(code: str, keys: Dict[str, str], escape=str) -> str:
    """A check on generated code that names a client of the source
    (`ds_clients["Sales:warehouse"]`) names the clone's. A whole quoted key, or
    a qualified one that starts the text; a bare name only where it is a key."""
    for old, new in keys.items():
        before = r"""(?:^|["'])""" if ":" in old else r"""ds_clients(?:\\?\[|\.get\()["']"""
        code = re.sub(rf"""({before}){re.escape(old)}(?=["']|$)""", lambda m: m.group(1) + escape(new), code)
    return code


def _remap_checks(value: Any, ctx, mentions: Any, keys: Dict[str, str]) -> Any:
    """Ids of copied saved queries anywhere in the checks, mentions of the
    source in what the judge is asked, and its clients in what the code holds."""
    from app.services.agent_clone_service import remap_entity_ids, remap_mention_text

    if isinstance(value, list):
        return [_remap_checks(v, ctx, mentions, keys) for v in value]
    if not isinstance(value, dict):
        return remap_entity_ids(value, ctx) if isinstance(value, str) else value
    out = {k: _remap_checks(v, ctx, mentions, keys) for k, v in value.items()}
    if value.get("type") == "judge" and isinstance(out.get("prompt"), str):
        out["prompt"] = remap_mention_text(out["prompt"], ctx, mentions)
    target, matcher = value.get("target"), out.get("matcher")
    if isinstance(target, dict) and isinstance(matcher, dict):
        # "judge": the older shape of the judge check.
        if target.get("category") == "judge" and isinstance(matcher.get("value"), str):
            out["matcher"] = {**matcher, "value": remap_mention_text(matcher["value"], ctx, mentions)}
        elif target.get("field") == "code":
            out["matcher"] = {k: _rename_keys(v, keys, re.escape if k == "pattern" else str)
                              if k in ("value", "pattern") and isinstance(v, str) else v for k, v in matcher.items()}
    return out


def _suite_name(name: str, clone_name: str, taken: set) -> str:
    # Every agent's Drafts is found by exactly this name.
    if name == DEFAULT_DRAFTS_SUITE_NAME:
        return name
    out, n = f"{name} ({clone_name})", 2
    while out in taken:
        out, n = f"{name} ({clone_name} {n})", n + 1
    taken.add(out)
    return out


async def clone_evals(ctx) -> None:
    from app.services.agent_clone_entities import client_key_map
    from app.services.agent_clone_service import copy_columns

    part = ctx.part("evals")
    suite_map: Dict[str, str] = {}
    if ctx.opts.evals == "copy":
        db, org_id = ctx.db, str(ctx.organization.id)
        rows = (await db.execute(
            select(TestCase, TestSuite)
            .join(TestSuite, TestSuite.id == TestCase.suite_id)
            .where(TestSuite.organization_id == org_id, TestSuite.deleted_at.is_(None),
                   TestSuite.owner_folder_id.is_(None), TestCase.deleted_at.is_(None),
                   _targets_agent(TestCase.data_source_ids_json, ctx.source_id))
            .order_by(TestCase.created_at, TestCase.id)
        )).all()
        unscoped, mine = await eval_agent_scope(db, str(ctx.user.id), org_id)
        # Deleted ones too: YAML import finds those as well.
        taken = set((await db.execute(
            select(TestSuite.name).where(TestSuite.organization_id == org_id))).scalars().all())
        keys = await client_key_map(ctx) if rows else {}
        drafts = None
        copies = []
        for case, suite in rows:
            if not can_edit_case(case, unscoped, mine):
                ctx.skip("evals", "", None, "other_agent_unmanaged")
                continue
            new_suite = suite_map.get(str(suite.id))
            is_drafts = suite.name == DEFAULT_DRAFTS_SUITE_NAME
            # The agent's Drafts and the org's become one Drafts on the clone.
            if new_suite is None and is_drafts:
                new_suite = drafts
            if new_suite is None:
                new_suite = str(uuid.uuid4())
                db.add(TestSuite(id=new_suite, **copy_columns(
                    suite, data_source_id=ctx.clone_id, name=_suite_name(suite.name, ctx.clone.name, taken))))
                drafts = new_suite if is_drafts else drafts
            suite_map[str(suite.id)] = new_suite
            copies.append(TestCase(id=str(uuid.uuid4()), **copy_columns(
                case, skip=_NOT_COPIED, suite_id=new_suite,
                prompt_json=_remap_prompt(case.prompt_json, ctx),
                additional_turns_json=[
                    {**t, "prompt": _remap_prompt(t.get("prompt"), ctx)} if isinstance(t, dict) else t
                    for t in case.additional_turns_json
                ] if case.additional_turns_json else case.additional_turns_json,
                expectations_json=_remap_checks(
                    case.expectations_json, ctx, (case.prompt_json or {}).get("mentions"), keys),
                data_source_ids_json=[ctx.clone_id if str(a) == ctx.source_id else a
                                      for a in case.data_source_ids_json],
            )))
        await db.flush()  # suites before the cases in them
        db.add_all(copies)
        await db.flush()
        part.copied = len(copies)
    await _follow_suites(ctx, suite_map)


async def _follow_suites(ctx, suite_map: Dict[str, str]) -> None:
    """Self-learning can be narrowed to some suites: the clone's names the
    copies of those. An original stays when nothing replaces it (no suites
    would mean all of them), or when it also holds agent-less cases, which run
    against the clone too."""
    # The clone's are the same, but unset ones are expired there after the flush.
    settings = ctx.source.automation_settings
    chosen = [str(s) for s in settings.get("suite_ids") or []] if isinstance(settings, dict) else []
    if not any(s in suite_map for s in chosen):
        return
    still_apply = {str(s) for s in (await ctx.db.execute(
        select(TestCase.suite_id).where(TestCase.suite_id.in_(chosen), TestCase.deleted_at.is_(None),
                                        _targets_no_agent(TestCase.data_source_ids_json))
    )).scalars().all()}
    kept = [new for s in chosen for new in (
        ([s] if s not in suite_map or s in still_apply else []) + ([suite_map[s]] if s in suite_map else []))]
    ctx.clone.automation_settings = {**settings, "suite_ids": list(dict.fromkeys(kept))}
    await ctx.db.flush()
