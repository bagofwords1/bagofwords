from pydantic import BaseModel, Field
from typing import Optional, Dict, List

from app.schemas.base import UTCDatetime
from app.schemas.query_params import BoundedDatetime

class MetricsQueryParams(BaseModel):
    _folder_report_ids: Optional[list[str]] = None
    # Server-set with the scope: whose own conversations stay visible to them.
    _owner_id: Optional[str] = None
    # Server-set: who is asking, so a run private to someone else shows them
    # its metadata only (app/services/private_content.py).
    _viewer_id: Optional[str] = None
    start_date: Optional[BoundedDatetime] = Field(None, description="Start date for metrics query")
    end_date: Optional[BoundedDatetime] = Field(None, description="End date for metrics query")
    data_source_ids: Optional[str] = Field(None, description="Comma-separated data source IDs to filter by")
    user_ids: Optional[str] = Field(None, description="Comma-separated user IDs to filter by")
    # The caller's security scope, distinct from the agent filter above. None
    # means org-wide. Set by ConsoleScope.scoped_params on every request, which
    # overwrites whatever a client sent, so it is never caller-controlled — do
    # not read it as user input. Kept separate from `data_source_ids` because
    # the two carry different semantics: the filter is "runs involving any of
    # these agents", the scope is "reports drawing ONLY on agents I manage".
    scope_data_source_ids: Optional[str] = Field(
        None, exclude=True, description="Internal: caller's permitted data sources (server-set)"
    )

class SimpleMetrics(BaseModel):
    total_messages: int
    total_queries: int
    total_feedbacks: int
    accuracy: str
    instructions_coverage: str  # Rename from instructions_efficiency
    instructions_effectiveness: float  # New field for judge metrics
    context_effectiveness: float  # New field for judge metrics
    response_quality: float  # New field for judge metrics
    # Percent of judged answers that did everything asked, and of the answers an
    # instruction or explicit request applied to that followed it. None = nothing judged.
    task_completed: Optional[float] = None
    followed_instructions: Optional[float] = None
    active_users: int

class MetricsComparison(BaseModel):
    current: SimpleMetrics
    previous: SimpleMetrics
    changes: Dict[str, Dict[str, float]]  # {"metric_name": {"absolute": 10, "percentage": 25.0}}
    period_days: int

# New schemas for time-series data
class TimeSeriesPoint(BaseModel):
    date: str
    value: int

class TimeSeriesPointFloat(BaseModel):
    date: str
    value: float

class DateRange(BaseModel):
    start: str
    end: str

class ActivityMetrics(BaseModel):
    messages: List[TimeSeriesPoint]
    queries: List[TimeSeriesPoint]

class PerformanceMetrics(BaseModel):
    accuracy: List[TimeSeriesPointFloat]
    instructions_coverage: List[TimeSeriesPointFloat]  # Rename from instructions_efficiency
    instructions_effectiveness: List[TimeSeriesPointFloat]  # New judge metric
    context_effectiveness: List[TimeSeriesPointFloat]  # New judge metric
    response_quality: List[TimeSeriesPointFloat]  # New judge metric
    positive_feedback_rate: List[TimeSeriesPointFloat]
    # Only days with judged answers; no point means nothing was judged.
    task_completed: List[TimeSeriesPointFloat] = []
    followed_instructions: List[TimeSeriesPointFloat] = []
    # The first day the current judge scored an answer, when it is in the range
    # and an earlier judge scored answers before it: the two are not comparable.
    judge_changed_on: Optional[str] = None

class TimeSeriesMetrics(BaseModel):
    date_range: DateRange
    activity_metrics: ActivityMetrics
    performance_metrics: PerformanceMetrics

class TableUsageData(BaseModel):
    table_name: str
    usage_count: int
    database_name: Optional[str] = None

class TableUsageMetrics(BaseModel):
    top_tables: List[TableUsageData]
    total_queries_analyzed: int
    date_range: DateRange

class TableJoinData(BaseModel):
    table1: str
    table2: str
    join_count: int

class TableJoinsHeatmap(BaseModel):
    table_pairs: List[TableJoinData]
    unique_tables: List[str]
    total_queries_analyzed: int
    date_range: DateRange

# New: Tool usage metrics
class ToolUsageItem(BaseModel):
    tool_name: str
    label: str
    count: int

class ToolUsageMetrics(BaseModel):
    items: List[ToolUsageItem]
    date_range: DateRange

class LLMUsageItem(BaseModel):
    llm_model_id: str
    model_name: str
    model_id: str
    provider_type: str
    total_calls: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    # Of cache_creation_tokens, the share written under the 1-hour TTL (billed
    # at 2x rather than 1.25x). Reasoning tokens are a subset of
    # completion_tokens, billed at the output rate.
    cache_write_1h_tokens: int = 0
    reasoning_tokens: int = 0
    # Share of input tokens served from cache. None (not 0) when the model
    # family reports no cache telemetry at all — Gemini and non-Claude Bedrock
    # models — because 0% and "cannot be measured" are different answers and
    # rendering the second as the first reads as a broken cache.
    cache_hit_rate: Optional[float] = None
    total_tokens: int
    input_cost_usd: float
    output_cost_usd: float
    total_cost_usd: float

class RoutingSavings(BaseModel):
    """Auto model router impact for the selected range.

    ``savings_usd`` is baseline-priced tokens minus actual cost over calls made
    during routed runs (net of escalation overhead). ``routed_calls`` /
    ``routed_share`` describe how much traffic the router handled.
    """
    enabled: bool = False
    savings_usd: float = 0.0
    routed_calls: int = 0
    total_calls: int = 0
    # Upfront routing with a decision model: how many decision calls ran and
    # what they cost. ``savings_usd`` is already net of this cost.
    decision_calls: int = 0
    decision_cost_usd: float = 0.0
    routed_share: float = 0.0

class LLMUsageMetrics(BaseModel):
    items: List[LLMUsageItem]
    total_calls: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cache_read_tokens: int
    total_cache_creation_tokens: int
    total_cost_usd: float
    routing: RoutingSavings = RoutingSavings()
    date_range: DateRange

# Cost console — LLM spend broken down by a chosen dimension over time
class CostTimeSeriesPoint(BaseModel):
    # Period key: "YYYY-MM-DD" for granularity=day, "YYYY-MM" for month (UTC).
    date: str
    cost_usd: float
    tokens: int
    calls: int = 0

class CostBreakdownItem(BaseModel):
    key: str                 # stable id for the group (model/user/ds/group id, or provider/scope value)
    label: str               # human-readable display name
    sublabel: Optional[str] = None  # secondary line (e.g. user email, provider for a model)
    provider_type: Optional[str] = None  # set for model/provider rows so the UI can flag estimates
    total_calls: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    total_tokens: int
    input_cost_usd: float
    output_cost_usd: float
    total_cost_usd: float
    # Dense per-period spend for this row, on the same periods as
    # CostMetrics.timeseries. Only set when the request asks for item_series.
    series: Optional[List[CostTimeSeriesPoint]] = None

class CostMetrics(BaseModel):
    group_by: str            # one of: model | provider | user | data_source | group | scope
    granularity: str = "day"  # day | month — the bucket size of every series
    items: List[CostBreakdownItem]
    timeseries: List[CostTimeSeriesPoint]
    total_calls: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cache_read_tokens: int
    total_cache_creation_tokens: int
    total_tokens: int
    total_cost_usd: float
    has_estimated_provider: bool
    routing: RoutingSavings = RoutingSavings()
    date_range: DateRange

class CostBreakdownPage(BaseModel):
    group_by: str
    granularity: str = "day"
    items: List[CostBreakdownItem]  # highest spend first
    total_items: int                # rows matching the search, across all pages
    limit: Optional[int] = None     # None = every matching row
    offset: int = 0
    date_range: DateRange

class TopUserData(BaseModel):
    user_id: str
    name: str
    email: Optional[str] = None
    role: Optional[str] = None
    messages_count: int
    queries_count: int
    # Remove trend_percentage field

class TopUsersMetrics(BaseModel):
    top_users: List[TopUserData]
    total_users_analyzed: int
    date_range: DateRange

class RecentNegativeFeedbackData(BaseModel):
    id: str
    description: str
    user_name: str
    user_id: str
    completion_id: str
    prompt: Optional[str] = None
    created_at: UTCDatetime
    trace: Optional[str] = None  # For diagnosis link

class RecentNegativeFeedbackMetrics(BaseModel):
    recent_feedbacks: List[RecentNegativeFeedbackData]
    total_negative_feedbacks: int
    date_range: DateRange

# Diagnosis Schemas
class DiagnosisStepData(BaseModel):
    step_id: str
    step_title: str
    step_status: str
    step_code: Optional[str] = None
    step_data_model: Optional[Dict] = None
    created_at: UTCDatetime

class DiagnosisFeedbackData(BaseModel):
    feedback_id: str
    direction: int
    message: Optional[str] = None
    created_at: UTCDatetime

class DiagnosisItemData(BaseModel):
    id: str
    head_completion_id: str
    head_completion_prompt: str
    problematic_completion_id: str
    problematic_completion_content: Optional[str] = None
    user_id: str
    user_name: str
    user_email: Optional[str] = None
    report_id: str
    issue_type: str  # "failed_step", "negative_feedback", or "both"
    step_info: Optional[DiagnosisStepData] = None
    feedback_info: Optional[DiagnosisFeedbackData] = None
    created_at: UTCDatetime
    trace_url: Optional[str] = None

class DiagnosisMetrics(BaseModel):
    diagnosis_items: List[DiagnosisItemData]
    total_items: int
    total_queries_count: int
    failed_steps_count: int
    negative_feedback_count: int
    code_errors_count: int
    validation_errors_count: int
    date_range: DateRange

# Trace Schemas
class TraceCompletionData(BaseModel):
    completion_id: str
    role: str
    content: Optional[str] = None
    reasoning: Optional[str] = None
    created_at: UTCDatetime
    status: Optional[str] = None
    has_issue: bool = False
    issue_type: Optional[str] = None
    instructions_effectiveness: Optional[int] = None
    context_effectiveness: Optional[int] = None
    response_score: Optional[int] = None

class TraceStepData(BaseModel):
    step_id: str
    title: str
    status: str
    code: Optional[str] = None
    data_model: Optional[Dict] = None
    data: Optional[Dict] = None
    created_at: UTCDatetime
    completion_id: str
    has_issue: bool = False

class TraceFeedbackData(BaseModel):
    feedback_id: str
    direction: int
    message: Optional[str] = None
    created_at: UTCDatetime
    completion_id: str

class TraceData(BaseModel):
    report_id: str
    head_completion: TraceCompletionData
    completions: List[TraceCompletionData]
    steps: List[TraceStepData]
    feedbacks: List[TraceFeedbackData]
    issue_completion_id: str
    issue_type: str
    user_name: str
    user_email: Optional[str] = None

# Tool executions table (diagnosis)
class ToolExecutionDiagnosisItem(BaseModel):
    id: str
    created_at: UTCDatetime
    tool_name: str
    tool_action: Optional[str] = None
    status: str
    duration_ms: Optional[float] = None
    # Plan decision context
    plan_type: Optional[str] = None
    seq: Optional[int] = None
    loop_index: Optional[int] = None
    # Feedback joined via completion
    feedback_direction: Optional[int] = None
    feedback_message: Optional[str] = None
    # Related step
    step_id: Optional[str] = None
    step_title: Optional[str] = None
    step_status: Optional[str] = None

class ToolExecutionsDiagnosisResponse(BaseModel):
    items: List[ToolExecutionDiagnosisItem]
    total_items: int
    date_range: DateRange

# Agent executions summary
class AgentExecutionSummaryItem(BaseModel):
    agent_execution_id: str
    created_at: UTCDatetime
    completion_id: Optional[str] = None
    prompt: Optional[str] = None
    agent_execution_status: str
    error_json: Optional[Dict] = None
    total_tools: int
    total_failed_tools: int
    total_successful_tools: int
    feedback_status: Optional[str] = None  # "positive", "negative", or "none"
    feedback_direction: Optional[int] = None  # 1, -1, or 0
    feedback_message: Optional[str] = None
    step_titles: List[str] = []
    tool_names: List[str] = []
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    external_platform: Optional[str] = None  # 'slack', 'teams', 'email'; null = web UI
    report_id: str
    report_name: Optional[str] = None
    report_link: Optional[str] = None
    # The run used a private connection and belongs to someone else: prompt,
    # step titles and report name are withheld.
    content_withheld: bool = False

class AgentExecutionSummariesResponse(BaseModel):
    items: List[AgentExecutionSummaryItem]
    total_items: int
    date_range: DateRange