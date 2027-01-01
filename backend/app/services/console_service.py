from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, Integer, case, or_, not_, and_
from app.models.organization import Organization
from app.models.user import User
from app.models.completion import Completion
from app.models.report import Report
from app.models.step import Step
from app.models.widget import Widget
from app.models.completion_feedback import CompletionFeedback
from app.models.judge import RunJudgeCheck
from app.services.diagnosis.compiler import live_problem
from app.models.table_stats import TableStats
from app.schemas.console_schema import (
    SimpleMetrics, MetricsQueryParams, MetricsComparison, 
    TimeSeriesMetrics, ActivityMetrics, PerformanceMetrics,
    TimeSeriesPoint, TimeSeriesPointFloat, DateRange,
    TableUsageData, TableUsageMetrics, TableJoinsHeatmap, TableJoinData,
    TopUserData, TopUsersMetrics, RecentNegativeFeedbackData, RecentNegativeFeedbackMetrics,
    TraceData, TraceCompletionData, TraceStepData, TraceFeedbackData,
    AgentExecutionSummaryItem, AgentExecutionSummariesResponse,
    LLMUsageMetrics, LLMUsageItem,
)
from typing import Optional, Dict, List
from datetime import datetime, timedelta, timezone
from app.settings.logging_config import get_logger
from app.ai.llm.reasoning import OPENAI_WIRE_PROVIDER_TYPES
from app.utils.llm_provider_types import OPENAI_COMPATIBLE_PROVIDER_TYPES
from collections import Counter, defaultdict
import json
import re
from app.models.membership import Membership
from app.models.tool_execution import ToolExecution
from app.models.completion_block import CompletionBlock
from app.schemas.agent_execution_trace_schema import (
    AgentExecutionTraceResponse,
    TimingBreakdownSchema,
    IterationTimingSchema,
    ConversationTraceResponse,
    ConversationTurnSchema,
    RunModelUsageSchema,
)
from app.schemas.agent_execution_schema import AgentExecutionSchema
from app.schemas.completion_v2_schema import CompletionBlockV2Schema
from app.serializers.completion_v2 import serialize_block_v2
from app.models.agent_execution import AgentExecution
from app.models.context_snapshot import ContextSnapshot
from app.models.plan_decision import PlanDecision
from sqlalchemy.orm import aliased
from app.schemas.console_schema import ToolUsageMetrics, ToolUsageItem
from app.ai.llm import pricing
from app.models.llm_usage_record import LLMUsageRecord
from app.models.llm_model import LLMModel
from app.services.diagnosis.rollup import PRIMARY_SCOPES
from app.models.usage_policy import UsageEvent
from app.models.instruction_build import InstructionBuild
from app.services.folder_monitoring import agent_links, detail_condition, reports_in_scope, visible_runs
from app.models.data_source import DataSource
from app.models.group import Group
from app.models.group_membership import GroupMembership
from app.schemas.console_schema import CostMetrics, CostBreakdownItem, CostBreakdownPage, CostTimeSeriesPoint

logger = get_logger(__name__)

# "All time" starts on the organization's creation day; this floor only applies
# to a legacy org row with no created_at at all.
ALL_TIME_FALLBACK_FLOOR = datetime(2020, 1, 1)

# LLM usage scopes that are NOT part of answering a user's turn. These are
# background / observability calls recorded against the report for cost
# accounting — LLM-judge grading, follow-up & title generation, context
# compaction, and eval/classifier helpers. Rolling them into a turn's token
# count makes a trivial question look enormous: the judge alone re-sends the
# full context to grade the answer, so a one-line question can report 200k+
# "tokens". The conversation roll-up counts only the turn's own work — the
# planner loop plus the tool calls it makes (create_data / create_artifact /
# edit_artifact / …). Namespaced families are matched by prefix so new
# sub-scopes (e.g. a new judge.* dimension) are excluded automatically; flat
# names are matched exactly.
_NON_TURN_USAGE_SCOPE_PREFIXES = (
    "judge.",
    "report.",
    "suggest_eval.",
    "suggest_instructions.",
)
_NON_TURN_USAGE_SCOPES = (
    "tool_call_judge",
    "webhook_classifier",
    # Agent check-ins: planner/judge are priced on their own check-in card.
    "checkin_planner",
    "checkin_judge",
)


def _turn_usage_scope_clause():
    """SQLAlchemy predicate keeping only user-turn LLM usage (planner + tool
    calls), excluding the background/observability scopes above. ``scope`` is
    NOT NULL on llm_usage_records, so no NULL handling is needed."""
    is_non_turn = or_(
        LLMUsageRecord.scope.in_(_NON_TURN_USAGE_SCOPES),
        *[LLMUsageRecord.scope.like(f"{prefix}%") for prefix in _NON_TURN_USAGE_SCOPE_PREFIXES],
    )
    return not_(is_non_turn)


def _cache_beside_prompt(provider_type: Optional[str], model_id: Optional[str] = None) -> bool:
    """Whether a row's cache reads/writes are reported beside prompt_tokens
    (Anthropic Messages, Bedrock Converse) and so must be added to its total,
    rather than already counted inside it (OpenAI wire format, which a Claude
    model behind a custom gateway also uses).

    Delegates to app.ai.llm.pricing so token accounting here, cost accounting
    in LLMUsageRecorderService and the run rollup follow one rule.
    """
    return not pricing.cache_inside_prompt_tokens(provider_type, model_id)


def _input_tokens(provider_type: Optional[str], model_id: Optional[str], prompt, cache_read, cache_write) -> int:
    """Input tokens with cache reads and writes included, for any provider."""
    total = int(prompt or 0)
    if _cache_beside_prompt(provider_type, model_id):
        total += int(cache_read or 0) + int(cache_write or 0)
    return total


def _run_models(rows, baseline_names: Dict[str, str]) -> List[RunModelUsageSchema]:
    """A run's usage records grouped by model, largest token share first.

    The router stamps routed=True on every call of an Auto-routed run, the
    ones after an escalation back to the baseline included, and stores the
    baseline as an LLMModel id. A model counts as routed only for calls that
    actually ran instead of the baseline; ``baseline_names`` maps those ids to
    model ids for display."""
    by_model: Dict[tuple, RunModelUsageSchema] = {}
    for r in rows:
        m = by_model.setdefault(
            (r.model_id, r.provider_type),
            RunModelUsageSchema(model_id=r.model_id, provider=r.provider_type),
        )
        m.calls += 1
        m.input_tokens += _input_tokens(r.provider_type, r.model_id, r.prompt_tokens,
                                        r.cache_read_tokens, r.cache_creation_tokens)
        m.output_tokens += int(r.completion_tokens or 0)
        m.cache_read_tokens += int(r.cache_read_tokens or 0)
        m.cost_usd += float(r.total_cost_usd or 0)
        if r.routed and r.baseline_model_id and str(r.baseline_model_id) != str(r.llm_model_id):
            m.routed = True
            m.baseline_model_id = m.baseline_model_id or baseline_names.get(str(r.baseline_model_id))
    return sorted(by_model.values(), key=lambda m: m.input_tokens + m.output_tokens, reverse=True)


def _add_step_input_tokens(blocks: List[CompletionBlockV2Schema], provider_type: Optional[str],
                           model_id: Optional[str]) -> None:
    """Set plan_decision.metrics_json.token_usage.input_tokens on each block:
    the planner call's whole prompt, cache included. The raw prompt_tokens
    leaves cache out for Anthropic and keeps it in for OpenAI-format
    providers, so it is not comparable across runs. Left unset when the
    planner's provider is unknown rather than guessed: the caller passes None
    when the run's planner calls follow different cache conventions, since a
    decision cannot be tied to the call that produced it."""
    if not provider_type:
        return
    for b in blocks:
        pd = b.plan_decision
        metrics = pd.metrics_json if pd and isinstance(pd.metrics_json, dict) else None
        usage = metrics.get("token_usage") if metrics else None
        if not isinstance(usage, dict) or usage.get("prompt_tokens") is None:
            continue
        input_tokens = _input_tokens(provider_type, model_id, usage.get("prompt_tokens"),
                                     usage.get("cache_read_tokens"), usage.get("cache_creation_tokens"))
        pd.metrics_json = {**metrics, "token_usage": {**usage, "input_tokens": input_tokens}}


def _row_total_tokens_expr():
    """SQLAlchemy per-row token total that doesn't double-count cache, for use
    inside func.sum(). The SQL form of _cache_beside_prompt: cache is already
    inside prompt_tokens for the OpenAI wire format (openai and custom always;
    azure unless it serves a Claude or Gemini deployment) and reported beside
    it everywhere else. Rows that record no cache tokens make the branch a no-op."""
    model = func.lower(func.coalesce(LLMUsageRecord.model_id, ""))
    non_openai_model = or_(*(model.like(f"%{tag}%") for tag in ("claude", "anthropic", "gemini", "bison", "gecko")))
    cache_inside = or_(
        LLMUsageRecord.provider_type.in_(OPENAI_WIRE_PROVIDER_TYPES),
        and_(LLMUsageRecord.provider_type == "azure", not_(non_openai_model)),
    )
    return (
        LLMUsageRecord.prompt_tokens
        + LLMUsageRecord.completion_tokens
        + case(
            (cache_inside, 0),
            else_=LLMUsageRecord.cache_read_tokens + LLMUsageRecord.cache_creation_tokens,
        )
    )


# Cost console bucket sizes, and a safety cap on points per series (the daily
# view has always stopped near 400 days; month buckets never get close).
COST_GRANULARITIES = ("day", "month")
COST_SERIES_MAX_POINTS = 400
# granularity=auto: longest range (in days) still shown per day.
COST_AUTO_DAILY_MAX_DAYS = 120
COST_DIMENSIONS = ("model", "provider", "user", "data_source", "group", "scope")
# Breakdown keys for spend that belongs to no row of the chosen dimension.
COST_UNATTRIBUTED = "__unattributed__"  # no user / report recorded on the call
COST_NO_GROUP = "__no_group__"          # known user who is in no group


from app.models.completion import sees_rewound_completions


async def mark_failed_outcomes(db, block_schemas) -> None:
    """Show a call whose result says it failed as failed, in the trace only.

    A call that returned an error body is recorded with status 'success'
    (status says only whether the call itself failed) and its outcome
    'error'. The trace marks it failed. Only outcomes recorded as the call
    finished ('live'): old calls keep the mark they always had, whatever the
    backfill found. The stored row and the chat view are unchanged.
    """
    ids = [str(b.tool_execution.id) for b in block_schemas
           if getattr(b, "tool_execution", None) is not None and b.tool_execution.status == "success"]
    if not ids:
        return
    failed = set(str(i) for i in (await db.execute(
        select(ToolExecution.id).where(
            ToolExecution.id.in_(ids),
            ToolExecution.outcome == "error",
            ToolExecution.outcome_source == "live",
        )
    )).scalars().all())
    for b in block_schemas:
        te = getattr(b, "tool_execution", None)
        if te is not None and str(te.id) in failed:
            te.status = "error"
            te.success = False
            if getattr(b, "status", None) == "completed":
                b.status = "error"


def _percent(good, total) -> Optional[float]:
    return float(good) / float(total) * 100 if total else None


# The console reports on runs that really happened: messages, feedback, judge
# scores and traces of turns a user later rewound still count and still open.
@sees_rewound_completions
class ConsoleService:

    def _parse_data_source_ids(self, data_source_ids: Optional[str]) -> List[str]:
        """Parse comma-separated data source IDs string into a list."""
        if not data_source_ids:
            return []
        return [ds_id.strip() for ds_id in data_source_ids.split(',') if ds_id.strip()]

    def _scope_ids(self, params: MetricsQueryParams):
        """The caller's security scope from `params` (None = org-wide), naming
        the caller so their own conversations stay visible to them."""
        if params.scope_data_source_ids is None:
            return None
        from app.services.folder_monitoring import ScopeIds
        return ScopeIds(self._parse_data_source_ids(params.scope_data_source_ids),
                        owner_id=getattr(params, "_owner_id", None))

    def _parse_user_ids(self, user_ids: Optional[str]) -> List[str]:
        """Parse comma-separated user IDs string into a list."""
        if not user_ids:
            return []
        return [u_id.strip() for u_id in user_ids.split(',') if u_id.strip()]

    def _reports_of_data_sources(self, data_source_ids: List[str], scope_ids: Optional[List[str]] = None,
                                 enforce_scope: bool = True):
        """Subquery of the report ids a request may read, or None for "no filter".

        Two different rules, deliberately:

        * the caller's agent filter is ANY-of — "runs involving Marketing"
          naturally includes a report that also used Support;
        * the caller's security scope is ALL-of — a report is only readable when
          every run in it reached only agents in scope (see
          folder_monitoring.reports_in_scope). This covers Auto reports too:
          each run records the agents it was given, so an Auto run whose user
          could only reach managed agents is attributable to their manager.

        A scoped caller's filter defaults to all of their agents
        (ConsoleScope.resolve_ids); that narrows nothing the scope doesn't, and
        applying it as ANY-of would drop an Auto run that never queried an
        agent, so it is skipped. A narrower filter also matches the agents a run
        was given — for scoped callers only, whose every visible run is confined
        to their agents; org-wide it would file each Auto run under every agent
        its user could reach.

        ``scope_ids`` None means org-wide, where only the filter applies.
        ``enforce_scope=False``: the caller applies the scope per run instead
        (``_visible_runs``) and only wants the filter here.
        """
        if scope_ids is not None and data_source_ids and set(data_source_ids) >= set(scope_ids):
            data_source_ids = []
        selected = None
        if data_source_ids:
            assoc = agent_links(include_exposure=scope_ids is not None)
            selected = select(assoc.c.report_id).where(assoc.c.data_source_id.in_(data_source_ids))
        if scope_ids is None or not enforce_scope:
            return selected
        q = select(Report.id).where(Report.id.in_(reports_in_scope(scope_ids)))
        return q.where(Report.id.in_(selected)) if selected is not None else q

    def _reports_in_scope(self, params: MetricsQueryParams, run_level: bool = False):
        """``_reports_of_data_sources`` for a request's params.

        ``run_level=True`` leaves the security scope out of the report filter:
        the caller lists individual runs and applies ``_visible_runs`` instead,
        which can show the in-scope start of a report whose later turns
        reached an agent the caller doesn't manage.
        """
        selected = self._reports_of_data_sources(
            self._parse_data_source_ids(params.data_source_ids),
            self._scope_ids(params),
            enforce_scope=not run_level,
        )
        readable = getattr(params, "_folder_report_ids", [])
        if readable is None:
            return selected
        reports = select(Report.id).where(detail_condition(Report.id, readable))
        return reports.where(Report.id.in_(selected)) if selected is not None else reports

    def _visible_runs(self, params: MetricsQueryParams):
        """Runs the caller's security scope admits (None = org-wide); see
        folder_monitoring.visible_runs."""
        if params.scope_data_source_ids is None:
            return None
        return visible_runs(self._scope_ids(params))


    def _to_utc_naive(self, dt: Optional[datetime]) -> Optional[datetime]:
        """Convert aware datetimes to UTC and strip tzinfo; leave naive as-is.

        This ensures compatibility with TIMESTAMP WITHOUT TIME ZONE columns
        in PostgreSQL and works with SQLite as well.
        """
        if dt is None:
            return None
        # If dt is timezone-aware, convert to UTC and remove tzinfo
        if dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None:
            return dt.astimezone(timezone.utc).replace(tzinfo=None)
        # Treat naive datetime as UTC-naive
        return dt

    @staticmethod
    def all_time_floor(organization: Organization) -> datetime:
        """The start of "all time" for an organization: the day it was created.
        Nothing in an org predates the org, so this bounds every query without
        a `min(created_at)` round trip, and keeps the day-by-day zero-fill in
        the timeseries endpoints proportional to the org's age."""
        created = getattr(organization, "created_at", None)
        if created is None:
            created = ALL_TIME_FALLBACK_FLOOR
        return created.replace(hour=0, minute=0, second=0, microsecond=0)

    def _normalize_date_range(
        self,
        start_date: Optional[datetime],
        end_date: Optional[datetime],
        organization: Organization,
    ) -> tuple[datetime, datetime]:
        """Normalize a date range to whole days (UTC-naive).

        A missing end is "now". A missing start is "all time" — the org's
        creation day — because that is what every console page sends for its
        "All time" period. (This used to default to the last 30 days, so "All
        time" silently showed a month.)
        """

        # Normalize timezone to UTC-naive if provided
        if end_date:
            end_date = self._to_utc_naive(end_date)
        if start_date:
            start_date = self._to_utc_naive(start_date)

        if not end_date:
            end_date = datetime.utcnow()
        if not start_date:
            start_date = self.all_time_floor(organization)

        # Ensure end_date includes the full day (set to end of day)
        end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)

        # Ensure start_date starts from beginning of day
        start_date = start_date.replace(hour=0, minute=0, second=0, microsecond=0)

        return start_date, end_date
    
    async def get_organization_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams
    ) -> SimpleMetrics:
        """Get organization metrics with optional date filtering"""

        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)

        # Base filters
        report_filter = Report.organization_id == organization.id

        # Build data source filter subquery if needed
        ds_filter_subquery = self._reports_in_scope(params)

        # Count total messages (completions)
        messages_query = select(func.count(Completion.id)).join(Report).where(
            report_filter,
            Completion.created_at >= start_date,
            Completion.created_at <= end_date
        )
        if ds_filter_subquery is not None:
            messages_query = messages_query.where(Report.id.in_(ds_filter_subquery))

        messages_result = await db.execute(messages_query)
        total_messages = messages_result.scalar() or 0

        # Count total queries (steps)
        queries_query = (
            select(func.count(Step.id))
            .join(Widget).join(Report)
            .where(
                report_filter,
                Step.created_at >= start_date,
                Step.created_at <= end_date
            )
        )
        if ds_filter_subquery is not None:
            queries_query = queries_query.where(Report.id.in_(ds_filter_subquery))

        queries_result = await db.execute(queries_query)
        total_queries = queries_result.scalar() or 0

        # Count total feedbacks
        feedbacks_query = (
            select(func.count(CompletionFeedback.id))
            .join(Completion, CompletionFeedback.completion_id == Completion.id)
            .join(Report, Completion.report_id == Report.id)
            .where(
                report_filter,
                CompletionFeedback.created_at >= start_date,
                CompletionFeedback.created_at <= end_date
            )
        )
        if ds_filter_subquery is not None:
            feedbacks_query = feedbacks_query.where(Report.id.in_(ds_filter_subquery))

        feedbacks_result = await db.execute(feedbacks_query)
        total_feedbacks = feedbacks_result.scalar() or 0

        # Count active users
        users_query = select(func.count(func.distinct(Report.user_id))).where(
            report_filter,
            Report.created_at >= start_date,
            Report.created_at <= end_date
        )
        if ds_filter_subquery is not None:
            users_query = users_query.where(Report.id.in_(ds_filter_subquery))

        users_result = await db.execute(users_query)
        active_users = users_result.scalar() or 0

        # Averages of the judge's 1-5 scores. Each is over the answers that have
        # that score: the current judge gives an answer one overall score, the
        # earlier one also scored instructions and context.
        judge_metrics_query = (
            select(
                func.avg(Completion.instructions_effectiveness).label('avg_instructions_effectiveness'),
                func.avg(Completion.context_effectiveness).label('avg_context_effectiveness'),
                func.avg(Completion.response_score).label('avg_response_score')
            )
            .join(Report)
            .where(
                report_filter,
                Completion.created_at >= start_date,
                Completion.created_at <= end_date,
            )
        )
        if ds_filter_subquery is not None:
            judge_metrics_query = judge_metrics_query.where(Report.id.in_(ds_filter_subquery))

        judge_result = await db.execute(judge_metrics_query)
        judge_data = judge_result.first()
        judged = self._judged_rates([
            report_filter, AgentExecution.created_at >= start_date, AgentExecution.created_at <= end_date,
            *([Report.id.in_(ds_filter_subquery)] if ds_filter_subquery is not None else []),
        ])
        completed, followed = [(await db.execute(q)).one() for q in judged]

        return SimpleMetrics(
            total_messages=total_messages,
            total_queries=total_queries,
            total_feedbacks=total_feedbacks,
            active_users=active_users,
            accuracy=f"{float(judge_data.avg_response_score or 0.0) * 20:.1f}%",
            instructions_coverage="90%",  # Placeholder for instruction template coverage
            instructions_effectiveness=float(judge_data.avg_instructions_effectiveness or 0.0) * 20,
            context_effectiveness=float(judge_data.avg_context_effectiveness or 0.0) * 20,
            response_quality=float(judge_data.avg_response_score or 0.0) * 20,
            task_completed=_percent(completed.good, completed.total),
            followed_instructions=_percent(followed.good, followed.total),
        )

    @staticmethod
    def _judged_rates(where, *extra):
        """(answers that did everything asked, answers that followed what
        applied), each as a good/total query over judged runs. ``extra``:
        columns to group by. Sub-agent and eval runs are not answers to a user."""
        runs = [*where, AgentExecution.is_eval_run.is_(False), AgentExecution.parent_agent_execution_id.is_(None)]
        completed = (
            select(*extra, func.count(AgentExecution.id).label('total'),
                   func.coalesce(func.sum(case((AgentExecution.outcome == 'answered', 1), else_=0)), 0).label('good'))
            .join(Report, Report.id == AgentExecution.report_id)
            .where(*runs, AgentExecution.outcome_source == 'judge')
        )
        followed = (
            select(*extra, func.count(RunJudgeCheck.id).label('total'),
                   func.coalesce(func.sum(case((live_problem(), 0), else_=1)), 0).label('good'))
            .select_from(AgentExecution)
            .join(Report, Report.id == AgentExecution.report_id)
            .join(RunJudgeCheck, RunJudgeCheck.agent_execution_id == AgentExecution.id)
            .where(*runs, RunJudgeCheck.check_key == 'followed_instructions', RunJudgeCheck.answer != 'none_apply')
        )
        return tuple(q.group_by(*extra) if extra else q for q in (completed, followed))

    async def get_metrics_with_comparison(
        self, 
        db: AsyncSession, 
        organization: Organization, 
        params: MetricsQueryParams
    ) -> MetricsComparison:
        """Get metrics with previous period comparison"""
        
        # No start means "all time" (see _normalize_date_range). There is no
        # period before all time to compare against, so `changes` is empty and
        # the cards show plain totals instead of a made-up trend.
        all_time = params.start_date is None
        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)

        # Calculate period length and previous period dates
        period_length = end_date - start_date
        prev_end_date = start_date
        prev_start_date = start_date - period_length
        
        # Get current and previous period metrics (preserve data_source_ids filter)
        current_params = params.model_copy(update={"start_date": start_date, "end_date": end_date})
        prev_params = params.model_copy(update={"start_date": prev_start_date, "end_date": prev_end_date})

        current_metrics = await self.get_organization_metrics(db, organization, current_params)
        previous_metrics = await self.get_organization_metrics(db, organization, prev_params)
        
        # Calculate changes
        changes = {} if all_time else self._calculate_changes(current_metrics, previous_metrics)
        
        return MetricsComparison(
            current=current_metrics,
            previous=previous_metrics,
            changes=changes,
            period_days=period_length.days
        )

    def _calculate_changes(self, current: SimpleMetrics, previous: SimpleMetrics) -> Dict[str, Dict[str, float]]:
        """Calculate percentage and absolute changes between periods"""
        
        changes = {}
        numeric_fields = ["total_messages", "total_queries", "total_feedbacks", "active_users", 
                         "instructions_effectiveness", "context_effectiveness", "response_quality",
                         "task_completed", "followed_instructions"]
        
        for field in numeric_fields:
            current_val = getattr(current, field)
            previous_val = getattr(previous, field)
            if current_val is None or previous_val is None:
                continue  # nothing was judged in one of the periods: no trend to show

            absolute_change = current_val - previous_val
            percentage_change = (absolute_change / previous_val * 100) if previous_val > 0 else 0
            
            changes[field] = {
                "absolute": round(absolute_change, 2),
                "percentage": round(percentage_change, 1)
            }
        
        return changes

    async def get_recent_widgets(
        self, 
        db: AsyncSession, 
        organization: Organization, 
        current_user: User, 
        offset: int = 0, 
        limit: int = 10
    ) -> Dict:
        """Get recent widgets - keeping existing implementation for now"""
        # Your existing implementation here
        pass

    async def get_timeseries_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams
    ) -> TimeSeriesMetrics:
        """Get time-series metrics data for charts"""

        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)

        # Build data source filter subquery if needed
        ds_filter_subquery = self._reports_in_scope(params)

        # Generate daily intervals
        intervals = []
        current = start_date.replace(hour=0, minute=0, second=0, microsecond=0)
        while current <= end_date:
            next_day = current + timedelta(days=1)
            intervals.append((current, next_day))
            current = next_day

        # --- Aggregate the whole range in 3 grouped queries (was 7 per day).
        # Bucket by calendar day with a portable `date()` expression (works on
        # both Postgres and SQLite) instead of looping day-by-day.
        def _day_key(dt):
            return dt.strftime('%Y-%m-%d')

        # 1) Completions: messages/total + judge averages, each over the rows
        #    that have that score.
        comp_day = func.date(Completion.created_at)
        comp_query = (
            select(
                comp_day.label('day'),
                func.count(Completion.id).label('messages'),
                func.avg(Completion.instructions_effectiveness).label('avg_ie'),
                func.avg(Completion.context_effectiveness).label('avg_ce'),
                func.avg(Completion.response_score).label('avg_rs'),
            )
            .join(Report)
            .where(
                Report.organization_id == organization.id,
                Completion.created_at >= start_date,
                Completion.created_at <= end_date,
            )
            .group_by(comp_day)
        )
        if ds_filter_subquery is not None:
            comp_query = comp_query.where(Report.id.in_(ds_filter_subquery))
        comp_by_day = {}
        for row in (await db.execute(comp_query)).all():
            comp_by_day[str(row.day)] = row

        # 2) Queries (steps) per day
        step_day = func.date(Step.created_at)
        step_query = (
            select(step_day.label('day'), func.count(Step.id).label('queries'))
            .join(Widget).join(Report)
            .where(
                Report.organization_id == organization.id,
                Step.created_at >= start_date,
                Step.created_at <= end_date,
            )
            .group_by(step_day)
        )
        if ds_filter_subquery is not None:
            step_query = step_query.where(Report.id.in_(ds_filter_subquery))
        steps_by_day = {str(r.day): (r.queries or 0) for r in (await db.execute(step_query)).all()}

        # 3) Feedback totals + positive per day
        fb_day = func.date(CompletionFeedback.created_at)
        fb_query = (
            select(
                fb_day.label('day'),
                func.count(CompletionFeedback.id).label('total'),
                func.sum(case((CompletionFeedback.direction > 0, 1), else_=0)).label('positive'),
            )
            .join(Completion, CompletionFeedback.completion_id == Completion.id)
            .join(Report, Completion.report_id == Report.id)
            .where(
                Report.organization_id == organization.id,
                CompletionFeedback.created_at >= start_date,
                CompletionFeedback.created_at <= end_date,
            )
            .group_by(fb_day)
        )
        if ds_filter_subquery is not None:
            fb_query = fb_query.where(Report.id.in_(ds_filter_subquery))
        fb_by_day = {}
        for r in (await db.execute(fb_query)).all():
            fb_by_day[str(r.day)] = (r.total or 0, r.positive or 0)

        # 4) Judged answers: did they do what was asked, and follow what applied.
        run_day = func.date(AgentExecution.created_at)
        run_where = [Report.organization_id == organization.id,
                     *([Report.id.in_(ds_filter_subquery)] if ds_filter_subquery is not None else [])]
        in_range = [*run_where, AgentExecution.created_at >= start_date, AgentExecution.created_at <= end_date]
        completed_points, followed_points = [
            sorted((TimeSeriesPointFloat(date=str(r.day), value=_percent(r.good, r.total))
                    for r in (await db.execute(q)).all() if r.total), key=lambda point: point.date)
            for q in self._judged_rates(in_range, run_day.label('day'))]
        changed = (await db.execute(
            select(func.min(AgentExecution.created_at)).join(Report, Report.id == AgentExecution.report_id)
            .where(*run_where, AgentExecution.judge_version.isnot(None)))).scalar()
        earlier = changed is not None and start_date <= changed <= end_date and (await db.execute(
            select(AgentExecution.id).join(Report, Report.id == AgentExecution.report_id)
            .where(*run_where, AgentExecution.created_at < changed, AgentExecution.created_at >= start_date,
                   AgentExecution.judge_response_score.isnot(None), AgentExecution.judge_version.is_(None))
            .limit(1))).scalar() is not None

        # Build the dense day series (unchanged output shape + smoothing).
        messages_data = []
        queries_data = []
        accuracy_data = []
        coverage_data = []
        instructions_effectiveness_data = []
        context_effectiveness_data = []
        response_quality_data = []
        feedback_data = []

        # For smoothing - keep track of last non-zero values
        last_instructions_effectiveness = 0.0
        last_context_effectiveness = 0.0
        last_response_quality = 0.0

        for interval_start, interval_end in intervals:
            day_key = _day_key(interval_start)
            comp_row = comp_by_day.get(day_key)
            messages_count = (comp_row.messages if comp_row else 0) or 0
            queries_count = steps_by_day.get(day_key, 0)

            total_feedbacks, positive_feedbacks = fb_by_day.get(day_key, (0, 0))
            positive_rate = (positive_feedbacks / total_feedbacks * 100) if total_feedbacks > 0 else 0

            # Apply smoothing logic and convert to 1-100 scale
            current_instructions_effectiveness = float((comp_row.avg_ie if comp_row else 0.0) or 0.0) * 20
            current_context_effectiveness = float((comp_row.avg_ce if comp_row else 0.0) or 0.0) * 20
            current_response_quality = float((comp_row.avg_rs if comp_row else 0.0) or 0.0) * 20
            
            # For smoothing: if no queries (scores are 0), keep last non-zero value
            if current_instructions_effectiveness > 0:
                last_instructions_effectiveness = current_instructions_effectiveness
            elif last_instructions_effectiveness > 0:
                current_instructions_effectiveness = last_instructions_effectiveness
                
            if current_context_effectiveness > 0:
                last_context_effectiveness = current_context_effectiveness
            elif last_context_effectiveness > 0:
                current_context_effectiveness = last_context_effectiveness
                
            if current_response_quality > 0:
                last_response_quality = current_response_quality
            elif last_response_quality > 0:
                current_response_quality = last_response_quality
            
            # Show all days with activity (messages or queries)
            has_activity = messages_count > 0 or queries_count > 0
            
            if has_activity:
                date_str = interval_start.strftime('%Y-%m-%d')
                
                # Create TimeSeriesPoint objects
                messages_data.append(TimeSeriesPoint(date=date_str, value=messages_count))
                queries_data.append(TimeSeriesPoint(date=date_str, value=queries_count))
                
                # Create TimeSeriesPointFloat objects for percentages
                accuracy_data.append(TimeSeriesPointFloat(date=date_str, value=current_response_quality))
                coverage_data.append(TimeSeriesPointFloat(date=date_str, value=90.0))  # Placeholder for instruction coverage
                instructions_effectiveness_data.append(TimeSeriesPointFloat(date=date_str, value=current_instructions_effectiveness))
                context_effectiveness_data.append(TimeSeriesPointFloat(date=date_str, value=current_context_effectiveness))
                response_quality_data.append(TimeSeriesPointFloat(date=date_str, value=current_response_quality))
                feedback_data.append(TimeSeriesPointFloat(date=date_str, value=positive_rate))
        
        return TimeSeriesMetrics(
            date_range=DateRange(
                start=start_date.isoformat(),
                end=end_date.isoformat()
            ),
            activity_metrics=ActivityMetrics(
                messages=messages_data,
                queries=queries_data
            ),
            performance_metrics=PerformanceMetrics(
                accuracy=accuracy_data,
                instructions_coverage=coverage_data,
                instructions_effectiveness=instructions_effectiveness_data,
                context_effectiveness=context_effectiveness_data,
                response_quality=response_quality_data,
                positive_feedback_rate=feedback_data,
                task_completed=completed_points,
                followed_instructions=followed_points,
                judge_changed_on=changed.strftime('%Y-%m-%d') if earlier else None,
            )
        )

    async def get_table_usage_metrics(
        self, 
        db: AsyncSession, 
        organization: Organization, 
        params: MetricsQueryParams
    ) -> TableUsageMetrics:
        """Get table usage statistics using precomputed TableStats within date range"""

        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        parsed_data_source_ids = self._parse_data_source_ids(params.data_source_ids)

        # TableStats carries its own data_source_id, so the agent filter applies
        # directly — no report join needed.
        common_filters = [
            TableStats.org_id == organization.id,
            TableStats.last_used_at.isnot(None),
            TableStats.last_used_at >= start_date,
            TableStats.last_used_at <= end_date,
            TableStats.usage_count > 0,
        ]
        if parsed_data_source_ids:
            common_filters.append(TableStats.data_source_id.in_(parsed_data_source_ids))

        # Aggregate usage by table within the date range using TableStats
        usage_sum = func.sum(TableStats.usage_count).label('usage_sum')
        table_fqn = TableStats.table_fqn.label('table_fqn')

        stats_query = (
            select(table_fqn, usage_sum)
            .where(*common_filters)
            .group_by(table_fqn)
            .order_by(func.sum(TableStats.usage_count).desc())
            .limit(10)
        )

        result = await db.execute(stats_query)
        rows = result.all()

        # Total usage across all tables within range (not limited to top 10)
        total_usage_query = (
            select(func.coalesce(func.sum(TableStats.usage_count), 0))
            .where(*common_filters)
        )
        total_usage_result = await db.execute(total_usage_query)
        total_usage_all = int(total_usage_result.scalar() or 0)

        top_tables = []
        total_usage = 0
        for row in rows:
            table_name = row.table_fqn
            usage_count = int(row.usage_sum or 0)
            total_usage += usage_count
            top_tables.append(
                TableUsageData(
                    table_name=table_name,
                    usage_count=usage_count,
                    database_name=self._extract_database_name(table_name)
                )
            )
        
        return TableUsageMetrics(
            top_tables=top_tables,
            total_queries_analyzed=total_usage_all,
            date_range=DateRange(
                start=start_date.isoformat(),
                end=end_date.isoformat()
            )
        )

    async def get_table_joins_heatmap(
        self, 
        db: AsyncSession, 
        organization: Organization, 
        params: MetricsQueryParams
    ) -> TableJoinsHeatmap:
        """Get table joins heatmap showing which tables are used together"""

        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        ds_filter_subquery = self._reports_in_scope(params)

        # Get all steps within date range for this organization
        steps_query = (
            select(Step)
            .join(Widget).join(Report)
            .where(
                Report.organization_id == organization.id,
                Step.created_at >= start_date,
                Step.created_at <= end_date,
                Step.data_model.isnot(None)
            )
        )
        if ds_filter_subquery is not None:
            steps_query = steps_query.where(Report.id.in_(ds_filter_subquery))

        result = await db.execute(steps_query)
        steps = result.scalars().all()
        
        # Track table co-occurrence
        table_pairs = Counter()
        all_tables = set()
        total_queries = 0
        
        for step in steps:
            if not step.data_model:
                continue
                
            try:
                data_model = step.data_model if isinstance(step.data_model, dict) else json.loads(step.data_model)
                tables_in_query = self._extract_tables_from_data_model(data_model)
                
                if len(tables_in_query) > 1:  # Only count queries with multiple tables
                    total_queries += 1
                    tables_list = list(tables_in_query)
                    all_tables.update(tables_list)
                    
                    # Count all pairs of tables in this query
                    for i, table1 in enumerate(tables_list):
                        for table2 in tables_list[i+1:]:
                            # Sort to ensure consistent pair ordering
                            pair = tuple(sorted([table1, table2]))
                            table_pairs[pair] += 1
                            
            except (json.JSONDecodeError, KeyError, TypeError) as e:
                logger.warning(f"Failed to parse data_model for step {step.id}: {e}")
                continue
        
        # Convert to list of TableJoinData
        join_data = [
            TableJoinData(
                table1=pair[0],
                table2=pair[1], 
                join_count=count
            )
            for pair, count in table_pairs.most_common(50)  # Top 50 pairs
        ]
        
        return TableJoinsHeatmap(
            table_pairs=join_data,
            unique_tables=sorted(list(all_tables)),
            total_queries_analyzed=total_queries,
            date_range=DateRange(
                start=start_date.isoformat(),
                end=end_date.isoformat()
            )
        )

    async def get_tool_usage_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams
    ) -> ToolUsageMetrics:
        """Count tool executions for specific tools within date range, mapped to friendly labels."""
        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)

        # Build data source filter subquery if needed
        ds_filter_subquery = self._reports_in_scope(params)

        # Define target tools and labels
        target_labels = {
            # Internal tools
            'create_data': 'Create Data',
            'clarify': 'Request Clarification',
            'create_dashboard': 'Create Dashboard',
            'inspect_data': 'Inspect Data',
            'describe_tables': 'Describe Tables',
            'describe_entity': 'Describe Entity',
        }

        # Query tools including create_artifact which will be merged with create_dashboard
        query_tools = list(target_labels.keys()) + ['create_artifact']

        q = (
            select(ToolExecution.tool_name, func.count(ToolExecution.id))
            .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
            .where(
                AgentExecution.organization_id == organization.id,
                ToolExecution.created_at >= start_date,
                ToolExecution.created_at <= end_date,
                ToolExecution.tool_name.in_(query_tools)
            )
            .group_by(ToolExecution.tool_name)
        )
        if ds_filter_subquery is not None:
            q = q.where(AgentExecution.report_id.in_(ds_filter_subquery))
        res = await db.execute(q)
        rows = res.all()

        counts = {name: 0 for name in target_labels.keys()}
        for name, cnt in rows:
            tool_name = str(name)
            # Merge create_artifact counts into create_dashboard
            if tool_name == 'create_artifact':
                counts['create_dashboard'] += int(cnt or 0)
            elif tool_name in counts:
                counts[tool_name] = int(cnt or 0)

        items = [
            ToolUsageItem(tool_name=name, label=target_labels[name], count=counts[name])
            for name in target_labels.keys()
        ]

        return ToolUsageMetrics(
            items=items,
            date_range=DateRange(start=start_date.isoformat(), end=end_date.isoformat())
        )

    async def get_llm_usage_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams
    ) -> LLMUsageMetrics:
        """Aggregate token/cost usage per LLM model for the selected date range."""
        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        ds_report_ids = self._reports_in_scope(params)

        total_cost_expr = func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0)
        input_cost_expr = func.coalesce(func.sum(LLMUsageRecord.input_cost_usd), 0)
        output_cost_expr = func.coalesce(func.sum(LLMUsageRecord.output_cost_usd), 0)
        prompt_tokens_expr = func.coalesce(func.sum(LLMUsageRecord.prompt_tokens), 0)
        completion_tokens_expr = func.coalesce(func.sum(LLMUsageRecord.completion_tokens), 0)
        cache_read_tokens_expr = func.coalesce(func.sum(LLMUsageRecord.cache_read_tokens), 0)
        cache_creation_tokens_expr = func.coalesce(func.sum(LLMUsageRecord.cache_creation_tokens), 0)

        usage_query = (
            select(
                LLMUsageRecord.llm_model_id.label('llm_model_id'),
                LLMModel.name.label('model_name'),
                LLMUsageRecord.model_id.label('model_id'),
                LLMUsageRecord.provider_type.label('provider_type'),
                func.count(LLMUsageRecord.id).label('total_calls'),
                prompt_tokens_expr.label('prompt_tokens'),
                completion_tokens_expr.label('completion_tokens'),
                cache_read_tokens_expr.label('cache_read_tokens'),
                cache_creation_tokens_expr.label('cache_creation_tokens'),
                func.coalesce(func.sum(LLMUsageRecord.cache_write_1h_tokens), 0).label('cache_write_1h_tokens'),
                func.coalesce(func.sum(LLMUsageRecord.reasoning_tokens), 0).label('reasoning_tokens'),
                input_cost_expr.label('input_cost'),
                output_cost_expr.label('output_cost'),
                total_cost_expr.label('total_cost'),
            )
            .join(LLMModel, LLMModel.id == LLMUsageRecord.llm_model_id)
            .where(
                LLMModel.organization_id == organization.id,
                LLMUsageRecord.created_at >= start_date,
                LLMUsageRecord.created_at <= end_date,
            )
            .group_by(
                LLMUsageRecord.llm_model_id,
                LLMModel.name,
                LLMUsageRecord.model_id,
                LLMUsageRecord.provider_type,
            )
            .order_by(total_cost_expr.desc())
        )
        if ds_report_ids is not None:
            usage_query = usage_query.where(LLMUsageRecord.report_id.in_(ds_report_ids))

        result = await db.execute(usage_query)
        rows = result.all()

        items: List[LLMUsageItem] = []
        total_calls = 0
        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_cache_read_tokens = 0
        total_cache_creation_tokens = 0
        total_cost_usd = 0.0

        for row in rows:
            prompt_tokens = int(row.prompt_tokens or 0)
            completion_tokens = int(row.completion_tokens or 0)
            cache_read_tokens = int(row.cache_read_tokens or 0)
            cache_creation_tokens = int(row.cache_creation_tokens or 0)
            # Token total must not double-count cache. Providers differ:
            #   - Anthropic reports cache_read/cache_creation SEPARATELY from
            #     prompt_tokens, so they must be added in.
            #   - OpenAI/Azure already fold cached tokens INTO prompt_tokens
            #     (and have no cache_creation concept), so adding cache_read
            #     again would over-count. Mirror the cost model's split.
            # Use the shared family helper rather than the provider string:
            # Claude on Vertex/Bedrock/Azure reports Anthropic-shaped usage and
            # was being totalled with the OpenAI rule right here.
            if _cache_beside_prompt(row.provider_type, row.model_id):
                row_total_tokens = (
                    prompt_tokens + completion_tokens
                    + cache_read_tokens + cache_creation_tokens
                )
            else:
                row_total_tokens = prompt_tokens + completion_tokens
            row_cache_hit_rate = pricing.cache_hit_rate(
                prompt_tokens, cache_read_tokens, cache_creation_tokens,
                row.provider_type, row.model_id,
            )
            total_calls += int(row.total_calls or 0)
            total_prompt_tokens += prompt_tokens
            total_completion_tokens += completion_tokens
            total_cache_read_tokens += cache_read_tokens
            total_cache_creation_tokens += cache_creation_tokens
            input_cost = float(row.input_cost or 0)
            output_cost = float(row.output_cost or 0)
            total_cost = float(row.total_cost or 0)
            total_cost_usd += total_cost

            items.append(
                LLMUsageItem(
                    llm_model_id=str(row.llm_model_id),
                    model_name=row.model_name,
                    model_id=row.model_id,
                    provider_type=row.provider_type,
                    total_calls=int(row.total_calls or 0),
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cache_read_tokens=cache_read_tokens,
                    cache_creation_tokens=cache_creation_tokens,
                    cache_write_1h_tokens=int(getattr(row, "cache_write_1h_tokens", 0) or 0),
                    reasoning_tokens=int(getattr(row, "reasoning_tokens", 0) or 0),
                    cache_hit_rate=row_cache_hit_rate,
                    total_tokens=row_total_tokens,
                    input_cost_usd=input_cost,
                    output_cost_usd=output_cost,
                    total_cost_usd=total_cost,
                )
            )

        routing = await self._compute_routing_savings(
            db, organization, start_date, end_date, total_calls, ds_report_ids=ds_report_ids
        )

        return LLMUsageMetrics(
            items=items,
            total_calls=total_calls,
            total_prompt_tokens=total_prompt_tokens,
            total_completion_tokens=total_completion_tokens,
            total_cache_read_tokens=total_cache_read_tokens,
            total_cache_creation_tokens=total_cache_creation_tokens,
            total_cost_usd=total_cost_usd,
            routing=routing,
            date_range=DateRange(start=start_date.isoformat(), end=end_date.isoformat()),
        )

    async def _compute_routing_savings(
        self, db: AsyncSession, organization: Organization, start_date, end_date, total_calls: int,
        ds_report_ids=None,
    ):
        """Realized Auto-router savings over the range: baseline-priced tokens
        minus actual cost across routed usage records. Net of escalation.

        ``ds_report_ids`` is the caller's agent filter as a report-id subquery,
        so a scoped console reports savings for its own agents rather than the
        whole org."""
        from app.schemas.console_schema import RoutingSavings
        from app.ai.model_router import compute_routing_savings_usd

        enabled = False
        try:
            settings = await organization.get_settings(db)
            enabled = bool(getattr(settings.get_config("model_routing"), "value", False))
        except Exception:
            enabled = False

        routed_query = (
            select(LLMUsageRecord)
            .join(LLMModel, LLMModel.id == LLMUsageRecord.llm_model_id)
            .where(
                LLMModel.organization_id == organization.id,
                LLMUsageRecord.created_at >= start_date,
                LLMUsageRecord.created_at <= end_date,
                LLMUsageRecord.routed == True,  # noqa: E712
            )
        )
        if ds_report_ids is not None:
            routed_query = routed_query.where(LLMUsageRecord.report_id.in_(ds_report_ids))
        routed_rows = (await db.execute(routed_query)).scalars().all()

        # Baseline rates for every baseline model referenced.
        baseline_ids = {str(r.baseline_model_id) for r in routed_rows if r.baseline_model_id}
        rates: dict = {}
        if baseline_ids:
            models = (await db.execute(
                select(LLMModel).where(LLMModel.id.in_(baseline_ids))
            )).scalars().all()
            for m in models:
                try:
                    rates[str(m.id)] = {"in": m.get_input_cost_rate(), "out": m.get_output_cost_rate()}
                except Exception:
                    rates[str(m.id)] = {
                        "in": float(getattr(m, "input_cost_per_million_tokens_usd", 0) or 0),
                        "out": float(getattr(m, "output_cost_per_million_tokens_usd", 0) or 0),
                    }

        savings = compute_routing_savings_usd(routed_rows, rates)
        routed_calls = len(routed_rows)

        # Upfront decisions are routing overhead: count them and net their cost
        # out of the savings so the KPI stays honest.
        from app.ai.model_router import DECISION_USAGE_SCOPE
        decision_query = (
            select(func.count(LLMUsageRecord.id), func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0))
            .join(LLMModel, LLMModel.id == LLMUsageRecord.llm_model_id)
            .where(
                LLMModel.organization_id == organization.id,
                LLMUsageRecord.created_at >= start_date,
                LLMUsageRecord.created_at <= end_date,
                LLMUsageRecord.scope == DECISION_USAGE_SCOPE,
            )
        )
        if ds_report_ids is not None:
            decision_query = decision_query.where(LLMUsageRecord.report_id.in_(ds_report_ids))
        decision_calls, decision_cost = (await db.execute(decision_query)).one()
        decision_cost = float(decision_cost or 0)
        return RoutingSavings(
            enabled=enabled,
            savings_usd=round(savings - decision_cost, 6),
            routed_calls=routed_calls,
            total_calls=int(total_calls or 0),
            routed_share=(routed_calls / total_calls) if total_calls else 0.0,
            decision_calls=int(decision_calls or 0),
            decision_cost_usd=round(decision_cost, 6),
        )

    # Providers whose pricing we can only estimate (no first-party price feed):
    # custom/self-hosted, Azure (customer-negotiated), Bedrock, and Vertex
    # (per-publisher billing, and third-party MaaS models carry no list price
    # in our catalog at all).
    _ESTIMATED_PROVIDERS = (*OPENAI_COMPATIBLE_PROVIDER_TYPES, "azure", "bedrock", "vertex")

    def _is_estimated_provider(self, provider_type: Optional[str]) -> bool:
        pt = (provider_type or "").lower()
        return pt in self._ESTIMATED_PROVIDERS or pt.startswith("bedrock")

    def _row_total_tokens(self, provider_type: Optional[str], prompt: int, completion: int,
                          cache_read: int, cache_creation: int,
                          model_id: Optional[str] = None) -> int:
        """Token total that doesn't double-count cache.

        Whether cache tokens are additive is a property of the wire format the
        provider's client speaks (see _cache_beside_prompt): Anthropic's
        Messages API — first-party, Vertex, Azure — and Bedrock Converse report
        cache_read/cache_creation beside prompt_tokens; the OpenAI format,
        including a Claude model behind a custom gateway, already counts them
        inside it, so re-adding them would count the cached prefix twice.

        ``model_id`` is therefore the primary signal and provider_type the
        fallback for rows where the caller only has the group's provider (see
        get_cost_metrics' breakdown, where one group can span several models).
        """
        if _cache_beside_prompt(provider_type, model_id):
            return prompt + completion + cache_read + cache_creation
        return prompt + completion

    @staticmethod
    def _cost_period_of(day: str, granularity: str) -> str:
        """Period key of a 'YYYY-MM-DD' day (or anything starting with one)."""
        return day[:7] if granularity == "month" else day[:10]

    @staticmethod
    def _cost_period_keys(start_date: datetime, end_date: datetime, granularity: str) -> List[str]:
        """Every period key from start to end, inclusive, in order."""
        keys: List[str] = []
        if granularity == "month":
            y, m = start_date.year, start_date.month
            while (y, m) <= (end_date.year, end_date.month) and len(keys) <= COST_SERIES_MAX_POINTS:
                keys.append(f"{y:04d}-{m:02d}")
                y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            return keys
        cursor, last = start_date.date(), end_date.date()
        while cursor <= last and len(keys) <= COST_SERIES_MAX_POINTS:
            keys.append(cursor.isoformat())
            cursor += timedelta(days=1)
        return keys

    @staticmethod
    def _dense_cost_series(periods: List[str], buckets: Dict[str, Dict[str, float]]) -> List[CostTimeSeriesPoint]:
        out: List[CostTimeSeriesPoint] = []
        for key in periods:
            b = buckets.get(key) or {}
            out.append(CostTimeSeriesPoint(
                date=key, cost_usd=round(float(b.get("cost", 0.0)), 6),
                tokens=int(b.get("tokens", 0)), calls=int(b.get("calls", 0)),
            ))
        return out

    @staticmethod
    def _cost_granularity(granularity: str, start_date: datetime, end_date: datetime) -> str:
        """Resolve ``auto`` to day or month from the length of the range."""
        if granularity == "auto":
            return "day" if (end_date - start_date).days <= COST_AUTO_DAILY_MAX_DAYS else "month"
        return granularity if granularity in COST_GRANULARITIES else "day"

    def _cost_filter(self, organization: Organization, params: MetricsQueryParams):
        """(start, end, where, scoped report ids) shared by every cost query."""
        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        # All of the org's usage records in range. We scope via the model's org
        # (a join) so pre-attribution rows — whose organization_id column is
        # NULL — are still counted.
        where = [
            LLMModel.organization_id == organization.id,
            LLMUsageRecord.created_at >= start_date,
            LLMUsageRecord.created_at <= end_date,
        ]
        ds_report_ids = self._reports_in_scope(params)
        if ds_report_ids is not None:
            where.append(LLMUsageRecord.report_id.in_(ds_report_ids))
        return start_date, end_date, where, ds_report_ids

    async def get_cost_breakdown(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams,
        group_by: str = "user",
        granularity: str = "day",
        item_series: bool = False,
        search: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> CostBreakdownPage:
        """One page of the cost breakdown, highest spend first.

        Ranking, search and paging run in the database, so an org with
        thousands of users or groups only ever loads the page being shown.
        ``limit=None`` returns every matching row (CSV export).
        """
        start_date, end_date, where, _ = self._cost_filter(organization, params)
        granularity = self._cost_granularity(granularity, start_date, end_date)
        items, total_items = await self._cost_breakdown(
            db, organization, group_by, where, granularity=granularity,
            periods=self._cost_period_keys(start_date, end_date, granularity) if item_series else None,
            search=search, limit=limit, offset=offset,
        )
        return CostBreakdownPage(
            group_by=group_by, granularity=granularity, items=items,
            total_items=total_items, limit=limit, offset=offset,
            date_range=DateRange(start=start_date.isoformat(), end=end_date.isoformat()),
        )

    async def get_cost_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams,
        group_by: str = "model",
        granularity: str = "day",
        item_series: bool = False,
        include_items: bool = True,
    ) -> CostMetrics:
        """LLM token/cost spend for the org, broken down by a chosen dimension
        and bucketed by day or month (UTC) over the selected range.

        group_by ∈ {model, provider, user, data_source, group, scope}.
        granularity ∈ {day, month, auto}: the bucket of ``timeseries`` (and of each
        item's ``series``). Buckets are dense — every period in the range is
        present, empty ones at zero — and the first/last month of a range that
        starts or ends mid-month hold only the days inside the range.
        item_series: also return a per-item ``series`` on the same periods, so
        e.g. ``group_by=model&granularity=month&item_series=true`` is a month ×
        model cost table. Per period, item series sum to ``timeseries`` (except
        for the fan-out groupings described below).

        include_items: False skips the breakdown (``items`` is empty); pages
        read it from ``get_cost_breakdown`` instead, one page at a time.

        KPI totals and the timeseries are computed from the un-expanded records
        so they're always exact. The breakdown for ``data_source`` and ``group``
        expands each record across every data source of its report / every group
        of its user, so a record tied to a multi-source report (or a user in
        several groups) contributes its full cost to each — the per-row sums can
        therefore exceed the headline total by design. Records with no
        report/data-source/user resolve to an "Unattributed" bucket; by group,
        a known user who is in no group resolves to "No group".
        """
        start_date, end_date, base_where, ds_report_ids = self._cost_filter(organization, params)
        group_by = (group_by or "model").lower()
        if group_by not in COST_DIMENSIONS:
            group_by = "model"
        granularity = self._cost_granularity(granularity, start_date, end_date)
        periods = self._cost_period_keys(start_date, end_date, granularity)

        # --- KPI totals + timeseries (from un-expanded records) ---
        # Summed per day, provider and model in the database: a busy org has far
        # too many usage records to load one by one. The model family, not the
        # host, decides whether cache tokens are additive (see
        # _row_total_tokens), hence model_id in the grouping.
        day_col = func.date(LLMUsageRecord.created_at)
        rows_query = (
            select(
                day_col.label("day"),
                LLMUsageRecord.provider_type.label("provider_type"),
                LLMUsageRecord.model_id.label("model_id"),
                func.count(LLMUsageRecord.id).label("calls"),
                func.sum(LLMUsageRecord.prompt_tokens).label("prompt_tokens"),
                func.sum(LLMUsageRecord.completion_tokens).label("completion_tokens"),
                func.sum(LLMUsageRecord.cache_read_tokens).label("cache_read_tokens"),
                func.sum(LLMUsageRecord.cache_creation_tokens).label("cache_creation_tokens"),
                func.sum(LLMUsageRecord.total_cost_usd).label("total_cost"),
            )
            .join(LLMModel, LLMModel.id == LLMUsageRecord.llm_model_id)
            .where(*base_where)
            .group_by(day_col, LLMUsageRecord.provider_type, LLMUsageRecord.model_id)
        )
        rows = (await db.execute(rows_query)).all()

        total_calls = 0
        total_prompt = total_completion = total_cache_read = total_cache_creation = 0
        total_tokens = 0
        total_cost_usd = 0.0
        has_estimated = False
        buckets: Dict[str, Dict[str, float]] = defaultdict(lambda: {"cost": 0.0, "tokens": 0, "calls": 0})
        for r in rows:
            calls = int(r.calls or 0)
            p = int(r.prompt_tokens or 0)
            c = int(r.completion_tokens or 0)
            cr = int(r.cache_read_tokens or 0)
            cc = int(r.cache_creation_tokens or 0)
            rt = self._row_total_tokens(r.provider_type, p, c, cr, cc, model_id=r.model_id)
            cost = float(r.total_cost or 0)
            total_calls += calls
            total_prompt += p
            total_completion += c
            total_cache_read += cr
            total_cache_creation += cc
            total_tokens += rt
            total_cost_usd += cost
            if self._is_estimated_provider(r.provider_type):
                has_estimated = True
            period = self._cost_period_of(str(r.day), granularity)
            buckets[period]["cost"] += cost
            buckets[period]["tokens"] += rt
            buckets[period]["calls"] += calls

        # Dense series so the chart has no gaps.
        timeseries = self._dense_cost_series(periods, buckets)

        items: List[CostBreakdownItem] = []
        if include_items:
            items, _ = await self._cost_breakdown(
                db, organization, group_by, base_where,
                granularity=granularity, periods=periods if item_series else None,
            )

        return CostMetrics(
            group_by=group_by,
            granularity=granularity,
            items=items,
            timeseries=timeseries,
            total_calls=total_calls,
            total_prompt_tokens=total_prompt,
            total_completion_tokens=total_completion,
            total_cache_read_tokens=total_cache_read,
            total_cache_creation_tokens=total_cache_creation,
            total_tokens=total_tokens,
            total_cost_usd=round(total_cost_usd, 6),
            has_estimated_provider=has_estimated,
            routing=await self._compute_routing_savings(
                db, organization, start_date, end_date, total_calls, ds_report_ids=ds_report_ids
            ),
            date_range=DateRange(start=start_date.isoformat(), end=end_date.isoformat()),
        )

    async def _cost_breakdown(
        self,
        db: AsyncSession,
        organization: Organization,
        group_by: str,
        base_where: list,
        granularity: str = "day",
        periods: Optional[List[str]] = None,
        search: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> tuple[List[CostBreakdownItem], int]:
        """Build the per-dimension breakdown rows for the cost console, highest
        spend first, and count every row matching ``search``.

        With ``limit``, the page's keys are ranked and cut in the database
        first, and only those keys are then aggregated in full.

        With ``periods`` set, each item also gets a dense ``series`` over them:
        the query is additionally grouped by UTC day, and days are folded into
        the requested granularity here.
        """
        UNATTRIBUTED = COST_UNATTRIBUTED
        with_series = periods is not None

        sum_calls = func.count(LLMUsageRecord.id)
        sum_prompt = func.coalesce(func.sum(LLMUsageRecord.prompt_tokens), 0)
        sum_completion = func.coalesce(func.sum(LLMUsageRecord.completion_tokens), 0)
        sum_cache_read = func.coalesce(func.sum(LLMUsageRecord.cache_read_tokens), 0)
        sum_cache_creation = func.coalesce(func.sum(LLMUsageRecord.cache_creation_tokens), 0)
        sum_input = func.coalesce(func.sum(LLMUsageRecord.input_cost_usd), 0)
        sum_output = func.coalesce(func.sum(LLMUsageRecord.output_cost_usd), 0)
        sum_total = func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0)

        # Every branch additionally groups by provider_type so token totals can
        # be computed cache-correctly per provider (Anthropic counts cache
        # tokens, OpenAI folds them in) and then merged per display key — this
        # keeps the breakdown's token sum equal to the headline KPI.
        base = (
            select(
                sum_calls.label("total_calls"),
                sum_prompt.label("prompt_tokens"),
                sum_completion.label("completion_tokens"),
                sum_cache_read.label("cache_read_tokens"),
                sum_cache_creation.label("cache_creation_tokens"),
                sum_input.label("input_cost"),
                sum_output.label("output_cost"),
                sum_total.label("total_cost"),
                LLMUsageRecord.provider_type.label("provider_type"),
            )
            .select_from(LLMUsageRecord)
            .join(LLMModel, LLMModel.id == LLMUsageRecord.llm_model_id)
            .where(*base_where)
        )
        prov = LLMUsageRecord.provider_type

        # Each branch sets the row key and the columns ``search`` looks in.
        if group_by == "model":
            key_col = LLMUsageRecord.llm_model_id
            search_cols = (LLMModel.name, LLMUsageRecord.model_id)
            query = base.add_columns(
                key_col.label("key"),
                LLMModel.name.label("label"),
                LLMUsageRecord.model_id.label("sublabel"),
            ).group_by(LLMUsageRecord.llm_model_id, LLMModel.name, LLMUsageRecord.model_id, prov)

        elif group_by == "provider":
            key_col = func.coalesce(prov, "unknown")
            search_cols = (key_col,)
            query = base.add_columns(key_col.label("key")).group_by(key_col, prov)

        elif group_by == "scope":
            key_col = func.coalesce(LLMUsageRecord.scope, "unscoped")
            search_cols = (key_col,)
            query = base.add_columns(key_col.label("key")).group_by(key_col, prov)

        elif group_by == "user":
            key_col = func.coalesce(LLMUsageRecord.user_id, UNATTRIBUTED)
            search_cols = (User.name, User.email)
            query = (
                base.add_columns(key_col.label("key"), User.name.label("user_name"), User.email.label("user_email"))
                .outerjoin(User, User.id == LLMUsageRecord.user_id)
                .group_by(key_col, User.name, User.email, prov)
            )

        elif group_by == "data_source":
            # Expand each record across the data sources of its report.
            assoc = agent_links()
            key_col = func.coalesce(assoc.c.data_source_id, UNATTRIBUTED)
            search_cols = (DataSource.name,)
            query = (
                base.add_columns(key_col.label("key"), DataSource.name.label("ds_name"))
                .outerjoin(assoc, assoc.c.report_id == LLMUsageRecord.report_id)
                .outerjoin(DataSource, DataSource.id == assoc.c.data_source_id)
                .group_by(key_col, DataSource.name, prov)
            )

        else:  # group — expand each record across the groups of its user
            # Only this org's groups: a user can belong to another org too, and
            # its groups must neither show here nor count the spend again.
            member_of = (
                select(GroupMembership.user_id, Group.id.label("group_id"), Group.name.label("group_name"))
                .join(Group, Group.id == GroupMembership.group_id)
                .where(
                    Group.organization_id == organization.id,
                    Group.deleted_at.is_(None),
                    GroupMembership.deleted_at.is_(None),
                    GroupMembership.user_id.isnot(None),
                )
                .subquery()
            )
            key_col = case(
                (LLMUsageRecord.user_id.is_(None), UNATTRIBUTED),
                else_=func.coalesce(member_of.c.group_id, COST_NO_GROUP),
            )
            search_cols = (member_of.c.group_name,)
            query = (
                base.add_columns(key_col.label("key"), member_of.c.group_name.label("group_name"))
                .outerjoin(member_of, member_of.c.user_id == LLMUsageRecord.user_id)
                .group_by(key_col, member_of.c.group_name, prov)
            )

        term = (search or "").strip()
        if term:
            query = query.where(or_(*[col.icontains(term, autoescape=True) for col in search_cols]))

        total_items = None
        if limit is not None:
            ranked = query.with_only_columns(key_col.label("key")).group_by(None).group_by(key_col)
            # The window counts every group, so one pass both ranks and counts.
            page = (await db.execute(
                ranked.add_columns(func.count().over().label("total"))
                .order_by(sum_total.desc(), key_col).limit(limit).offset(offset)
            )).all()
            if not page:
                # Past the last page (or nothing matches): no row carries the count.
                total = await db.scalar(select(func.count()).select_from(ranked.subquery())) if offset else 0
                return [], int(total or 0)
            total_items = int(page[0].total)
            page_keys = [row.key for row in page]
            query = query.where(key_col.in_(page_keys))

        if with_series:
            # date() exists on both SQLite (returns 'YYYY-MM-DD') and Postgres
            # (returns a date); both are normalised by _cost_period_of.
            day_col = func.date(LLMUsageRecord.created_at)
            query = query.add_columns(day_col.label("day")).group_by(day_col)

        rows = (await db.execute(query)).all()

        # Merge the per-(key, provider[, day]) sub-rows into one item per display key.
        merged: Dict[str, CostBreakdownItem] = {}
        provider_seen: Dict[str, set] = defaultdict(set)
        series_buckets: Dict[str, Dict[str, Dict[str, float]]] = defaultdict(
            lambda: defaultdict(lambda: {"cost": 0.0, "tokens": 0, "calls": 0})
        )
        for row in rows:
            key = str(row.key) if row.key is not None else UNATTRIBUTED
            provider_type = getattr(row, "provider_type", None)

            if group_by == "model":
                label = row.label or row.sublabel or "Unknown model"
                sublabel = row.sublabel
            elif group_by == "provider":
                label = (key or "unknown").title()
                sublabel = None
            elif group_by == "scope":
                label = key or "unscoped"
                sublabel = None
            elif group_by == "user":
                label = row.user_name or ("Unattributed" if key == UNATTRIBUTED else "Unknown user")
                sublabel = getattr(row, "user_email", None)
            elif group_by == "data_source":
                label = row.ds_name or "Unattributed"
                sublabel = None
            else:  # group
                label = row.group_name or ("No group" if key == COST_NO_GROUP else "Unattributed")
                sublabel = None

            prompt = int(row.prompt_tokens or 0)
            completion = int(row.completion_tokens or 0)
            cache_read = int(row.cache_read_tokens or 0)
            cache_creation = int(row.cache_creation_tokens or 0)
            # These sums are already aggregated, so cache accounting can only be
            # decided per group. Grouping by model gives us the model id
            # (sublabel) and an exact answer; every other grouping can span
            # several models at once, where provider_type is the best available
            # signal — Claude hosted on an estimated provider can still be
            # under-counted there. Not worth conditioning the SQL sums for:
            # these groupings are read as cost shares, and cost itself is summed
            # from per-row values that were priced correctly.
            row_model_id = row.sublabel if group_by == "model" else None
            row_tokens = self._row_total_tokens(
                provider_type, prompt, completion, cache_read, cache_creation,
                model_id=row_model_id,
            )

            existing = merged.get(key)
            if existing is None:
                merged[key] = CostBreakdownItem(
                    key=key, label=label, sublabel=sublabel, provider_type=provider_type,
                    total_calls=int(row.total_calls or 0),
                    prompt_tokens=prompt, completion_tokens=completion,
                    cache_read_tokens=cache_read, cache_creation_tokens=cache_creation,
                    total_tokens=row_tokens,
                    input_cost_usd=float(row.input_cost or 0),
                    output_cost_usd=float(row.output_cost or 0),
                    total_cost_usd=float(row.total_cost or 0),
                )
            else:
                existing.total_calls += int(row.total_calls or 0)
                existing.prompt_tokens += prompt
                existing.completion_tokens += completion
                existing.cache_read_tokens += cache_read
                existing.cache_creation_tokens += cache_creation
                existing.total_tokens += row_tokens
                existing.input_cost_usd += float(row.input_cost or 0)
                existing.output_cost_usd += float(row.output_cost or 0)
                existing.total_cost_usd += float(row.total_cost or 0)
            # A merged item spanning multiple providers has no single provider.
            if provider_type:
                provider_seen[key].add(provider_type)
            if with_series and row.day is not None:
                bucket = series_buckets[key][self._cost_period_of(str(row.day), granularity)]
                bucket["cost"] += float(row.total_cost or 0)
                bucket["tokens"] += row_tokens
                bucket["calls"] += int(row.total_calls or 0)

        items = list(merged.values())
        for it in items:
            if len(provider_seen.get(it.key, set())) > 1:
                it.provider_type = None
            if with_series:
                it.series = self._dense_cost_series(periods, series_buckets.get(it.key, {}))
            it.total_cost_usd = round(it.total_cost_usd, 6)
            it.input_cost_usd = round(it.input_cost_usd, 6)
            it.output_cost_usd = round(it.output_cost_usd, 6)

        # Ties break on the key, as in the ranking query, so pages stay stable.
        items.sort(key=lambda i: (-i.total_cost_usd, i.key))
        return items, len(items) if total_items is None else total_items

    async def get_top_users_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams
    ) -> TopUsersMetrics:
        """Get top users by activity"""

        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)

        # Get current period user metrics (simplified without trend calculation)
        current_users = await self._get_user_metrics_for_period(
            db, organization, start_date, end_date, self._reports_in_scope(params))
        
        top_users_data = []
        for user in current_users[:10]:  # Top 10 users
            top_users_data.append(TopUserData(
                user_id=user['user_id'],
                name=user['name'],
                email=user['email'],
                role=user['role'],
                messages_count=user['messages_count'],
                queries_count=user['queries_count']
                # Remove trend_percentage
            ))
        
        return TopUsersMetrics(
            top_users=top_users_data,
            total_users_analyzed=len(current_users),
            date_range=DateRange(
                start=start_date.isoformat(),
                end=end_date.isoformat()
            )
        )

    async def _get_user_metrics_for_period(
        self,
        db: AsyncSession,
        organization: Organization,
        start_date: datetime,
        end_date: datetime,
        ds_filter_subquery=None,
    ) -> List[Dict]:
        """Get user metrics for a specific period.

        ``ds_filter_subquery`` is the caller's readable-report subquery (see
        ``_reports_in_scope``), or None for no filtering."""

        # Get user activity with messages and queries count, and role from membership
        q = (
            select(
                User.id.label('user_id'),
                User.name,
                User.email,
                Membership.role.label('role'),  # Fix: Use Membership.role instead of User.type
                func.count(func.distinct(Completion.id)).label('messages_count'),
                func.count(func.distinct(Step.id)).label('queries_count')
            )
            .select_from(User)
            .join(Membership, User.id == Membership.user_id)  # Join with Membership to get role
            .join(Report, User.id == Report.user_id)
            .outerjoin(Completion, Report.id == Completion.report_id)
            .outerjoin(Widget, Report.id == Widget.report_id)
            .outerjoin(Step, Widget.id == Step.widget_id)
            .where(
                Membership.organization_id == organization.id,  # Filter by organization through membership
                Report.organization_id == organization.id,
                Report.created_at >= start_date,
                Report.created_at <= end_date
            )
            .group_by(User.id, User.name, User.email, Membership.role)
            .order_by(func.count(func.distinct(Completion.id)).desc())
        )
        if ds_filter_subquery is not None:
            q = q.where(Report.id.in_(ds_filter_subquery))
        result = await db.execute(q)
        
        users = result.all()
        return [
            {
                'user_id': user.user_id,
                'name': user.name,
                'email': user.email,
                'role': user.role,
                'messages_count': user.messages_count or 0,
                'queries_count': user.queries_count or 0
            }
            for user in users
        ]

    async def get_recent_negative_feedback_metrics(
        self, 
        db: AsyncSession, 
        organization: Organization, 
        params: MetricsQueryParams
    ) -> RecentNegativeFeedbackMetrics:
        """Get recent negative feedback with completion context"""

        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        ds_filter_subquery = self._reports_in_scope(params)
        # The agent filter reaches feedback through the completion's report.
        feedback_report_filter = None
        if ds_filter_subquery is not None:
            feedback_report_filter = CompletionFeedback.completion_id.in_(
                select(Completion.id).where(Completion.report_id.in_(ds_filter_subquery))
            )

        # Simplified query - just join with User
        recent_query = (
            select(
                CompletionFeedback.id,
                CompletionFeedback.message.label('description'),
                CompletionFeedback.created_at,
                CompletionFeedback.completion_id,
                func.coalesce(User.name, 'System').label('user_name'),
                func.coalesce(User.id, 'system').label('user_id')
            )
            .select_from(CompletionFeedback)
            .outerjoin(User, CompletionFeedback.user_id == User.id)  # Only join with User
            .where(
                CompletionFeedback.organization_id == organization.id,
                CompletionFeedback.direction == -1,  # Negative feedback only
                CompletionFeedback.created_at >= start_date,
                CompletionFeedback.created_at <= end_date,
                CompletionFeedback.message.isnot(None)  # Only feedbacks with messages
            )
            .order_by(CompletionFeedback.created_at.desc())
            .limit(20)  # Latest 20 negative feedbacks
        )
        if feedback_report_filter is not None:
            recent_query = recent_query.where(feedback_report_filter)
        result = await db.execute(recent_query)

        feedbacks = result.all()

        # Get total count for the period
        total_count_query = (
            select(func.count(CompletionFeedback.id))
            .where(
                CompletionFeedback.organization_id == organization.id,
                CompletionFeedback.direction == -1,
                CompletionFeedback.created_at >= start_date
            )
        )
        if feedback_report_filter is not None:
            total_count_query = total_count_query.where(feedback_report_filter)
        total_count_result = await db.execute(total_count_query)
        total_negative_feedbacks = total_count_result.scalar() or 0
        
        feedback_data = [
            RecentNegativeFeedbackData(
                id=feedback.id,
                description=feedback.description or "No message provided",
                user_name=feedback.user_name,
                user_id=feedback.user_id,
                completion_id=feedback.completion_id,
                prompt=None,  # We don't have prompt anymore, set to None
                created_at=feedback.created_at,
                trace=f"/reports/{feedback.completion_id}"
            )
            for feedback in feedbacks
        ]
        
        return RecentNegativeFeedbackMetrics(
            recent_feedbacks=feedback_data,
            total_negative_feedbacks=total_negative_feedbacks,
            date_range=DateRange(
                start=start_date.isoformat(),
                end=end_date.isoformat()
            )
        )



    async def get_trace_data(
        self, 
        db: AsyncSession, 
        organization: Organization, 
        report_id: str,
        issue_completion_id: str,
        viewer_id: Optional[str] = None,
    ) -> TraceData:
        """Get detailed trace data for a specific report and issue"""
        
        # Get the report
        report_query = select(Report).where(
            Report.id == report_id,
            Report.organization_id == organization.id
        )
        report_result = await db.execute(report_query)
        report = report_result.scalar_one_or_none()
        
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # This endpoint returns the whole conversation in one piece, steps and
        # their rows included, so it cannot withhold part of it.
        from app.services import private_content
        if await private_content.report_has_hidden(db, report_id, viewer_id):
            raise HTTPException(status_code=403, detail="This conversation used a private connection")
        
        # Get user info
        user = None
        if report.user_id:
            user_query = select(User).where(User.id == report.user_id)
            user_result = await db.execute(user_query)
            user = user_result.scalar_one_or_none()
        
        # Get all completions for this report
        completions_query = (
            select(Completion)
            .where(Completion.report_id == report_id)
            .order_by(Completion.created_at.asc())
        )
        completions_result = await db.execute(completions_query)
        completions = completions_result.scalars().all()
        
        # Get all steps for this report
        steps_query = (
            select(Step)
            .join(Widget, Step.widget_id == Widget.id)
            .where(Widget.report_id == report_id)
            .order_by(Step.created_at.asc())
        )
        steps_result = await db.execute(steps_query)
        steps = steps_result.scalars().all()
        
        # Get all feedback for completions in this report
        completion_ids = [c.id for c in completions]
        feedbacks_query = (
            select(CompletionFeedback)
            .where(CompletionFeedback.completion_id.in_(completion_ids))
            .order_by(CompletionFeedback.created_at.asc())
        )
        feedbacks_result = await db.execute(feedbacks_query)
        feedbacks = feedbacks_result.scalars().all()
        
        # Determine issue type
        issue_type = "unknown"
        
        # Check if the issue completion has failed steps
        failed_steps = [s for s in steps if any(c.id == issue_completion_id and c.step_id == s.id for c in completions) and s.status == 'error']
        negative_feedbacks = [f for f in feedbacks if f.completion_id == issue_completion_id and f.direction == -1]
        
        if failed_steps and negative_feedbacks:
            issue_type = "both"
        elif failed_steps:
            issue_type = "failed_step"
        elif negative_feedbacks:
            issue_type = "negative_feedback"
        
        # Build completion data
        head_completion = None
        completion_data = []
        
        for completion in completions:
            # Get content
            content = ""
            if completion.completion and isinstance(completion.completion, dict):
                content = completion.completion.get('content', '')
            elif completion.completion:
                content = str(completion.completion)
            
            # Get prompt content for user completions
            if completion.role == 'user' and completion.prompt:
                if isinstance(completion.prompt, dict):
                    content = completion.prompt.get('content', '')
                else:
                    content = str(completion.prompt)
            
            # Get reasoning
            reasoning = ""
            if completion.completion and isinstance(completion.completion, dict):
                reasoning = completion.completion.get('reasoning', '')
            
            # Check if this completion has issues
            has_issue = completion.id == issue_completion_id
            completion_issue_type = None
            if has_issue:
                completion_issue_type = issue_type
            
            trace_completion = TraceCompletionData(
                completion_id=str(completion.id),
                role=completion.role,
                content=content,
                reasoning=reasoning,
                created_at=completion.created_at,
                status=completion.status,
                has_issue=has_issue,
                issue_type=completion_issue_type,
                instructions_effectiveness=completion.instructions_effectiveness,
                context_effectiveness=completion.context_effectiveness,
                response_score=completion.response_score
            )
            
            completion_data.append(trace_completion)
            
            # Set head completion (first user completion)
            if completion.role == 'user' and head_completion is None:
                head_completion = trace_completion
        
        # Build step data
        step_data = []
        for step in steps:
            # Find completion that belongs to this step
            step_completion = next((c for c in completions if c.step_id == step.id), None)
            has_issue = step.status == 'error' and step_completion and step_completion.id == issue_completion_id
            
            trace_step = TraceStepData(
                step_id=str(step.id),
                title=step.title,
                status=step.status,
                code=step.code,
                data_model=step.data_model,
                data=step.data,
                created_at=step.created_at,
                completion_id=str(step_completion.id) if step_completion else "",
                has_issue=has_issue
            )
            step_data.append(trace_step)
        
        # Build feedback data
        feedback_data = []
        for feedback in feedbacks:
            trace_feedback = TraceFeedbackData(
                feedback_id=str(feedback.id),
                direction=feedback.direction,
                message=feedback.message,
                created_at=feedback.created_at,
                completion_id=str(feedback.completion_id)
            )
            feedback_data.append(trace_feedback)
        
        return TraceData(
            report_id=report_id,
            head_completion=head_completion or completion_data[0] if completion_data else None,
            completions=completion_data,
            steps=step_data,
            feedbacks=feedback_data,
            issue_completion_id=issue_completion_id,
            issue_type=issue_type,
            user_name=user.name if user else "Unknown User",
            user_email=user.email if user else None
        )

    def _extract_tables_from_data_model(self, data_model: dict) -> set:
        """Extract unique table names from a data model"""
        tables = set()
        
        # Extract from columns
        columns = data_model.get('columns', [])
        for column in columns:
            source = column.get('source', '')
            table = self._parse_table_from_source(source)
            if table:
                tables.add(table)
        
        return tables

    def _parse_table_from_source(self, source: str) -> Optional[str]:
        """Parse table name from source string like 'dvdrental.customer.first_name' or 'customer.first_name'"""
        if not source:
            return None
            
        # Handle function calls like 'SUM(dvdrental.payment.amount)'
        # Extract table reference from within functions
        if '(' in source and ')' in source:
            # Extract content inside parentheses
            match = re.search(r'\((.*?)\)', source)
            if match:
                source = match.group(1)
        
        # Split by dots and extract table part
        parts = source.split('.')
        
        if len(parts) >= 3:  # database.table.column
            return f"{parts[0]}.{parts[1]}"
        elif len(parts) == 2:  # table.column  
            return parts[0]
        else:
            return None

    def _extract_database_name(self, table_name: str) -> Optional[str]:
        """Extract database name from table name like 'dvdrental.customer'"""
        if '.' in table_name:
            return table_name.split('.')[0]
        return None

    async def get_agent_execution_trace(
        self,
        db: AsyncSession,
        organization: Organization,
        agent_execution_id: str
    ) -> AgentExecutionTraceResponse:
        """Return agent execution with its completion blocks (UI schema) and prompt snippet."""
        # Fetch AE scoped to org
        ae_query = (
            select(AgentExecution)
            .where(
                AgentExecution.id == agent_execution_id,
                AgentExecution.organization_id == organization.id
            )
        )
        ae_result = await db.execute(ae_query)
        agent_execution = ae_result.scalar_one_or_none()
        if not agent_execution:
            raise HTTPException(status_code=404, detail="Agent execution not found")

        # Fetch blocks associated to this AE ordered by (seq, block_index)
        blocks_query = (
            select(CompletionBlock)
            .where(CompletionBlock.agent_execution_id == agent_execution.id)
            .order_by(CompletionBlock.block_index.asc())
        )
        blocks_result = await db.execute(blocks_query)
        blocks = blocks_result.scalars().all()

        # Serialize blocks to UI schema
        block_schemas: List[CompletionBlockV2Schema] = []
        for b in blocks:
            block_schemas.append(await serialize_block_v2(db, b))
        await mark_failed_outcomes(db, block_schemas)

        usage_rows = (await db.execute(
            select(
                LLMUsageRecord.scope, LLMUsageRecord.model_id, LLMUsageRecord.provider_type,
                LLMUsageRecord.prompt_tokens, LLMUsageRecord.completion_tokens,
                LLMUsageRecord.cache_read_tokens, LLMUsageRecord.cache_creation_tokens,
                LLMUsageRecord.total_cost_usd, LLMUsageRecord.routed, LLMUsageRecord.baseline_model_id,
                LLMUsageRecord.llm_model_id,
            ).where(LLMUsageRecord.agent_execution_id == agent_execution.id)
        )).all()
        baseline_ids = {str(r.baseline_model_id) for r in usage_rows if r.baseline_model_id}
        baseline_names = {str(i): m for i, m in (await db.execute(
            select(LLMModel.id, LLMModel.model_id).where(LLMModel.id.in_(baseline_ids))
        )).all()} if baseline_ids else {}
        # Step input follows the planner calls' cache convention. Auto routing
        # can switch the planner between conventions mid-run, and a decision
        # cannot be tied to its call, so a mixed run is left unnormalized.
        planner_rows = [r for r in usage_rows if r.scope == "planner"]
        conventions = {_cache_beside_prompt(r.provider_type, r.model_id) for r in planner_rows}
        if len(conventions) == 1:
            _add_step_input_tokens(block_schemas, planner_rows[0].provider_type, planner_rows[0].model_id)
        elif not planner_rows:
            _add_step_input_tokens(block_schemas, agent_execution.primary_provider, agent_execution.primary_model_id)

        # Head prompt snippet from the user completion that is the parent of the system completion
        # associated with this agent execution (not the first user completion in the report)
        head_prompt = None
        head_user_completion: Optional[Completion] = None
        head_snapshot: Optional[ContextSnapshot] = None
        
        # Get the system completion for this agent execution
        if agent_execution.completion_id:
            system_completion_query = select(Completion).where(Completion.id == agent_execution.completion_id)
            system_completion_res = await db.execute(system_completion_query)
            system_completion = system_completion_res.scalar_one_or_none()
            
            # Get the parent user completion (head completion) for this system completion
            if system_completion and system_completion.parent_id:
                head_completion_query = select(Completion).where(Completion.id == system_completion.parent_id)
                head_completion_res = await db.execute(head_completion_query)
                head_user_completion = head_completion_res.scalar_one_or_none()
                
                if head_user_completion and head_user_completion.prompt:
                    if isinstance(head_user_completion.prompt, dict):
                        head_prompt = str(head_user_completion.prompt.get('content') or '')
                    else:
                        head_prompt = str(head_user_completion.prompt)

        # Prefer the most informative snapshot for UI: try 'final' first, else latest available
        head_snapshot = None
        try:
            final_q = (
                select(ContextSnapshot)
                .where(
                    ContextSnapshot.agent_execution_id == agent_execution.id,
                    ContextSnapshot.kind == 'final',
                )
                .order_by(ContextSnapshot.created_at.desc())
                .limit(1)
            )
            final_res = await db.execute(final_q)
            head_snapshot = final_res.scalar_one_or_none()
        except Exception:
            head_snapshot = None

        if head_snapshot is None:
            latest_q = (
                select(ContextSnapshot)
                .where(ContextSnapshot.agent_execution_id == agent_execution.id)
                .order_by(ContextSnapshot.created_at.desc())
                .limit(1)
            )
            latest_res = await db.execute(latest_q)
            head_snapshot = latest_res.scalar_one_or_none()

        # Fetch latest feedback for the completion, if any
        latest_feedback = None
        try:
            if agent_execution.completion_id:
                fb_q = (
                    select(CompletionFeedback)
                    .where(CompletionFeedback.completion_id == agent_execution.completion_id)
                    .order_by(CompletionFeedback.created_at.desc())
                    .limit(1)
                )
                fb_res = await db.execute(fb_q)
                latest_feedback = fb_res.scalars().first()
        except Exception as e:
            logger.warning(f"Failed to fetch latest feedback for completion {agent_execution.completion_id}: {e}")

        # Fetch the head user completion to get AI scoring data (preferred)
        completion_with_scores = None
        try:
            if head_user_completion:
                completion_with_scores = head_user_completion
            elif agent_execution.completion_id:
                completion_q = select(Completion).where(Completion.id == agent_execution.completion_id)
                completion_with_scores = (await db.execute(completion_q)).scalar_one_or_none()
        except Exception as e:
            logger.warning(f"Failed to fetch completion for scoring (ae {agent_execution.id}): {e}")

        # Build agent_execution payload with scoring using schema to ensure fields are present
        ae_payload = AgentExecutionSchema.model_validate(agent_execution)
        if not ae_payload.primary_model_id and usage_rows:
            # Not rolled up yet: the rollup's rule (planner calls first, then size).
            primary = max(usage_rows, key=lambda r: (
                r.scope in PRIMARY_SCOPES,
                _input_tokens(r.provider_type, r.model_id, r.prompt_tokens, r.cache_read_tokens,
                              r.cache_creation_tokens) + int(r.completion_tokens or 0)))
            ae_payload.primary_model_id, ae_payload.primary_provider = primary.model_id, primary.provider_type
        if completion_with_scores:
            ae_payload.instructions_effectiveness = completion_with_scores.instructions_effectiveness
            ae_payload.context_effectiveness = completion_with_scores.context_effectiveness
            ae_payload.response_score = completion_with_scores.response_score
        # Always set the head user completion id if available
        if head_user_completion:
            ae_payload.user_completion_id = str(head_user_completion.id)

        # Fetch build information if build_id exists
        build = None
        if agent_execution.build_id:
            build_query = select(InstructionBuild).where(
                InstructionBuild.id == agent_execution.build_id,
                InstructionBuild.organization_id == organization.id
            )
            build_result = await db.execute(build_query)
            build = build_result.scalar_one_or_none()

        timing_breakdown = self._compute_timing_breakdown(ae_payload, block_schemas)

        return AgentExecutionTraceResponse(
            agent_execution=ae_payload,
            completion_blocks=block_schemas,
            head_prompt_snippet=(head_prompt or '')[:160],
            head_context_snapshot=head_snapshot,
            latest_feedback=latest_feedback,
            build=build,
            timing_breakdown=timing_breakdown,
            models=_run_models(usage_rows, baseline_names),
            agent_ran=any(r.scope in PRIMARY_SCOPES for r in usage_rows) if usage_rows else None,
            auto_routed=any(r.routed for r in usage_rows),
        )

    def _compute_timing_breakdown(
        self,
        ae: AgentExecutionSchema,
        blocks: List[CompletionBlockV2Schema],
    ) -> TimingBreakdownSchema:
        """Derive a per-iteration timing summary from agent execution + serialized blocks."""
        setup_ms: float | None = None
        if ae.started_at and blocks:
            first_start = min(
                (b.started_at for b in blocks if b.started_at),
                default=None,
            )
            if first_start:
                delta = (first_start.replace(tzinfo=None) - ae.started_at.replace(tzinfo=None)).total_seconds()
                setup_ms = round(delta * 1000.0, 1)

        total_tool_ms = 0.0
        total_codegen_llm_ms = 0.0
        total_db_ms = 0.0
        iterations: List[IterationTimingSchema] = []
        seen_decisions: set[str] = set()
        for b in blocks:
            tool_ms: float | None = None
            sub_timings = None
            tool_name: str | None = None
            if b.tool_execution:
                tool_ms = b.tool_execution.duration_ms
                sub_timings = b.tool_execution.sub_timings_json
                tn = b.tool_execution.tool_name
                ta = b.tool_execution.tool_action
                tool_name = f"{tn}.{ta}" if ta else tn
                if tool_ms is not None:
                    total_tool_ms += tool_ms
                # Accumulate codegen LLM time and execution time from sub_timings
                if isinstance(sub_timings, dict):
                    cg = sub_timings.get("codegen_ms")
                    if cg is not None:
                        total_codegen_llm_ms += cg
                    ex = sub_timings.get("execution_ms")
                    if ex is not None:
                        total_db_ms += ex
                    elif tool_ms is not None:
                        # No execution_ms reported — infer execution time as
                        # total tool duration minus any LLM time inside the tool
                        total_db_ms += tool_ms - (cg or 0)
                elif tool_ms is not None:
                    # No sub_timings at all — entire tool duration is execution
                    total_db_ms += tool_ms

            # Full planner LLM call for this iteration (thinking is only a
            # slice of it). A decision that fans out into several tools yields
            # several blocks; attribute its planner time to the first only.
            llm_ms: float | None = None
            pd = b.plan_decision
            if pd and pd.metrics_json and pd.id not in seen_decisions:
                m = pd.metrics_json
                llm_ms = m.get("total_duration_ms") or m.get("thinking_ms") or m.get("generation_ms")
            if pd:
                seen_decisions.add(pd.id)

            iterations.append(IterationTimingSchema(
                loop_index=b.loop_index,
                block_index=b.block_index,
                llm_ms=llm_ms,
                tool_name=tool_name,
                tool_ms=tool_ms,
                sub_timings=sub_timings,
            ))

        # total_llm_ms = planner thinking + codegen LLM inside tools
        planner_llm_ms = ae.thinking_ms or 0.0
        combined_llm_ms = planner_llm_ms + total_codegen_llm_ms

        return TimingBreakdownSchema(
            setup_ms=setup_ms,
            total_duration_ms=ae.total_duration_ms,
            total_tool_ms=round(total_tool_ms, 1) if total_tool_ms else None,
            total_llm_ms=round(combined_llm_ms, 1) if combined_llm_ms else None,
            total_db_ms=round(total_db_ms, 1) if total_db_ms else None,
            iterations=iterations,
        )

    async def get_tool_executions_diagnosis(self, db: AsyncSession, start_date: Optional[datetime] = None, end_date: Optional[datetime] = None, page: int = 1, page_size: int = 20) -> dict:
        """Return tool executions joined with plan decisions, feedback (via completion), and related step if exists."""
        from sqlalchemy import select, and_, desc

        base = (
            select(
                ToolExecution.id,
                ToolExecution.created_at,
                ToolExecution.tool_name,
                ToolExecution.tool_action,
                ToolExecution.status,
                ToolExecution.duration_ms,
                PlanDecision.plan_type,
                PlanDecision.seq,
                PlanDecision.loop_index,
                CompletionFeedback.direction.label('feedback_direction'),
                CompletionFeedback.message.label('feedback_message'),
                Step.id.label('step_id'),
                Step.title.label('step_title'),
                Step.status.label('step_status'),
            )
            .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
            .join(Completion, Completion.id == AgentExecution.completion_id)
            .outerjoin(CompletionFeedback, CompletionFeedback.completion_id == Completion.id)
            .outerjoin(PlanDecision, PlanDecision.id == ToolExecution.plan_decision_id)
            .outerjoin(Step, Step.id == ToolExecution.created_step_id)
        )
        conditions = []
        if start_date:
            conditions.append(ToolExecution.created_at >= start_date)
        if end_date:
            conditions.append(ToolExecution.created_at <= end_date)
        if conditions:
            base = base.where(and_(*conditions))

        total_q = select(func.count()).select_from(base.subquery())
        total_res = await db.execute(total_q)
        total = total_res.scalar_one() or 0

        q = base.order_by(desc(ToolExecution.created_at)).limit(page_size).offset((page - 1) * page_size)
        res = await db.execute(q)
        rows = res.all()

        def map_row(r):
            d = {
                'id': str(r.id),
                'created_at': r.created_at,
                'tool_name': r.tool_name,
                'tool_action': r.tool_action,
                'status': r.status,
                'duration_ms': r.duration_ms,
                'plan_type': r.plan_type,
                'seq': r.seq,
                'loop_index': r.loop_index,
                'feedback_direction': r.feedback_direction,
                'feedback_message': r.feedback_message,
                'step_id': r.step_id,
                'step_title': r.step_title,
                'step_status': r.step_status,
            }
            return d

        items = [map_row(r) for r in rows]
        return {
            'items': items,
            'total_items': total,
            'date_range': {
                'start': start_date.isoformat() if start_date else '',
                'end': end_date.isoformat() if end_date else ''
            }
        }

    async def get_agent_execution_trace_by_completion(
        self,
        db: AsyncSession,
        organization: Organization,
        completion_id: str
    ) -> AgentExecutionTraceResponse:
        """Find latest agent execution for a completion and return its trace."""
        ae_query = (
            select(AgentExecution)
            .where(
                AgentExecution.completion_id == completion_id,
                AgentExecution.organization_id == organization.id
            )
            .order_by(AgentExecution.created_at.desc())
            .limit(1)
        )
        ae_res = await db.execute(ae_query)
        ae = ae_res.scalar_one_or_none()
        if not ae:
            raise HTTPException(status_code=404, detail="Agent execution not found for completion")
        return await self.get_agent_execution_trace(db, organization, ae.id)

    async def _turn_memory_sections(self, db: AsyncSession, rows, ae_ids, viewer_id: Optional[str]) -> dict:
        """Per-turn memory activity. Text only when the viewer owns the memory
        (the turn's user); admins and everyone else see handles/counts."""
        from app.models.memory_entry import MemoryEntry
        from app.schemas.agent_execution_trace_schema import TurnMemorySchema, TurnMemoryItemSchema

        memory_tools = ("create_memory", "edit_memory", "search_memory")
        tool_rows: dict[str, list] = {}
        if ae_ids:
            q = (
                select(ToolExecution)
                .where(ToolExecution.agent_execution_id.in_(ae_ids), ToolExecution.tool_name.in_(memory_tools))
                .order_by(ToolExecution.created_at.asc())
            )
            for te in (await db.execute(q)).scalars().all():
                tool_rows.setdefault(str(te.agent_execution_id), []).append(te)

        # Entry texts, loaded only for turns the viewer owns.
        owned_ids: set[str] = set()
        for r in rows:
            mc = r.memory_context_json if isinstance(r.memory_context_json, dict) else {}
            if viewer_id and r.ae_user_id and str(r.ae_user_id) == str(viewer_id):
                for it in (mc.get("injection") or {}).get("injected") or []:
                    if it.get("id"):
                        owned_ids.add(str(it["id"]))
        texts: dict[str, str] = {}
        if owned_ids:
            q = select(MemoryEntry.id, MemoryEntry.text).where(
                MemoryEntry.id.in_(list(owned_ids)), MemoryEntry.user_id == str(viewer_id)
            )
            texts = {str(i): (t or "") for i, t in (await db.execute(q)).all()}

        out: dict[str, TurnMemorySchema] = {}
        for r in rows:
            ae = str(r.ae_id)
            mc = r.memory_context_json if isinstance(r.memory_context_json, dict) else {}
            tes = tool_rows.get(ae, [])
            if not mc and not tes:
                continue
            owner = bool(viewer_id and r.ae_user_id and str(r.ae_user_id) == str(viewer_id))
            inj = mc.get("injection") or {}
            mem = TurnMemorySchema(
                owner_view=owner,
                chars=int(inj.get("chars") or 0),
                total_entries=int(inj.get("total_entries") or 0),
                hidden=int(inj.get("hidden") or 0),
            )
            for it in inj.get("injected") or []:
                mem.injected.append(TurnMemoryItemSchema(
                    handle=it.get("handle"), dated=it.get("dated"), tier=it.get("tier"),
                    text=texts.get(str(it.get("id"))) if owner else None,
                ))
            for te in tes:
                args = te.arguments_json if isinstance(te.arguments_json, dict) else {}
                res = te.result_json if isinstance(te.result_json, dict) else {}
                text = None
                if owner:
                    text = args.get("text") or args.get("query") or None
                mem.tool_calls.append(TurnMemoryItemSchema(
                    tool=te.tool_name, action=args.get("action"),
                    handle=res.get("handle") or args.get("handle"),
                    dated=bool(args.get("date")) if te.tool_name == "create_memory" else None,
                    success=bool(te.success), text=text,
                ))
            for ref in mc.get("refusals") or []:
                mem.refusals.append(TurnMemoryItemSchema(
                    tool=ref.get("tool"), code=ref.get("code"), handle=ref.get("handle"),
                    text=ref.get("text") if owner else None,
                ))
            out[ae] = mem
        return out

    async def get_report_conversation(
        self,
        db: AsyncSession,
        organization: Organization,
        report_id: str,
        viewer_id: Optional[str] = None,
        visible_run_ids: Optional[set] = None,
        revealed_run_ids: Optional[set] = None,
    ) -> ConversationTraceResponse:
        """Return a whole report conversation as ordered user→assistant turns.

        ``visible_run_ids`` (None = all) limits the turns to those a scoped
        agent manager may see (ConsoleScope.visible_run_ids). Every per-turn
        detail below is derived from the kept rows; ``hidden_turns`` says how
        many were withheld so the modal can say so instead of pretending the
        conversation ended.

        Each turn carries diagnosis badges (status, tool counts, feedback,
        scores, duration) so the conversation-first trace modal can render the
        full thread; the per-turn trace is lazy-loaded on selection via the
        existing agent_execution trace endpoint.
        """

        # Report (scoped to org) for header metadata.
        report_q = select(Report).where(
            Report.id == report_id,
            Report.organization_id == organization.id,
        )
        report = (await db.execute(report_q)).scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # Every agent execution in the report = one assistant turn. Join the
        # system completion and its parent user completion (which holds the
        # prompt text and the AI scores).
        SystemCompletion = aliased(Completion)
        UserCompletion = aliased(Completion)
        rows_q = (
            select(
                AgentExecution.id.label('ae_id'),
                AgentExecution.completion_id.label('completion_id'),
                AgentExecution.status.label('ae_status'),
                AgentExecution.total_duration_ms.label('total_duration_ms'),
                AgentExecution.created_at.label('created_at'),
                AgentExecution.user_id.label('ae_user_id'),
                AgentExecution.memory_context_json.label('memory_context_json'),
                AgentExecution.parent_agent_execution_id.label('parent_ae_id'),
                AgentExecution.parent_tool_execution_id.label('parent_te_id'),
                AgentExecution.content_private.label('content_private'),
                SystemCompletion.completion.label('assistant_completion'),
                UserCompletion.id.label('user_completion_id'),
                UserCompletion.prompt.label('user_prompt'),
                UserCompletion.role.label('user_role'),
                UserCompletion.trigger_source.label('trigger_source'),
                UserCompletion.external_platform.label('external_platform'),
                UserCompletion.instructions_effectiveness.label('instructions_effectiveness'),
                UserCompletion.context_effectiveness.label('context_effectiveness'),
                UserCompletion.response_score.label('response_score'),
                UserCompletion.judge_json.label('judge_json'),
            )
            .select_from(AgentExecution)
            .outerjoin(SystemCompletion, SystemCompletion.id == AgentExecution.completion_id)
            .outerjoin(UserCompletion, UserCompletion.id == SystemCompletion.parent_id)
            .where(
                AgentExecution.report_id == report_id,
                AgentExecution.organization_id == organization.id,
            )
            .order_by(AgentExecution.created_at.asc())
        )
        rows = (await db.execute(rows_q)).all()
        hidden_turns = 0
        if visible_run_ids is not None:
            keep = {str(r) for r in visible_run_ids}
            # A sub-agent child is part of the run that launched it: whoever
            # may see the parent run sees its children (rows are ascending,
            # so a parent is always decided before its children).
            for r in rows:
                if r.parent_ae_id and str(r.parent_ae_id) in keep:
                    keep.add(str(r.ae_id))
            hidden_turns = sum(1 for r in rows if str(r.ae_id) not in keep and not r.parent_ae_id)
            rows = [r for r in rows if str(r.ae_id) in keep]

        ae_ids = [r.ae_id for r in rows]
        completion_ids = [r.completion_id for r in rows if r.completion_id]

        # Turns that used a private connection and belong to someone else: the
        # turn stays in the thread with its badges; its content is withheld
        # (app/services/private_content.py). ``revealed_run_ids`` are the ones
        # an audited reveal opened for this request.
        from app.services import private_content
        revealed = {str(r) for r in revealed_run_ids or ()}
        withheld_ae = {
            str(r.ae_id) for r in rows
            if str(r.ae_id) not in revealed and private_content.is_hidden(r.content_private, r.ae_user_id, viewer_id)
        }
        content_ae_ids = [a for a in ae_ids if str(a) not in withheld_ae]

        # Rendered blocks per AE for the chat-style left pane.
        blocks_by_ae: dict[str, list] = {str(a): [] for a in ae_ids}
        if content_ae_ids:
            blocks_q = (
                select(CompletionBlock)
                .where(CompletionBlock.agent_execution_id.in_(content_ae_ids))
                .order_by(CompletionBlock.block_index.asc())
            )
            for b in (await db.execute(blocks_q)).scalars().all():
                lst = blocks_by_ae.get(str(b.agent_execution_id))
                if lst is not None:
                    lst.append(await serialize_block_v2(db, b))
            await mark_failed_outcomes(db, [blk for lst in blocks_by_ae.values() for blk in lst])

        # Tool counts + ordered tool names per AE.
        te_counts = {str(a): {'total': 0, 'success': 0, 'failed': 0} for a in ae_ids}
        ae_tool_names: dict[str, List[str]] = {str(a): [] for a in ae_ids}
        ae_step_titles: dict[str, List[str]] = {str(a): [] for a in ae_ids}
        if ae_ids:
            te_q = (
                select(
                    ToolExecution.agent_execution_id,
                    func.count(ToolExecution.id).label('cnt'),
                    func.sum(func.cast(ToolExecution.success, Integer)).label('success_cnt'),
                )
                .where(ToolExecution.agent_execution_id.in_(ae_ids))
                .group_by(ToolExecution.agent_execution_id)
            )
            for ae_id, cnt, success_cnt in (await db.execute(te_q)).all():
                total = int(cnt or 0)
                successes = int(success_cnt or 0)
                te_counts[str(ae_id)] = {
                    'total': total,
                    'success': successes,
                    'failed': max(total - successes, 0),
                }

            _skip_tools = {
                'list_agent_executions', 'search_instructions', 'edit_instruction',
                'create_instruction', 'run_eval', 'search_evals', 'create_eval',
            }
            tn_q = (
                select(ToolExecution.agent_execution_id, ToolExecution.tool_name)
                .where(ToolExecution.agent_execution_id.in_(ae_ids))
                .order_by(ToolExecution.agent_execution_id.asc(), ToolExecution.created_at.asc())
            )
            for ae_id, tname in (await db.execute(tn_q)).all():
                if tname and tname not in _skip_tools:
                    lst = ae_tool_names.get(str(ae_id))
                    if lst is not None and tname not in lst:
                        lst.append(tname)

            te_step_q = (
                select(ToolExecution.agent_execution_id, Step.title)
                .join(Step, Step.id == ToolExecution.created_step_id)
                .where(ToolExecution.agent_execution_id.in_(content_ae_ids or [""]))
                .order_by(ToolExecution.agent_execution_id.asc(), Step.created_at.asc())
            )
            for ae_id, step_title in (await db.execute(te_step_q)).all():
                lst = ae_step_titles.get(str(ae_id))
                if lst is not None and step_title and step_title not in lst:
                    lst.append(step_title)

        # Per-turn LLM usage from the quota pipeline. The agent's
        # UsageLimitContext writes one usage_events row per metric per run,
        # keyed by source_ref_id = head (user) completion id, covering every
        # LLM call in the run (planner + tool codegen). Only recorded on
        # instances licensed for usage_limits — the map stays empty elsewhere
        # and turns fall back to the planner-only token_usage_json in the UI.
        _METRIC_LLM_TOKENS = "llm_tokens"
        _METRIC_LLM_COST = "llm_cost_micro_usd"
        turn_usage: dict[str, dict[str, int]] = {}
        user_completion_ids = [str(r.user_completion_id) for r in rows if r.user_completion_id]
        if user_completion_ids:
            ue_q = (
                select(
                    UsageEvent.source_ref_id,
                    UsageEvent.metric,
                    func.coalesce(func.sum(UsageEvent.amount), 0),
                )
                .where(
                    UsageEvent.organization_id == organization.id,
                    UsageEvent.source == 'agent',
                    UsageEvent.source_ref_id.in_(user_completion_ids),
                    UsageEvent.metric.in_([_METRIC_LLM_TOKENS, _METRIC_LLM_COST]),
                )
                .group_by(UsageEvent.source_ref_id, UsageEvent.metric)
            )
            for ref_id, metric, amount in (await db.execute(ue_q)).all():
                turn_usage.setdefault(str(ref_id), {})[metric] = int(amount or 0)

        # Most recent feedback per system completion.
        feedback_map: dict[str, dict] = {}
        if completion_ids:
            fb_q = (
                select(
                    CompletionFeedback.completion_id,
                    CompletionFeedback.direction,
                    CompletionFeedback.message,
                )
                .where(CompletionFeedback.completion_id.in_(completion_ids))
                .order_by(CompletionFeedback.completion_id.asc(), CompletionFeedback.created_at.desc())
            )
            for cid, direction, message in (await db.execute(fb_q)).all():
                scid = str(cid)
                if scid not in feedback_map:
                    status = 'positive' if (direction or 0) > 0 else ('negative' if (direction or 0) < 0 else 'none')
                    feedback_map[scid] = {
                        'direction': int(direction or 0),
                        'status': status,
                        'message': message,
                    }

        import re as _re

        def _text(value) -> str:
            if isinstance(value, dict):
                return str(value.get('content') or value.get('text') or '')
            return str(value or '')

        # Assistant content is the serialized block stream with planning headers
        # like "**🧠 Planning (action) → create_data ✗**". For the conversation
        # rail we want the clean final-answer prose: drop the headers/emojis and
        # keep the text after the last planning marker.
        _planning_header = _re.compile(r"\*\*[^\n*]*Planning[^\n*]*\*\*")
        _emoji = _re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002190-\U000021FF\U00002300-\U000023FF]")

        def _clean_answer(value) -> str:
            text = _text(value)
            if not text:
                return ''
            parts = _planning_header.split(text)
            tail = parts[-1] if parts else text
            if not tail.strip() and len(parts) > 1:
                tail = parts[-2]
            tail = _emoji.sub('', tail)
            tail = _re.sub(r'[*_`#>]', '', tail)
            tail = _re.sub(r'\s+', ' ', tail).strip()
            return tail

        checkins = await self._report_checkins(db, organization, str(report.id))
        if visible_run_ids is not None:
            # A check-in belongs to the run it triggered; one we can't tie to a
            # visible run may carry a hidden turn's findings.
            kept_completions = {str(r.completion_id) for r in rows if r.completion_id}
            checkins = [c for c in checkins if c.run_completion_id and str(c.run_completion_id) in kept_completions]
        if withheld_ae:
            # A check-in's note and reasons quote the turn they follow.
            open_completions = {str(r.completion_id) for r in rows
                                if r.completion_id and str(r.ae_id) not in withheld_ae}
            checkins = [c for c in checkins if c.run_completion_id and str(c.run_completion_id) in open_completions]
        checkin_by_run = {c.run_completion_id: c.id for c in checkins if c.run_completion_id}
        memory_by_ae = await self._turn_memory_sections(db, rows, ae_ids, viewer_id)

        sub_agent_by_ae, wave_by_turn = await self._sub_agent_links(db, str(report.id), rows)

        from app.core.decision_visibility import decision_detail_visible
        from app.services.run_judge_service import judgements_for_trace
        judgements = await judgements_for_trace(
            db, organization.id, ae_ids, withheld=withheld_ae, decision_detail=decision_detail_visible())

        turns: List[ConversationTurnSchema] = []
        failed_turns = 0
        negative_feedback_turns = 0
        sub_agent_runs = 0
        for r in rows:
            counts = te_counts.get(str(r.ae_id), {'total': 0, 'success': 0, 'failed': 0})
            fb = feedback_map.get(str(r.completion_id), {'direction': 0, 'status': 'none', 'message': None})
            usage = turn_usage.get(str(r.user_completion_id), {}) if r.user_completion_id else {}
            turn_llm_tokens = usage.get(_METRIC_LLM_TOKENS) or None
            _cost_micro = usage.get(_METRIC_LLM_COST) or 0
            turn_llm_cost_usd = round(_cost_micro / 1_000_000, 6) if _cost_micro else None
            # A turn is an error when the run itself failed (planner retries
            # exhausted, step limit, crash). A tool that failed inside an
            # otherwise completed turn is reported by total_failed_tools; it
            # used to flip the whole turn to 'error', so a parent that launched
            # a wave and the one child that finished both read as failures.
            derived_status = r.ae_status or 'success'
            if r.parent_ae_id:
                # A sub-agent child run: nested under its parent turn in the
                # modal, counted on its own, never as a turn or a failed turn.
                sub_agent_runs += 1
            elif derived_status == 'error':
                failed_turns += 1
            if fb['status'] == 'negative':
                negative_feedback_turns += 1

            withheld = str(r.ae_id) in withheld_ae
            judgement = judgements.get(str(r.ae_id))
            # The earlier judge's three scores; the current one has `judgement`.
            judge = r.judge_json if isinstance(r.judge_json, dict) and "version" not in r.judge_json else None
            turns.append(ConversationTurnSchema(
                content_withheld=withheld,
                user_completion_id=str(r.user_completion_id) if r.user_completion_id else None,
                user_prompt=None if withheld else _text(r.user_prompt)[:2000],
                role=r.user_role or 'user',
                trigger_source=r.trigger_source,
                checkin_id=checkin_by_run.get(str(r.completion_id)) if r.completion_id else None,
                parent_agent_execution_id=str(r.parent_ae_id) if r.parent_ae_id else None,
                parent_tool_execution_id=str(r.parent_te_id) if r.parent_te_id else None,
                sub_agent=(private_content.withhold_sub_agent(sub_agent_by_ae.get(str(r.ae_id))) if withheld
                           else sub_agent_by_ae.get(str(r.ae_id))),
                sub_agent_wave_id=wave_by_turn.get(str(r.ae_id)),
                completion_id=str(r.completion_id) if r.completion_id else None,
                agent_execution_id=str(r.ae_id),
                assistant_content=None if withheld else _clean_answer(r.assistant_completion)[:2000],
                status=derived_status,
                total_tools=counts['total'],
                total_failed_tools=counts['failed'],
                total_successful_tools=counts['success'],
                tool_names=ae_tool_names.get(str(r.ae_id), [])[:6],
                step_titles=ae_step_titles.get(str(r.ae_id), [])[:6],
                feedback_status=fb['status'],
                feedback_direction=fb['direction'],
                feedback_message=None if withheld else fb.get('message'),
                instructions_effectiveness=r.instructions_effectiveness,
                context_effectiveness=r.context_effectiveness,
                response_score=r.response_score,
                judge=None if withheld else judge,
                judgement=judgement,
                total_duration_ms=r.total_duration_ms,
                llm_tokens=turn_llm_tokens,
                llm_cost_usd=turn_llm_cost_usd,
                created_at=r.created_at,
                completion_blocks=blocks_by_ae.get(str(r.ae_id), []),
                memory=memory_by_ae.get(str(r.ae_id)),
            ))

        # Conversation-level origin platform = first turn that carries one
        # (rows are ordered ascending by created_at). null = web UI.
        external_platform = next((r.external_platform for r in rows if r.external_platform), None)

        # LLM usage roll-up for the whole conversation. Usage records are
        # attributed per report (not per agent execution), so this is the one
        # place a trustworthy total exists. Older records predate attribution
        # and simply don't count here.
        #
        # Count only the turns' own work — the planner loop plus the tool calls
        # it makes — and drop background/observability scopes (judge grading,
        # follow-up/title generation, context compaction; see
        # _turn_usage_scope_clause). Without this a one-line question rolls up
        # the judge's full-context re-reads and reports 200k+ tokens.
        #
        # _row_total_tokens_expr keeps the sum from double-counting cache:
        # OpenAI/Azure already fold cache_read into prompt_tokens, so cache
        # tokens are only added for Anthropic (which reports them separately).
        usage_q = (
            select(
                func.coalesce(func.sum(_row_total_tokens_expr()), 0),
                func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0),
            )
            .where(
                LLMUsageRecord.report_id == str(report.id),
                _turn_usage_scope_clause(),
            )
        )
        if visible_run_ids is not None:
            # Partial view: only the shown turns' usage (records carry their
            # run id; older unattributed ones can't be placed and are left out).
            usage_q = usage_q.where(LLMUsageRecord.agent_execution_id.in_([str(a) for a in ae_ids] or [""]))
        usage_tokens, usage_cost = (await db.execute(usage_q)).one()
        total_llm_tokens = int(usage_tokens or 0) or None
        total_llm_cost_usd = round(float(usage_cost or 0), 6) or None

        # Header user = the report owner.
        owner_name = None
        owner_email = None
        if report.user_id:
            owner = (await db.execute(select(User).where(User.id == report.user_id))).scalar_one_or_none()
            if owner:
                owner_name = owner.name
                owner_email = owner.email

        return ConversationTraceResponse(
            report_id=str(report.id),
            # The title is written from the first prompt.
            report_title=None if withheld_ae else (report.title or ''),
            private_turns=sum(1 for r in rows if str(r.ae_id) in withheld_ae and not r.parent_ae_id),
            user_name=owner_name,
            user_email=owner_email,
            external_platform=external_platform,
            total_turns=len(turns) - sub_agent_runs,
            failed_turns=failed_turns,
            sub_agent_runs=sub_agent_runs,
            negative_feedback_turns=negative_feedback_turns,
            total_llm_tokens=total_llm_tokens,
            total_llm_cost_usd=total_llm_cost_usd,
            turns=turns,
            checkins=checkins,
            hidden_turns=hidden_turns,
        )

    async def _sub_agent_links(self, db: AsyncSession, report_id: str, rows) -> tuple[dict, dict]:
        """Sub-agent context for the conversation trace.

        Returns (brief per child agent-execution id, wave id per fan-in turn's
        agent-execution id). A brief carries what the modal shows for a child
        run without a second request: title, profile, wave and its order,
        goal, the context the parent passed, model, budget, status, exit
        reason, the record and the envelope.
        """
        from app.models.sub_agent import SubAgentRun, SubAgentWave
        child_ae_ids = [str(r.ae_id) for r in rows if r.parent_ae_id]
        fan_in_rows = [r for r in rows if r.trigger_source == 'sub_agent_wave']
        if not child_ae_ids and not fan_in_rows:
            return {}, {}
        waves = (await db.execute(
            select(SubAgentWave).where(SubAgentWave.report_id == report_id).order_by(SubAgentWave.created_at.asc())
        )).scalars().all()
        wave_number = {str(w.id): i + 1 for i, w in enumerate(waves)}
        briefs: dict = {}
        if child_ae_ids:
            runs = (await db.execute(
                select(SubAgentRun).where(SubAgentRun.report_id == report_id, SubAgentRun.child_execution_id.in_(child_ae_ids))
            )).scalars().all()
            for run in runs:
                rec = run.result_json or {}
                briefs[str(run.child_execution_id)] = {
                    "sub_agent_id": str(run.id), "title": run.title, "profile": run.profile,
                    "wave_id": str(run.wave_id), "wave_number": wave_number.get(str(run.wave_id)),
                    "wave_index": run.wave_index, "goal": run.goal, "context": run.context,
                    "model": run.model_name, "steps_used": run.steps_used, "max_steps": run.max_steps,
                    "status": run.status, "exit_reason": run.exit_reason,
                    "outcome": rec.get("outcome"), "confidence": rec.get("confidence"),
                    "synthesized": bool(rec.get("synthesized")),
                    "record": run.result_json, "envelope": run.envelope_json,
                    "report_note_id": run.report_note_id,
                    "started_at": run.started_at.isoformat() if run.started_at else None,
                    "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                }
        # Fan-in turns: the wave whose fan-in event this turn answers; else
        # the oldest fired wave not yet matched that fired before the turn.
        wave_by_turn: dict = {}
        by_fan_in = {str(w.fan_in_completion_id): w for w in waves if w.fan_in_completion_id}
        used: set = set()
        for r in fan_in_rows:
            w = by_fan_in.get(str(r.user_completion_id)) if r.user_completion_id else None
            if w is None:
                w = next((x for x in waves if str(x.id) not in used and x.fired_at and r.created_at and x.fired_at <= r.created_at), None)
            if w is not None:
                used.add(str(w.id))
                wave_by_turn[str(r.ae_id)] = str(w.id)
        return briefs, wave_by_turn

    async def _report_checkins(self, db: AsyncSession, organization: Organization, report_id: str) -> list:
        """Every agent check-in row for the report, with planner/judge LLM usage
        (llm_usage_records scoped checkin_planner / checkin_judge, keyed by the
        check-in id)."""
        from app.models.agent_checkin import AgentCheckin
        from app.schemas.agent_execution_trace_schema import CheckinTraceSchema

        rows = (await db.execute(
            select(AgentCheckin).where(
                AgentCheckin.report_id == report_id,
                AgentCheckin.organization_id == str(organization.id),
                AgentCheckin.deleted_at.is_(None),
            ).order_by(AgentCheckin.created_at.asc())
        )).scalars().all()
        if not rows:
            return []
        ids = [str(r.id) for r in rows]
        usage: dict = {}
        uq = (
            select(
                LLMUsageRecord.scope_ref_id,
                LLMUsageRecord.scope,
                func.coalesce(func.sum(_row_total_tokens_expr()), 0),
                func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0),
            )
            .where(
                LLMUsageRecord.scope.in_(("checkin_planner", "checkin_judge")),
                LLMUsageRecord.scope_ref_id.in_(ids),
            )
            .group_by(LLMUsageRecord.scope_ref_id, LLMUsageRecord.scope)
        )
        for ref_id, scope, tokens, cost in (await db.execute(uq)).all():
            usage[(str(ref_id), scope)] = (int(tokens or 0) or None, round(float(cost or 0), 6) or None)
        out = []
        for r in rows:
            p_tok, p_cost = usage.get((str(r.id), "checkin_planner"), (None, None))
            j_tok, j_cost = usage.get((str(r.id), "checkin_judge"), (None, None))
            out.append(CheckinTraceSchema(
                id=str(r.id), status=r.status, status_reason=r.status_reason,
                source_completion_id=r.source_completion_id, run_completion_id=r.run_completion_id,
                note=r.note, plan_reason=r.plan_reason, due_at=r.due_at,
                judge_decision=r.judge_decision, judge_reason=r.judge_reason, judge_focus=r.judge_focus,
                judged_at=r.judged_at, notified=bool(r.notified), notify_subject=r.notify_subject,
                sent_at=r.sent_at,
                planner_llm_tokens=p_tok, planner_llm_cost_usd=p_cost,
                judge_llm_tokens=j_tok, judge_llm_cost_usd=j_cost,
                created_at=r.created_at,
            ))
        return out

    async def _search_encrypted_prompts(self, db: AsyncSession, organization_id, search: str) -> list[str]:
        """Ids of *encrypted* user completions whose prompt contains ``search``.

        get_agent_execution_summaries ILIKEs over Completion.prompt cast to
        text; a row stored as a ciphertext envelope (enterprise
        data_encryption) never matches that way. Only enveloped rows are
        hydrated here — the column type decrypts them — and tested with the
        same case-insensitive substring rule over the serialized JSON. On an
        instance that has never encrypted this selects nothing.
        """
        from app.ee.encryption import envelope_marker_expr
        from app.models.report import Report

        rows = (await db.execute(
            select(Completion.id, Completion.prompt)
            .join(Report, Report.id == Completion.report_id)
            .where(
                Report.organization_id == organization_id,
                envelope_marker_expr(Completion.prompt),
            )
        )).all()
        needle = search.lower()
        hits: list[str] = []
        for cid, prompt in rows:
            if prompt is None:
                continue
            try:
                haystack = json.dumps(prompt, ensure_ascii=False)
            except (TypeError, ValueError):
                haystack = str(prompt)
            if needle in haystack.lower():
                hits.append(str(cid))
        return hits

    async def get_agent_execution_summaries(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams,
        page: int = 1,
        page_size: int = 20,
        issue_filter: Optional[str] = None,
        tool_name: Optional[str] = None,
        prompt_search: Optional[str] = None,
        security_data_source_ids: Optional[list] = None,
    ) -> AgentExecutionSummariesResponse:
        """Aggregate agent executions joined with completion, feedback, tool counts, and report/user metadata."""
        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        parsed_user_ids = self._parse_user_ids(params.user_ids)
        from app.services import private_content
        viewer_id = getattr(params, "_viewer_id", None)

        base_query = (
            select(
                AgentExecution.id.label('ae_id'),
                AgentExecution.created_at.label('created_at'),
                AgentExecution.status.label('ae_status'),
                AgentExecution.error_json.label('error_json'),
                AgentExecution.completion_id.label('completion_id'),
                AgentExecution.user_id.label('ae_user_id'),
                AgentExecution.report_id.label('report_id'),
                AgentExecution.content_private.label('content_private'),
                func.coalesce(User.name, 'Unknown User').label('user_name'),
                func.coalesce(User.email, '').label('user_email'),
                func.coalesce(Report.title, '').label('report_title')
            )
            .select_from(AgentExecution)
            .outerjoin(User, User.id == AgentExecution.user_id)
            .outerjoin(Report, Report.id == AgentExecution.report_id and Report.report_type == 'regular')
            .where(
                AgentExecution.organization_id == organization.id,
                AgentExecution.created_at >= start_date,
                AgentExecution.created_at <= end_date
            )
            .order_by(AgentExecution.created_at.desc())
        )

        if security_data_source_ids is not None and params.scope_data_source_ids is None:
            params = params.model_copy()
            params._folder_report_ids = []
        reports_in_scope = self._reports_in_scope(params, run_level=True)
        if reports_in_scope is not None:
            base_query = base_query.where(AgentExecution.report_id.in_(reports_in_scope))

        # Apply user filter if specified
        if parsed_user_ids:
            base_query = base_query.where(AgentExecution.user_id.in_(parsed_user_ids))

        # Security boundary: runs that reached ONLY agents the caller manages,
        # with no earlier turn in the report that reached another one.
        # `params.scope_data_source_ids` covers HTTP callers (set by
        # ConsoleScope); `security_data_source_ids` is the equivalent for
        # in-process callers such as the training agent's list tool.
        scope_ids = security_data_source_ids
        if scope_ids is None and params.scope_data_source_ids is not None:
            scope_ids = self._scope_ids(params)
        if scope_ids is not None:
            base_query = base_query.where(AgentExecution.id.in_(visible_runs(scope_ids)))

        total_q = select(func.count()).select_from(base_query.subquery())
        total_res = await db.execute(total_q)
        total_items = int(total_res.scalar() or 0)

        # Apply filters if specified
        if issue_filter == 'negative_feedback':
            # Filter to agent executions with negative feedback
            base_query = base_query.join(
                CompletionFeedback, CompletionFeedback.completion_id == AgentExecution.completion_id
            ).where(CompletionFeedback.direction == -1)
        elif issue_filter in ('code_errors', 'failed_queries'):
            # Filter to agent executions with failed create_data tools
            failed_te_subquery = (
                select(ToolExecution.agent_execution_id)
                .where(
                    ToolExecution.tool_name == 'create_data',
                    ToolExecution.success == False
                )
            )
            base_query = base_query.where(AgentExecution.id.in_(failed_te_subquery))
        elif issue_filter == 'low_confidence':
            # Filter to agent executions with low response_score (< 3 on 1-5 scale)
            # Scores are on the parent user completion, not the system completion
            # AgentExecution.completion_id -> system_completion -> parent_id -> user_completion (has scores)
            from sqlalchemy.orm import aliased
            SystemCompletion = aliased(Completion)
            UserCompletion = aliased(Completion)
            base_query = base_query.join(
                SystemCompletion, SystemCompletion.id == AgentExecution.completion_id
            ).join(
                UserCompletion, UserCompletion.id == SystemCompletion.parent_id
            ).where(
                UserCompletion.response_score.isnot(None),
                UserCompletion.response_score < 3
            )
        elif issue_filter == 'low_instruction_coverage':
            # Filter to agent executions with low instructions_effectiveness (< 3 on 1-5 scale)
            # Scores are on the parent user completion, not the system completion
            from sqlalchemy.orm import aliased
            SystemCompletion = aliased(Completion)
            UserCompletion = aliased(Completion)
            base_query = base_query.join(
                SystemCompletion, SystemCompletion.id == AgentExecution.completion_id
            ).join(
                UserCompletion, UserCompletion.id == SystemCompletion.parent_id
            ).where(
                UserCompletion.instructions_effectiveness.isnot(None),
                UserCompletion.instructions_effectiveness < 3
            )

        # Filter by specific tool name invoked within the execution
        if tool_name:
            tool_ae_subquery = (
                select(ToolExecution.agent_execution_id)
                .where(ToolExecution.tool_name == tool_name)
            )
            base_query = base_query.where(AgentExecution.id.in_(tool_ae_subquery))

        # Keyword search against user prompt text
        if prompt_search:
            from sqlalchemy import Text, cast as sa_cast
            from sqlalchemy.orm import aliased
            PromptSystemCompletion = aliased(Completion)
            PromptUserCompletion = aliased(Completion)
            prompt_match = sa_cast(PromptUserCompletion.prompt, Text).ilike(f'%{prompt_search}%')
            # Prompts written under enterprise data_encryption are ciphertext
            # in SQL, so the ILIKE cannot see them; match those in Python.
            encrypted_hits = await self._search_encrypted_prompts(db, organization.id, prompt_search)
            if encrypted_hits:
                prompt_match = or_(prompt_match, PromptUserCompletion.id.in_(encrypted_hits))
            base_query = (
                base_query
                .join(PromptSystemCompletion, PromptSystemCompletion.id == AgentExecution.completion_id, isouter=True)
                .join(PromptUserCompletion, PromptUserCompletion.id == PromptSystemCompletion.parent_id, isouter=True)
                # A prompt private to someone else never answers a search.
                .where(prompt_match, private_content.visible_clause(viewer_id, AgentExecution))
            )

        # Recalculate total with filters
        total_q = select(func.count()).select_from(base_query.subquery())
        total_res = await db.execute(total_q)
        total_items = int(total_res.scalar() or 0)

        q = base_query.limit(page_size).offset((page - 1) * page_size)
        res = await db.execute(q)
        rows = res.all()

        if not rows:
            return AgentExecutionSummariesResponse(
                items=[],
                total_items=total_items,
                date_range=DateRange(start=start_date.isoformat(), end=end_date.isoformat())
            )

        ae_ids = [r.ae_id for r in rows]
        completion_ids = [r.completion_id for r in rows if r.completion_id]
        report_ids = [r.report_id for r in rows if r.report_id]

        # Prompts for completions - get from parent user completion, not system completion
        prompts: dict[str, str] = {}
        # Origin platform per completion, also from the parent user completion.
        platforms: dict[str, str] = {}
        if completion_ids:
            # Get system completions and their parent_ids
            system_completions_q = select(Completion.id, Completion.parent_id).where(Completion.id.in_(completion_ids))
            system_completions_res = await db.execute(system_completions_q)
            system_completions = system_completions_res.all()

            # Collect parent completion IDs
            parent_ids = [sc.parent_id for sc in system_completions if sc.parent_id]

            # Get prompts + origin platform from parent user completions
            if parent_ids:
                prompt_q = select(Completion.id, Completion.prompt, Completion.external_platform).where(Completion.id.in_(parent_ids))
                pres = await db.execute(prompt_q)
                parent_prompts = {}
                parent_platforms = {}
                for cid, prompt, plat in pres.all():
                    parent_prompts[str(cid)] = prompt
                    parent_platforms[str(cid)] = plat

                # Map system completion IDs to their parent's prompts + platform
                for sc in system_completions:
                    if sc.parent_id and str(sc.parent_id) in parent_prompts:
                        prompt = parent_prompts[str(sc.parent_id)]
                        try:
                            if isinstance(prompt, dict):
                                prompts[str(sc.id)] = str(prompt.get('content') or prompt.get('text') or '')
                            else:
                                prompts[str(sc.id)] = str(prompt or '')
                        except Exception:
                            prompts[str(sc.id)] = ''
                        plat = parent_platforms.get(str(sc.parent_id))
                        if plat:
                            platforms[str(sc.id)] = plat

        # Tool execution counts per AE + distinct tool names (ordered by first invocation)
        te_counts = {str(ae_id): {'total': 0, 'success': 0, 'failed': 0} for ae_id in ae_ids}
        ae_tool_names: dict[str, List[str]] = {str(ae_id): [] for ae_id in ae_ids}
        if ae_ids:
            te_q = (
                select(
                    ToolExecution.agent_execution_id,
                    func.count(ToolExecution.id).label('cnt'),
                    func.sum(func.cast(ToolExecution.success, Integer)).label('success_cnt')
                )
                .where(ToolExecution.agent_execution_id.in_(ae_ids))
                .group_by(ToolExecution.agent_execution_id)
            )
            te_res = await db.execute(te_q)
            for ae_id, cnt, success_cnt in te_res.all():
                total = int(cnt or 0)
                successes = int(success_cnt or 0)
                failures = max(total - successes, 0)
                te_counts[str(ae_id)] = {'total': total, 'success': successes, 'failed': failures}

            # Distinct tool names per AE (ordered by first call, excluding internal/meta tools)
            _skip_tools = {'list_agent_executions', 'search_instructions', 'edit_instruction', 'create_instruction', 'run_eval', 'search_evals', 'create_eval'}
            tn_q = (
                select(ToolExecution.agent_execution_id, ToolExecution.tool_name)
                .where(ToolExecution.agent_execution_id.in_(ae_ids))
                .order_by(ToolExecution.agent_execution_id.asc(), ToolExecution.created_at.asc())
            )
            tn_res = await db.execute(tn_q)
            for ae_id, tname in tn_res.all():
                if tname and tname not in _skip_tools:
                    lst = ae_tool_names.get(str(ae_id))
                    if lst is not None and tname not in lst:
                        lst.append(tname)

        # Feedback per completion (most recent)
        feedback_map: dict[str, dict] = {}
        if completion_ids:
            fb_q = (
                select(
                    CompletionFeedback.completion_id,
                    CompletionFeedback.direction,
                    CompletionFeedback.created_at,
                    CompletionFeedback.message
                )
                .where(CompletionFeedback.completion_id.in_(completion_ids))
                .order_by(CompletionFeedback.completion_id.asc(), CompletionFeedback.created_at.desc())
            )
            fb_res = await db.execute(fb_q)
            for cid, direction, _, message in fb_res.all():
                scid = str(cid)
                if scid not in feedback_map:
                    status = 'positive' if (direction or 0) > 0 else ('negative' if (direction or 0) < 0 else 'none')
                    feedback_map[scid] = {
                        'direction': int(direction or 0),
                        'status': status,
                        'message': message
                    }

        # Head user prompt per report (fallback)
        head_prompts: dict[str, str] = {}
        # Step titles per AE via ToolExecution.created_step_id
        ae_step_titles: dict[str, List[str]] = {str(ae_id): [] for ae_id in ae_ids}
        if ae_ids:
            te_step_q = (
                select(ToolExecution.agent_execution_id, Step.title)
                .join(Step, Step.id == ToolExecution.created_step_id)
                .where(ToolExecution.agent_execution_id.in_(ae_ids))
                .order_by(ToolExecution.agent_execution_id.asc(), Step.created_at.asc())
            )
            te_step_res = await db.execute(te_step_q)
            for ae_id, step_title in te_step_res.all():
                lst = ae_step_titles.get(str(ae_id))
                if lst is not None and step_title:
                    # collect unique titles preserving order
                    if step_title not in lst:
                        lst.append(step_title)
        if report_ids:
            hp_q = (
                select(Completion.report_id, Completion.prompt, Completion.created_at)
                .where(Completion.report_id.in_(report_ids), Completion.role == 'user')
                .order_by(Completion.report_id.asc(), Completion.created_at.asc())
            )
            hp_res = await db.execute(hp_q)
            for rep_id, prompt, _ in hp_res.all():
                if rep_id not in head_prompts:
                    try:
                        if isinstance(prompt, dict):
                            head_prompts[str(rep_id)] = str(prompt.get('content') or prompt.get('text') or '')
                        else:
                            head_prompts[str(rep_id)] = str(prompt or '')
                    except Exception:
                        head_prompts[str(rep_id)] = ''

        items: List[AgentExecutionSummaryItem] = []
        for r in rows:
            counts = te_counts.get(str(r.ae_id), {'total': 0, 'success': 0, 'failed': 0})
            fb = feedback_map.get(str(r.completion_id), {'direction': 0, 'status': 'none'})
            prompt_text = prompts.get(str(r.completion_id), '')
            if not prompt_text or not str(prompt_text).strip():
                prompt_text = head_prompts.get(str(r.report_id), '')
            report_link = f"/reports/{r.report_id}" if r.report_id else None

            # Derive status: if any tool failed in this AE, mark as error
            # A turn is an error when the run itself failed (planner retries
            # exhausted, step limit, crash). A tool that failed inside an
            # otherwise completed turn is reported by total_failed_tools; it
            # used to flip the whole turn to 'error', so a parent that launched
            # a wave and the one child that finished both read as failures.
            derived_status = r.ae_status or 'success'
            withheld = private_content.is_hidden(r.content_private, r.ae_user_id, viewer_id)

            items.append(AgentExecutionSummaryItem(
                content_withheld=withheld,
                agent_execution_id=str(r.ae_id),
                created_at=r.created_at,
                completion_id=str(r.completion_id) if r.completion_id else None,
                prompt='' if withheld else (prompt_text or '')[:200],
                agent_execution_status=derived_status,
                error_json=None if withheld else r.error_json,
                total_tools=counts['total'],
                total_failed_tools=counts['failed'],
                total_successful_tools=counts['success'],
                feedback_status=fb['status'],
                feedback_direction=fb['direction'],
                feedback_message=None if withheld else fb.get('message'),
                step_titles=[] if withheld else ae_step_titles.get(str(r.ae_id), [])[:5],
                tool_names=ae_tool_names.get(str(r.ae_id), [])[:5],
                user_name=r.user_name,
                user_email=r.user_email,
                external_platform=platforms.get(str(r.completion_id)),
                report_id=str(r.report_id) if r.report_id else '',
                report_name='' if withheld else (r.report_title or ''),
                report_link=report_link
            ))

        return AgentExecutionSummariesResponse(
            items=items,
            total_items=total_items,
            date_range=DateRange(start=start_date.isoformat(), end=end_date.isoformat())
        )

    async def get_diagnosis_dashboard_metrics(
        self,
        db: AsyncSession,
        organization: Organization,
        params: MetricsQueryParams
    ) -> Dict[str, int]:
        """Get dashboard metrics for diagnosis page."""
        start_date, end_date = self._normalize_date_range(params.start_date, params.end_date, organization)
        parsed_user_ids = self._parse_user_ids(params.user_ids)

        # Build data source filter subquery if needed. Counts runs, so the
        # security scope applies per run (see _visible_runs).
        ds_filter_subquery = self._reports_in_scope(params, run_level=True)
        runs_in_scope = self._visible_runs(params)

        def apply_common_filters(query):
            if ds_filter_subquery is not None:
                query = query.where(AgentExecution.report_id.in_(ds_filter_subquery))
            if runs_in_scope is not None:
                query = query.where(AgentExecution.id.in_(runs_in_scope))
            if parsed_user_ids:
                query = query.where(AgentExecution.user_id.in_(parsed_user_ids))
            return query

        # Count failed queries (create_data tool failures - includes internal + MCP)
        failed_queries_query = (
            select(func.count(func.distinct(ToolExecution.agent_execution_id)))
            .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
            .where(
                AgentExecution.organization_id == organization.id,
                AgentExecution.created_at >= start_date,
                AgentExecution.created_at <= end_date,
                ToolExecution.tool_name == 'create_data',
                ToolExecution.success == False
            )
        )
        failed_queries_query = apply_common_filters(failed_queries_query)
        failed_queries_result = await db.execute(failed_queries_query)
        failed_queries = int(failed_queries_result.scalar() or 0)

        # Count negative feedback
        negative_feedback_query = (
            select(func.count(func.distinct(AgentExecution.id)))
            .join(CompletionFeedback, CompletionFeedback.completion_id == AgentExecution.completion_id)
            .where(
                AgentExecution.organization_id == organization.id,
                AgentExecution.created_at >= start_date,
                AgentExecution.created_at <= end_date,
                CompletionFeedback.direction == -1
            )
        )
        negative_feedback_query = apply_common_filters(negative_feedback_query)
        negative_feedback_result = await db.execute(negative_feedback_query)
        negative_feedback = int(negative_feedback_result.scalar() or 0)

        # Total agent executions
        total_query = (
            select(func.count(AgentExecution.id))
            .where(
                AgentExecution.organization_id == organization.id,
                AgentExecution.created_at >= start_date,
                AgentExecution.created_at <= end_date
            )
        )
        total_query = apply_common_filters(total_query)
        total_result = await db.execute(total_query)
        total_items = int(total_result.scalar() or 0)

        # Count low confidence (response_score < 3)
        # Scores are on the parent user completion, not the system completion
        # AgentExecution.completion_id -> system_completion -> parent_id -> user_completion (has scores)
        SystemCompletion = aliased(Completion)
        UserCompletion = aliased(Completion)
        low_confidence_query = (
            select(func.count(func.distinct(AgentExecution.id)))
            .join(SystemCompletion, SystemCompletion.id == AgentExecution.completion_id)
            .join(UserCompletion, UserCompletion.id == SystemCompletion.parent_id)
            .where(
                AgentExecution.organization_id == organization.id,
                AgentExecution.created_at >= start_date,
                AgentExecution.created_at <= end_date,
                UserCompletion.response_score.isnot(None),
                UserCompletion.response_score < 3
            )
        )
        low_confidence_query = apply_common_filters(low_confidence_query)
        low_confidence_result = await db.execute(low_confidence_query)
        low_confidence = int(low_confidence_result.scalar() or 0)

        # Count low instruction coverage (instructions_effectiveness < 3)
        # Use fresh aliases for the second query
        SystemCompletion2 = aliased(Completion)
        UserCompletion2 = aliased(Completion)
        low_instruction_coverage_query = (
            select(func.count(func.distinct(AgentExecution.id)))
            .join(SystemCompletion2, SystemCompletion2.id == AgentExecution.completion_id)
            .join(UserCompletion2, UserCompletion2.id == SystemCompletion2.parent_id)
            .where(
                AgentExecution.organization_id == organization.id,
                AgentExecution.created_at >= start_date,
                AgentExecution.created_at <= end_date,
                UserCompletion2.instructions_effectiveness.isnot(None),
                UserCompletion2.instructions_effectiveness < 3
            )
        )
        low_instruction_coverage_query = apply_common_filters(low_instruction_coverage_query)
        low_instruction_coverage_result = await db.execute(low_instruction_coverage_query)
        low_instruction_coverage = int(low_instruction_coverage_result.scalar() or 0)

        return {
            'failed_queries': failed_queries,
            'negative_feedback': negative_feedback,
            'code_errors': failed_queries,  # Same as failed queries (for backward compatibility)
            'total_items': total_items,
            'low_confidence': low_confidence,
            'low_instruction_coverage': low_instruction_coverage
        }
