"""Where a watch's query comes from, and running it as the watch's owner.

A watch keeps its own copy of the code. The copy is taken from a result or a
saved query the person can open, and it always runs with that person's own
credentials and row-level security, never the ones the original ran with.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, List, Optional

import pandas as pd
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.organization import Organization
from app.models.query import Query
from app.models.user import User

logger = logging.getLogger(__name__)

_LOAD_STEP = re.compile(r"\bload_step\s*\(")


@dataclass
class WatchedQuery:
    title: str
    code: str
    parameters: list = field(default_factory=list)
    applied_params: Optional[dict] = None
    data_source_ids: List[str] = field(default_factory=list)
    source_step_id: Optional[str] = None
    source_report_id: Optional[str] = None
    source_entity_id: Optional[str] = None


class CheckError(Exception):
    """A check that could not be made. `code` is what the watch shows."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


async def load_source(db: AsyncSession, source: Any, user: User, organization: Organization) -> WatchedQuery:
    """The query behind a WatchSource (a result, a saved query or one of the
    person's own watches), with the same read gate as opening it."""
    if source.step_id:
        q = await _from_step(db, source.step_id, user, organization)
    elif source.entity_id:
        q = await _from_entity(db, source.entity_id, user, organization)
    else:
        q = await _from_watch(db, source.watch_id, user, organization)
    from app.services.step_files import reads_files
    if not (q.code or "").strip():
        raise AppError.forbidden(ErrorCode.WATCH_QUERY_WITHHELD, "You cannot watch this result: its query is not shared with you")
    if reads_files(q.code):
        raise AppError.bad_request(ErrorCode.WATCH_QUERY_FILES, "This result reads an uploaded file, which does not change by itself")
    if _LOAD_STEP.search(q.code):
        raise AppError.bad_request(ErrorCode.WATCH_QUERY_STEPS, "This result is built from other results in the conversation")
    await usable_sources(db, organization, user, q.data_source_ids)
    return q


async def _from_step(db, step_id, user, organization) -> WatchedQuery:
    from app.models.step import Step
    from app.services.entity_service import EntityService
    from app.services.step_service import StepService

    # get_step_authorized raises 404 for a step of another organization or a
    # conversation this person cannot open, and empties the code it withholds.
    schema = await StepService().get_step_authorized(db, str(step_id), user, organization)
    query_id, title = (await db.execute(select(Step.query_id, Step.title).where(Step.id == str(step_id)))).one()
    query = await db.get(Query, query_id) if query_id else None
    return WatchedQuery(
        title=(query.title if query is not None and query.title else title) or "",
        code=schema.code or "",
        parameters=list(getattr(query, "parameters", None) or []),
        applied_params=dict(schema.applied_params or {}) or None,
        data_source_ids=await EntityService().step_report_data_source_ids(db, str(step_id), organization),
        source_step_id=str(step_id),
        source_report_id=str(query.report_id) if query is not None and query.report_id else None,
    )


async def _from_entity(db, entity_id, user, organization) -> WatchedQuery:
    from app.services.entity_service import EntityService

    entity = await EntityService().get_entity(db, str(entity_id), organization, user)
    if entity is None or getattr(entity, "deleted_at", None) is not None:
        raise HTTPException(status_code=404, detail="Entity not found")
    if getattr(entity, "protected_read", None):
        raise AppError.forbidden(ErrorCode.WATCH_QUERY_WITHHELD, "This saved query cannot be watched")
    return WatchedQuery(
        title=entity.title or "", code=entity.code or "",
        parameters=list(getattr(entity, "parameters", None) or []),
        data_source_ids=[str(d.id) for d in (entity.data_sources or [])],
        source_entity_id=str(entity.id),
    )


async def _from_watch(db, watch_id, user, organization) -> WatchedQuery:
    from app.models.watch import Watch

    w = (await db.execute(select(Watch).where(
        Watch.id == str(watch_id), Watch.user_id == str(user.id),
        Watch.organization_id == str(organization.id), Watch.deleted_at.is_(None),
    ))).scalar_one_or_none()
    if w is None:
        raise AppError.not_found(ErrorCode.WATCH_NOT_FOUND, "Watch not found")
    return copy_of(w)


def copy_of(w: Any) -> WatchedQuery:
    return WatchedQuery(
        title=w.title, code=w.code, parameters=list(w.parameters or []), applied_params=w.applied_params,
        data_source_ids=list(w.data_source_ids or []), source_step_id=w.source_step_id,
        source_report_id=w.source_report_id, source_entity_id=w.source_entity_id,
    )


async def usable_sources(db: AsyncSession, organization: Organization, user: User, ids: List[str]) -> list:
    """The agents the query reads, or a refusal when this person cannot use all of them."""
    from app.ai.tools.implementations.agent_focus_common import accessible_agents

    wanted = [str(i) for i in (ids or [])]
    if not wanted:
        return []
    usable = {str(a.id): a for a in await accessible_agents(db, organization, user)}
    if any(i not in usable for i in wanted):
        raise AppError.forbidden(ErrorCode.WATCH_NO_ACCESS, "You do not have access to the data this watch reads")
    return [usable[i] for i in wanted]


async def run_query(db: AsyncSession, q: Any, user: User, organization: Organization) -> pd.DataFrame:
    """The query's rows right now, as `user`. Raises CheckError.

    `q` is a WatchedQuery or a watch row."""
    from app.ai.code_execution.query_params import ParamError
    from app.schemas.param_schema import parse_param_specs
    from app.services.exec_context import ExecContext
    from app.services.step_service import StepService

    try:
        sources = await usable_sources(db, organization, user, q.data_source_ids)
    except AppError as e:
        raise CheckError("access_lost", "The owner no longer has access to the data this watch reads.") from e
    steps = StepService()
    specs = parse_param_specs(q.parameters)
    step = SimpleNamespace(id=None, code=q.code, query_id=None, query=None, source_files=None,
                           applied_params=None, title=q.title)
    try:
        params = await steps._resolve_step_params(
            db, step, q.applied_params, user, str(organization.id), specs=specs)
        frame = await steps._execute_step_code(
            db, step,
            ExecContext(organization, credential_user=user, loadables_user=user, data_sources=sources),
            params=params, param_specs=specs, return_raw_df=True,
        )
    except ParamError as e:
        raise CheckError("query_failed", str(e)) from e
    except Exception as e:
        logger.info("watch query failed: %s", e)
        code = "timeout" if "timeout" in type(e).__name__.lower() else "query_failed"
        raise CheckError(code, str(e)[:1000]) from e
    if not isinstance(frame, pd.DataFrame):
        raise CheckError("query_failed", "The query did not return a table.")
    return frame
