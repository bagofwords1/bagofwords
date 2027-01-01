from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from app.dependencies import get_async_db, get_current_organization, release_request_db
from app.schemas.query_params import BoundedDatetime, ClampedLimit, PageNumber, PageOffset, TzOffsetMinutes
from app.services.console_service import ConsoleService
from app.models.user import User
from app.models.organization import Organization
from app.core.auth import current_user
from app.core.console_access import ConsoleScope, console_identity, console_scope
from app.core.decision_visibility import may_see_decision_detail
from app.core.permissions_decorator import requires_permission
from app.ee.license import require_enterprise
from app.schemas.console_schema import SimpleMetrics, MetricsQueryParams, MetricsComparison, TimeSeriesMetrics, TableUsageMetrics, TableJoinsHeatmap, ToolUsageMetrics, LLMUsageMetrics, CostMetrics, CostBreakdownPage
from app.schemas.dashboard_monitoring_schema import DashboardLineage, DashboardMonitoringPage, DashboardReach, DashboardSort, DashboardSourcesPage
from typing import Literal, Optional
from datetime import datetime
import logging
from app.schemas.console_schema import TopUsersMetrics, RecentNegativeFeedbackMetrics, TraceData, AgentExecutionSummariesResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["console"])
console_service = ConsoleService()

# Access to every endpoint below is decided by `console_scope` (see
# app/core/console_access.py): org admins get the org-wide view, agent managers
# get the same console narrowed to the agents they manage. Each handler clamps
# its agent filter through `scope` before touching the service, so a scoped
# caller can never read past their grants.

@router.get("/console/metrics", response_model=SimpleMetrics)
async def get_console_metrics(
    params: MetricsQueryParams = Depends(),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get console metrics with optional date filtering"""
    _result = await console_service.get_organization_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/comparison", response_model=MetricsComparison)
async def get_console_metrics_comparison(
    params: MetricsQueryParams = Depends(),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get console metrics with previous period comparison"""
    _result = await console_service.get_metrics_with_comparison(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/recent-widgets")
async def get_recent_widgets(
    offset: PageOffset = 0,
    limit: int = Query(10, ge=1, le=1000),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get recent widgets for the console with pagination"""
    _result = await console_service.get_recent_widgets(db, organization, current_user, offset, limit)
    await release_request_db(db)
    return _result

@router.get("/console/metrics/timeseries", response_model=TimeSeriesMetrics)
async def get_timeseries_metrics(
    params: MetricsQueryParams = Depends(),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get time-series metrics data for charts"""
    _result = await console_service.get_timeseries_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/table-usage", response_model=TableUsageMetrics)
async def get_table_usage(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get table usage statistics"""
    _result = await console_service.get_table_usage_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/table-joins-heatmap", response_model=TableJoinsHeatmap)
async def get_table_joins_heatmap(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get table joins heatmap data"""
    _result = await console_service.get_table_joins_heatmap(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/top-users", response_model=TopUsersMetrics)
async def get_top_users(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get top users by activity with trend analysis"""
    _result = await console_service.get_top_users_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/tool-usage", response_model=ToolUsageMetrics)
async def get_tool_usage(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get tool usage counts for key tools."""
    _result = await console_service.get_tool_usage_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/llm-usage", response_model=LLMUsageMetrics)
async def get_llm_usage(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get aggregated LLM token/cost usage per model."""
    _result = await console_service.get_llm_usage_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result

@router.get("/console/metrics/cost", response_model=CostMetrics)
@require_enterprise(feature="cost_dashboard")
async def get_cost_metrics(
    group_by: str = "model",
    granularity: Literal["day", "month", "auto"] = Query(
        "day", description="Bucket size of `timeseries` and of each item's `series` (UTC): day → YYYY-MM-DD, month → YYYY-MM, auto → day for ranges up to about four months, else month."
    ),
    item_series: bool = Query(
        False, description="Also return a dense per-period `series` on every breakdown item (e.g. monthly cost per model)."
    ),
    include_items: bool = Query(
        True, description="Set to false for totals and timeseries only; read rows from /console/metrics/cost/breakdown."
    ),
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get LLM cost/token spend broken down by a dimension (model, provider,
    user, data_source, group, scope) with a daily or monthly timeseries, and
    optionally a per-item series on the same periods."""
    _result = await console_service.get_cost_metrics(
        db, organization, scope.scoped_params(params),
        group_by=group_by, granularity=granularity, item_series=item_series,
        include_items=include_items,
    )
    await release_request_db(db)
    return _result

@router.get("/console/metrics/cost/breakdown", response_model=CostBreakdownPage)
@require_enterprise(feature="cost_dashboard")
async def get_cost_breakdown(
    group_by: Literal["model", "provider", "user", "data_source", "group", "scope"] = "user",
    granularity: Literal["day", "month", "auto"] = "day",
    item_series: bool = Query(
        False, description="Also return a dense per-period `series` on every item. Needs `limit` of at most 50."
    ),
    search: Optional[str] = Query(None, max_length=200, description="Case-insensitive match on the row's name (or a user's email)."),
    limit: Optional[int] = Query(None, ge=1, le=200, description="Page size. Omit to get every matching row, e.g. for an export."),
    offset: PageOffset = 0,
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """One page of LLM spend per user, group, model, etc., highest cost first."""
    if item_series and (limit is None or limit > 50):
        raise HTTPException(status_code=422, detail="item_series needs a limit of at most 50")
    _result = await console_service.get_cost_breakdown(
        db, organization, scope.scoped_params(params),
        group_by=group_by, granularity=granularity, item_series=item_series,
        search=search, limit=limit, offset=offset,
    )
    await release_request_db(db)
    return _result

@router.get("/console/metrics/recent-negative-feedback", response_model=RecentNegativeFeedbackMetrics)
async def get_recent_negative_feedback(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get recent negative feedback with completion context"""
    _result = await console_service.get_recent_negative_feedback_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result




@router.get("/console/trace/{report_id}/{completion_id}", response_model=TraceData)
async def get_trace_data(
    report_id: str,
    completion_id: str,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_identity)
):
    """Get detailed trace data for debugging"""
    await scope.assert_report_visible(db, report_id)
    _result = await console_service.get_trace_data(
        db, organization, report_id, completion_id, viewer_id=str(current_user.id))
    await release_request_db(db)
    return _result

@router.get("/console/agent_executions/summaries", response_model=AgentExecutionSummariesResponse)
async def get_agent_execution_summaries(
    params: MetricsQueryParams = Depends(),
    page: PageNumber = 1,
    page_size: int = Query(20, ge=1, le=1000),
    filter: Optional[str] = None,
    tool_name: Optional[str] = None,
    prompt_search: Optional[str] = None,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Agent execution summaries joined with completion, feedback, and tool stats."""
    _result = await console_service.get_agent_execution_summaries(
        db, organization, scope.scoped_params(params), page, page_size, filter, tool_name, prompt_search
    )
    await release_request_db(db)
    return _result

@router.get("/console/diagnosis/metrics")
async def get_diagnosis_dashboard_metrics(
    params: MetricsQueryParams = Depends(),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope)
):
    """Get dashboard metrics for diagnosis page."""
    _result = await console_service.get_diagnosis_dashboard_metrics(db, organization, scope.scoped_params(params))
    await release_request_db(db)
    return _result


# ---------------------------------------------------------------------------
# Diagnosis explorer — one query language over agent runs and their tool calls
# (see app/services/diagnosis and docs/design/diagnosis-explorer.md)
# ---------------------------------------------------------------------------
from fastapi import HTTPException, Query  # noqa: E402
from app.services.diagnosis.service import (  # noqa: E402
    BadQuery, BadRequest, RunQueryParams, diagnosis_service,
)


def _diag_params(
    q: str = "",
    start: Optional[BoundedDatetime] = None,
    end: Optional[BoundedDatetime] = None,
    tz: TzOffsetMinutes = 0,
    cursor: Optional[str] = None,
    limit: ClampedLimit = 25,
    sort: str = "created",
    dir: str = "desc",
    include: Optional[str] = None,
    organization: Organization = Depends(get_current_organization),
) -> RunQueryParams:
    # No range means "all time": from the org's creation day (the same floor
    # the other console endpoints use) to now.
    if start is None:
        start = ConsoleService.all_time_floor(organization)
    if end is None:
        end = datetime.utcnow()
    parts = {p.strip() for p in (include or "").split(",") if p.strip()}
    params = RunQueryParams(
        q=q or "", start=start, end=end, tz_offset_minutes=tz, cursor=cursor,
        limit=limit, sort=sort, sort_dir=dir,
    )
    if parts:
        params.include = parts
    return params


def _diag_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=getattr(exc, "detail", {"code": "bad_request", "message": str(exc)}))


@router.get("/console/diagnosis/runs")
async def diagnosis_runs(
    params: RunQueryParams = Depends(_diag_params),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope),
):
    """A page of agent runs for a query, plus the summary line, the histogram
    and the per-tool strip (``include=items`` on cursor pages skips those)."""
    try:
        params.folder_report_ids = scope.readable_folders
        params.decision_detail = await may_see_decision_detail(db, current_user, organization)
        params.viewer_id = str(current_user.id)
        _result = await diagnosis_service.run_query(db, str(organization.id), scope.data_source_ids, params)
    except (BadQuery, BadRequest) as exc:
        raise _diag_error(exc)
    await release_request_db(db)
    return _result


@router.get("/console/diagnosis/runs/tool_calls")
async def diagnosis_tool_calls(
    run_ids: str = Query(..., description="Comma-separated run ids (≤100)"),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope),
):
    """Tool calls for the runs on one page, keyed by run id. Runs outside the
    caller's scope are silently absent."""
    ids = [r.strip() for r in run_ids.split(",") if r.strip()]
    _result = await diagnosis_service.tool_calls(
        db, str(organization.id), scope.data_source_ids, ids, scope.readable_folders,
        decision_detail=await may_see_decision_detail(db, current_user, organization), viewer_id=str(current_user.id))
    await release_request_db(db)
    return _result


@router.get("/console/diagnosis/facets/{field_name}")
async def diagnosis_facets(
    field_name: str,
    prefix: str = "",
    params: RunQueryParams = Depends(_diag_params),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(console_scope),
):
    """Top values for a field within the time range and the rest of the query."""
    try:
        params.folder_report_ids = scope.readable_folders
        params.decision_detail = await may_see_decision_detail(db, current_user, organization)
        params.viewer_id = str(current_user.id)
        _result = await diagnosis_service.facets(db, str(organization.id), scope.data_source_ids, field_name, params, prefix)
    except (BadQuery, BadRequest) as exc:
        raise _diag_error(exc)
    await release_request_db(db)
    return _result


@router.get("/console/diagnosis/fields")
async def diagnosis_fields(
    current_user: User = Depends(current_user),
    scope: ConsoleScope = Depends(console_scope),
):
    """The field registry: powers the filter builder, suggestions and syntax help."""
    return diagnosis_service.fields()


@router.get("/console/dashboards", response_model=DashboardMonitoringPage)
@requires_permission("full_admin_access")
async def get_dashboards_overview(
    start_date: Optional[BoundedDatetime] = Query(None, description="First day (UTC) of the period; omit for all time."),
    end_date: Optional[BoundedDatetime] = Query(None, description="Last day (UTC) of the period, included."),
    data_source_ids: Optional[str] = Query(None, description="Comma-separated: only dashboards using any of these agents."),
    reach: DashboardReach = "all",
    search: Optional[str] = Query(None, max_length=200, description="Matches the title or the owner."),
    source: Optional[str] = Query(None, max_length=600, description="Only dashboards reading this table or file: a key of /console/dashboards/sources."),
    sort: DashboardSort = "views",
    limit: Optional[int] = Query(None, ge=1, le=200, description="Page size. Omit to get every matching row, e.g. for an export."),
    offset: PageOffset = 0,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """The organization's dashboards: how many were created, shared and made
    public, and how often each is viewed. Unlike the rest of the console this
    is for full admins only, not for agent managers: it names every
    dashboard, whichever agents it uses."""
    from app.services.dashboard_monitoring import dashboards_page

    _result = await dashboards_page(
        db, current_user, organization, start=start_date, end=end_date,
        agent_ids=_agent_ids(data_source_ids), reach=reach, search=search, sort=sort, limit=limit, offset=offset,
        source=source, with_sources=True,
    )
    await release_request_db(db)
    return _result


def _agent_ids(data_source_ids: Optional[str]) -> tuple[str, ...]:
    return tuple(i for i in (data_source_ids or "").split(",") if i)


@router.get("/console/dashboards/sources", response_model=DashboardSourcesPage)
@requires_permission("full_admin_access")
async def get_dashboards_sources(
    data_source_ids: Optional[str] = Query(None, description="Comma-separated: only dashboards using any of these agents."),
    search: Optional[str] = Query(None, max_length=200, description="Matches the table, file or connection name."),
    limit: int = Query(50, ge=1, le=200),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """The tables and files the organization's published dashboards read, most used first."""
    from app.services import dashboard_monitoring, dashboard_sources

    where = await dashboard_monitoring.listed_dashboards(db, current_user, organization, _agent_ids(data_source_ids))
    _result = await dashboard_sources.list_sources(db, where, search=search, limit=limit)
    await release_request_db(db)
    return _result


@router.get("/console/dashboards/{artifact_id}/sources", response_model=DashboardLineage)
@requires_permission("full_admin_access")
async def get_dashboard_sources(
    artifact_id: str,
    data_source_ids: Optional[str] = Query(None, description="Comma-separated: counts the other dashboards of these agents only."),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """What one published dashboard reads: each of its queries with the
    tables, columns and files behind it and the statements it ran at the last
    publish."""
    from sqlalchemy import select

    from app.models.artifact import Artifact
    from app.services import dashboard_monitoring, dashboard_sources

    listed = await dashboard_monitoring.listed_dashboards(db, current_user, organization)
    artifact = (await db.execute(select(Artifact).where(Artifact.id == artifact_id, *listed))).scalar_one_or_none()
    if artifact is None:
        raise HTTPException(status_code=404, detail="Dashboard not found")
    where = await dashboard_monitoring.listed_dashboards(db, current_user, organization, _agent_ids(data_source_ids))
    _result = await dashboard_sources.dashboard_sources(db, artifact, where)
    await release_request_db(db)
    return _result
