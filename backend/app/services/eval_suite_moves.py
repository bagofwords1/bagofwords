"""Moving eval cases between suites — one rule set for every caller.

The HTTP route (``PATCH /api/tests/cases/{id}``) and the chat tools
(``edit_eval``, ``move_evals``) must agree on what a move may do. ``edit_eval``
used to set ``case.suite_id`` itself, so a training-mode chat could do what the
route refuses: move a case into or out of a project folder's suite, or into a
suite on a folder the caller cannot manage. Every move now goes through
``TestCaseService.update_case``, the same code the route calls, and the
authority check below is the route's ``_require_case_authority``.

Suites are homes, not scopes (see ``TestSuite.data_source_id``): moving a case
never changes which agents it targets, so authority stays a property of the
case. The destination adds its own rules, enforced inside ``update_case``: a
folder's suite keeps its cases, and a suite under an agent takes
``manage_evals`` on that agent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.eval_scope import can_edit_case, eval_agent_scope
from app.core.permission_resolver import resolve_permissions
from app.errors import AppError, reason_text
from app.models.eval import TestCase, TestSuite


@dataclass
class MoveOutcome:
    case_id: str
    ok: bool
    changed: bool = False
    case_name: Optional[str] = None
    reason: Optional[str] = None
    message: Optional[str] = None


@dataclass
class SuiteResolution:
    suite: Optional[TestSuite] = None
    reason: Optional[str] = None
    message: Optional[str] = None
    candidates: List[TestSuite] = field(default_factory=list)


def movable_suites_query(organization_id: str):
    """Suites a case can be filed into: the org's live, non-folder suites.

    Folder-owned suites hold folder routing cases and keep them (the route
    answers 409 for any move in or out), so they are never a destination.
    The same filter as ``TestSuiteService.list_suites``.
    """
    return (
        select(TestSuite)
        .where(TestSuite.organization_id == str(organization_id))
        .where(TestSuite.deleted_at.is_(None))
        .where(TestSuite.owner_folder_id.is_(None))
    )


async def resolve_target_suite(
    db, organization_id: str, suite_id: Optional[str] = None, suite_name: Optional[str] = None
) -> SuiteResolution:
    """Find the destination by id, or by name (case-insensitive, exact)."""
    if suite_id:
        suite = await db.scalar(
            select(TestSuite)
            .where(TestSuite.id == str(suite_id))
            .where(TestSuite.organization_id == str(organization_id))
            .where(TestSuite.deleted_at.is_(None))
        )
        if suite is None:
            return SuiteResolution(reason="suite_not_found", message=f"Suite {suite_id} not found in this organization.")
        if suite.owner_folder_id:
            return SuiteResolution(
                reason="folder_suite",
                message=f"Suite '{suite.name}' belongs to a project folder; folder suites keep their own cases.",
            )
        return SuiteResolution(suite=suite)

    name = (suite_name or "").strip()
    matches = list(
        (await db.execute(
            movable_suites_query(organization_id).where(func.lower(TestSuite.name) == name.lower())
        )).scalars().all()
    )
    if not matches:
        return SuiteResolution(reason="suite_not_found", message=f"No suite named '{name}'.")
    if len(matches) > 1:
        return SuiteResolution(
            reason="ambiguous_suite_name",
            message=f"{len(matches)} suites are named '{name}'; pass suite_id to choose one.",
            candidates=matches,
        )
    return SuiteResolution(suite=matches[0])


async def can_manage_case(db, user_id: str, organization_id: str, case: TestCase) -> bool:
    """``manage_evals`` on every agent the case targets; org-level when it
    targets none — the canonical rule in ``app.core.eval_scope``, which the
    routes resolve through too."""
    unscoped, agent_ids = await eval_agent_scope(db, str(user_id), str(organization_id))
    return can_edit_case(case, unscoped, agent_ids)


async def can_create_suite(db, user_id: str, organization_id: str, home_agent_id: Optional[str]) -> bool:
    """The ``POST /api/tests/suites`` rule: manage_evals on the home agent, or
    org-level for an org-wide suite (no home)."""
    resolved = await resolve_permissions(db, str(user_id), str(organization_id))
    if resolved.has_org_permission("manage_evals"):
        return True
    if not home_agent_id:
        return False
    return resolved.has_resource_permission("data_source", str(home_agent_id), "manage_evals")


def common_home_agent(cases: Sequence[TestCase]) -> Optional[str]:
    """The one agent every case targets alone, else None (org-wide).

    Same rule ``create_eval`` uses for a new case's drafts bucket: a case on
    exactly one agent belongs on that agent's shelf; anything spanning several
    agents (or none) has no single home.
    """
    homes = set()
    for case in cases:
        ds = [str(x) for x in (case.data_source_ids_json or [])]
        if len(ds) != 1:
            return None
        homes.add(ds[0])
    return homes.pop() if len(homes) == 1 else None


_HTTP_REASONS = {403: "permission_denied", 404: "not_found", 409: "folder_suite"}


async def move_case(db, organization, user, case: TestCase, target: TestSuite) -> MoveOutcome:
    """Move one case into ``target`` with the route's rules. Never raises for a
    refusal: the outcome says why, so a bulk move can report per case."""
    case_id = str(case.id)
    if str(case.suite_id) == str(target.id):
        return MoveOutcome(case_id=case_id, ok=True, changed=False, case_name=case.name)
    if not await can_manage_case(db, str(user.id), str(organization.id), case):
        return MoveOutcome(
            case_id=case_id, ok=False, case_name=case.name, reason="permission_denied",
            message="Missing manage_evals on an agent this case targets.",
        )
    from app.services.test_case_service import TestCaseService

    try:
        await TestCaseService().update_case(
            db, str(organization.id), user, case_id, None, None, None, None, suite_id=str(target.id),
        )
    except (HTTPException, AppError) as e:
        # No rollback: update_case refuses before it writes anything, and a
        # rollback would expire every object the calling agent run holds.
        return MoveOutcome(
            case_id=case_id, ok=False, case_name=case.name,
            reason=_HTTP_REASONS.get(e.status_code, "refused"), message=reason_text(e),
        )
    return MoveOutcome(case_id=case_id, ok=True, changed=True, case_name=case.name)


async def load_cases(db, organization_id: str, case_ids: Sequence[str]) -> dict:
    """Live cases in this organization, keyed by id. Missing ids are absent."""
    rows = (await db.execute(
        select(TestCase)
        .join(TestSuite, TestSuite.id == TestCase.suite_id)
        .where(TestCase.id.in_([str(c) for c in case_ids]))
        .where(TestCase.deleted_at.is_(None))
        .where(TestSuite.organization_id == str(organization_id))
    )).scalars().all()
    return {str(c.id): c for c in rows}
