"""
Result JSON schemas for test runs.

Examples
--------
Pass example (rule_results aligned with TestCase.expectations_json.rules):
{
  "totals": { "total": 3, "passed": 3, "failed": 0, "duration_ms": 12450 },
  "rule_results": [
    { "ok": true },
    { "ok": true },
    { "ok": true }
  ]
}

Fail example (with evidence on failing rules):
{
  "totals": { "total": 4, "passed": 2, "failed": 2 },
  "rule_results": [
    { "ok": true },
    {
      "ok": false,
      "message": "Not all required columns are present",
      "actual": ["customer_id","first_name","last_name"],
      "evidence": { "type": "create_data", "occurrence": 1, "step_id": "step_123" }
    },
    {
      "ok": false,
      "message": "clarify called fewer times than required",
      "actual": 0,
      "evidence": { "type": "clarify" }
    },
    { "ok": true }
  ]
}
"""

from typing import Any, Dict, List, Optional, Literal
from pydantic import computed_field, BaseModel, Field
from datetime import datetime


class RuleEvidence(BaseModel):
    type: Literal["create_data", "clarify", "completion", "judge"]
    occurrence: Optional[int] = None
    step_id: Optional[str] = None
    # Optional free-form reasoning text, primarily for judge rules
    reasoning: Optional[str] = None


class RuleResult(BaseModel):
    ok: bool
    # Optional richer status for frontends that support tri-state rendering.
    # When present and equal to "skipped", consumers should not count it as pass/fail.
    status: Optional[Literal["pass", "fail", "skipped"]] = None
    message: Optional[str] = None
    actual: Optional[Any] = None
    evidence: Optional[RuleEvidence] = None


class TestResultTotals(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: Optional[int] = None
    # Agent-execution metadata (populated by the evaluator when available).
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    total_iterations: Optional[int] = None
    first_token_ms: Optional[int] = None
    thinking_ms: Optional[int] = None


class RuleSpec(BaseModel):
    """Snapshot of the expectations spec for this run/result."""
    spec_version: int = 1
    rules: List[Dict[str, Any]] = Field(default_factory=list)
    order_mode: Optional[str] = None


class TestResultJsonSchema(BaseModel):
    spec: RuleSpec
    totals: TestResultTotals
    rule_results: List[RuleResult] = Field(default_factory=list)  # index-aligned with spec.rules


# -------- Run status payloads (extracted from test_run_schema) --------
from app.schemas.test_suite_schema import TestRunSchema
from app.schemas.completion_v2_schema import CompletionV2Schema

# Result schema for single TestResult entity (API response)
class TestResultSchema(BaseModel):
    id: str
    run_id: str
    case_id: str
    # Resolved with the result, so a run still names a test that was deleted
    # since, or that the reader may not open.
    case_name: Optional[str] = None
    head_completion_id: str
    report_id: Optional[str] = None
    status: str
    failure_reason: Optional[str] = None
    agent_execution_id: Optional[str] = None
    result_json: Optional[TestResultJsonSchema] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

    @computed_field
    @property
    def unchecked(self) -> bool:
        """The case ended with status ``pass`` and no rule was judged (it has
        none, or all were skipped): nothing was verified. A reader of the API
        must not count it as passed; the app shows it as "No checks"."""
        from app.core.eval_results import nothing_judged

        totals = self.result_json.totals if self.result_json is not None else None
        if totals is not None and not isinstance(totals, dict):
            totals = totals.model_dump() if hasattr(totals, "model_dump") else dict(totals)
        return nothing_judged(self.status, totals)


class TestRunResultWithCompletions(BaseModel):
    result: 'TestResultSchema'
    report_id: str
    completions: List[CompletionV2Schema] = []

class TestRunStatusResponse(BaseModel):
    run: TestRunSchema
    results: List[TestRunResultWithCompletions]