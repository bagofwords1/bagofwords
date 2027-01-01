import logging
from app.ai.llm import LLM
from app.models.llm_model import LLMModel
from app.schemas.organization_settings_schema import OrganizationSettingsConfig
from app.services.usage_policy_service import UsageLimitContext
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Callable, Optional
import json
import asyncio

logger = logging.getLogger(__name__)


def judge_model_allowed(model) -> bool:
    """Whether the background judge of live answers may use this model unasked.

    The default choice for run_judge_service when the admin named no model. It
    only runs on an org's designated small-default model, and only when that
    model is distinct from the regular default. A small default is almost
    always set — provider creation marks the first enabled model as BOTH
    default and small default — so the flag alone doesn't prove the org has
    a separate small model. When the small default is the same row as the
    regular default it carries both flags, and scoring is skipped instead of
    billed to the org's only (big) model on every user prompt. The
    is_small_default check also covers resolution's silent fallback
    (get_default_model(is_small=True) returns the regular default when no
    small default exists).

    Explicitly-requested eval runs use eval_judge_model_allowed instead.
    """
    return (
        model is not None
        and bool(getattr(model, "is_small_default", False))
        and not bool(getattr(model, "is_default", False))
    )


def eval_judge_model_allowed(model) -> bool:
    """Whether the EVAL judge may run on this model.

    Eval runs are explicitly requested, so judge rules run on whatever model
    small-default resolution returns — including a small default that IS the
    regular default (single-model orgs) and resolution's fallback to the
    regular default. The strict judge_model_allowed gate here silently
    disabled every judge rule for single-model orgs; it remains in force
    only for the background scoring judge on live chat traffic.
    """
    return model is not None


class Judge:

    def __init__(
        self,
        model: LLMModel,
        organization_settings: OrganizationSettingsConfig,
        instruction_context_builder=None,
        usage_session_maker: Optional[Callable[[], AsyncSession]] = None,
        usage_context: Optional[UsageLimitContext] = None,
    ) -> None:
        self.llm = LLM(model, reasoning_effort="off", usage_session_maker=usage_session_maker, usage_context=usage_context)
        self.organization_settings = organization_settings
    
    async def judge_test_case(self, test_case_prompt: str, trace: any): 

        judge_prompt = f"""
        You are an expert evaluator assessing the quality and relevance of instructions and context for a data analytics request.

        **USER'S REQUEST:**
        {test_case_prompt}

        **TRACE:**
        {trace}

        **EVALUATION CRITERIA:**
        - The test case passed if the trace contains a valid response to the user's request.
        - The test case failed if the trace does not contain a valid response to the user's request.

        Work out the answer before you decide: compare the trace with what the request and its
        assertion ask for, then give the verdict that follows from that comparison.

        Return a JSON object with the following fields, in this order:
        {{
            "reasoning": "What the trace shows for and against, in one to three sentences",
            "passed": boolean, true only if your reasoning concludes the test case passed
        }}
        """

        # Models routinely wrap the verdict in ```json fences or lead with
        # prose, and occasionally emit malformed JSON. Parse leniently and
        # retry the inference once before declaring the judge unusable —
        # a parse failure here costs the CASE its verdict, not just the rule.
        for _attempt in range(2):
            response = await asyncio.to_thread(
                self.llm.inference, judge_prompt, usage_scope="judge.test_case"
            )
            result = self._parse_verdict(response)
            if result is not None:
                return result
        # None, not False: no verdict was given.
        return None, "Failed to parse response from the LLM"

    @staticmethod
    def _parse_verdict(response) -> Optional[tuple]:
        """Extract {"passed": bool, "reasoning": str} from a model reply.

        Accepts raw JSON, fenced JSON, or JSON embedded in prose. Returns
        None when no parseable verdict object is found.
        """
        if not isinstance(response, str) or not response.strip():
            return None
        text = response.strip()
        candidates = [text]
        # Fenced block(s)
        import re
        for m in re.finditer(r"```(?:json)?\s*(.*?)```", text, re.S):
            candidates.append(m.group(1).strip())
        # ALL top-level brace-balanced objects in the reply — the judge's
        # reasoning may quote JSON from the trace before the verdict object.
        depth = 0
        start = -1
        for i, ch in enumerate(text):
            if ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    candidates.append(text[start:i + 1])
                    start = -1
        for cand in candidates:
            try:
                result = json.loads(cand)
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if isinstance(result, dict) and "passed" in result:
                passed = result["passed"]
                if isinstance(passed, str):  # "false" is truthy
                    passed = passed.strip().lower() == "true"
                return bool(passed), str(result.get("reasoning") or "")
        import logging
        logging.getLogger(__name__).warning(
            "Judge verdict unparseable (len=%d): %.500s", len(text), text
        )
        return None
