import logging
from app.ai.llm.pii.context import pii_context
from app.ai.llm import LLM
from app.models.llm_model import LLMModel
from app.schemas.organization_settings_schema import OrganizationSettingsConfig
from app.services.usage_policy_service import UsageLimitContext
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Callable, Optional
import json
from app.schemas.ai.planner import PlannerInput
import asyncio

logger = logging.getLogger(__name__)


def judge_model_allowed(model) -> bool:
    """Whether the BACKGROUND scoring judge may run on this model.

    Gates agent_v2's per-completion judge scoring of live chat traffic. It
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

        Return a JSON object with the following fields:
        {{
            "passed": boolean,
            "reasoning": "Brief explanation of the pass/fail reason"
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
                return bool(result["passed"]), str(result.get("reasoning") or "")
        import logging
        logging.getLogger(__name__).warning(
            "Judge verdict unparseable (len=%d): %.500s", len(text), text
        )
        return None
        
        
    async def score_instructions_and_context(self, prompt, instructions_context, schemas, previous_messages) -> tuple[int, int, str]:
        """
        Score the relevance of instructions and context for the user's request.
        Returns (instructions_score, context_score) both 1-5 scale.
        """
        try:
            # Get organization instructions
            scoring_prompt = f"""
            You are an expert evaluator assessing the quality and relevance of instructions and context for a data analytics request.

            **USER'S REQUEST:**
            {prompt}

            **ORGANIZATION INSTRUCTIONS:**
            {pii_context(instructions_context)}

            **AVAILABLE SCHEMAS:**
            {pii_context(schemas)}

            **PREVIOUS MESSAGES:**
            {previous_messages if previous_messages else "No previous conversation"}

            **SCORING TASK:**
            Evaluate two aspects on a 1-5 scale where:
            - 1 = Poor/Irrelevant
            - 2 = Below Average
            - 3 = Average/Adequate
            - 4 = Good/Relevant
            - 5 = Excellent/Highly Relevant

            1. **Instructions Effectiveness (1-5)**: How well do the organization instructions help guide this specific user request? Consider:
               - If no need for instructions, the question is clear and the current context is sufficient, return 5

            2. **Context Effectiveness (1-5)**: How relevant and sufficient is the available context (schemas, memories, previous messages) for fulfilling this request? Consider:
               - Do the available data schemas contain the information needed?
               - Is there enough information to complete the request successfully?
               - If no need for special additional context, the question is clear and the current context is sufficient, return 5

            **OUTPUT FORMAT:**
            Return ONLY a JSON object with no additional text:
            {{
                "instructions_score": <1-5 integer>,
                "context_score": <1-5 integer>,
                "reasoning": "Brief explanation of both scores"
            }}
            """

            # Offload potentially blocking LLM call to a thread to avoid blocking the event loop
            response = await asyncio.to_thread(
                self.llm.inference, scoring_prompt, usage_scope="judge.instructions_context"
            )
            try:
                scores = json.loads(response)
                instructions_score = max(1, min(5, int(scores.get("instructions_score", 3))))
                context_score = max(1, min(5, int(scores.get("context_score", 3))))
                reasoning = str(scores.get("reasoning") or "").strip()
                return instructions_score, context_score, reasoning
            except (json.JSONDecodeError, ValueError, TypeError):


                # Fallback to default scores if JSON parsing fails
                return 3, 3, ""

        except Exception as e:
            logger.info(f"Error in score_instructions_and_context: {e}")
            return 3, 3, ""  # Default middle scores on error

    async def score_response_quality(self, original_prompt, messages_context, observation_data=None) -> tuple[int, str]:
        """
        Score the overall quality of the agent's response against the original user intent.
        Returns response_score 1-5 scale.
        """
        verdict = await self.judge_response(original_prompt, messages_context, observation_data=observation_data)
        return verdict["response_score"], verdict["reasoning"]

    async def judge_response(self, original_prompt, messages_context, observation_data=None) -> dict:
        """score_response_quality plus whether the request was answered.

        Returns {"response_score": 1-5, "reasoning": str, "answered": "answered" |
        "partial" | "unanswered" | None}. ``answered`` is None when the model
        did not say; monitoring then falls back to its rules.
        """
        try:
            # Include observation data if available
            observation_summary = ""
            if observation_data:
                observation_summary = f"""
                **FINAL RESULTS SUMMARY:**
                {observation_data}
                """

            scoring_prompt = f"""
            You are an expert evaluator assessing the quality of an AI agent's response to a user's data analytics request.

            **ORIGINAL USER REQUEST:**
            {original_prompt}

            **WHAT THE AGENT CREATED:**
            {observation_summary}

            **PREVIOUS MESSAGES:**
            {messages_context if messages_context else "No previous conversation"}

            **SCORING TASK:**
            Evaluate the overall response quality on a 1-5 scale where:
            - 1 = Poor: Failed to address the request, major errors, irrelevant output
            - 2 = Below Average: Partially addressed request, significant issues
            - 3 = Average: Adequately addressed request, minor issues
            - 4 = Good: Well addressed request, meets expectations
            - 5 = Excellent: Perfectly addressed request, exceeded expectations

            **EVALUATION CRITERIA:**
            1. **Completeness**: Did the agent fully address what the user asked for?
            2. **Accuracy**: Are the widgets/analysis appropriate for the request?
            3. **Data Quality**: Do the results contain meaningful, relevant data?
            4. **User Intent**: Does the output align with the user's apparent goals?
            5. **Execution Success**: Were the widgets successfully created and populated?

            **IMPORTANT:**
            - If the question was vague but the agent created a good response, return 4 or 5
            - If the question was clear but the agent created a bad response, return 1 or 2
            - If the question was clear and the agent created a good response, return 5


            **OUTPUT FORMAT:**
            Return ONLY a JSON object with no additional text:
            {{
                "response_score": <1-5 integer>,
                "answered": "answered" | "partial" | "unanswered",
                "reasoning": "Very brief explanation of the score"
            }}

            "answered" says whether the user got what they asked for, regardless of quality:
            "answered" = the request was answered; "partial" = only part of it, or with a caveat
            that a needed source failed; "unanswered" = no answer (e.g. "I could not find /
            retrieve this", an error, or only a clarifying question).
            """

            # Offload potentially blocking LLM call to a thread to avoid blocking the event loop
            response = await asyncio.to_thread(
                self.llm.inference, scoring_prompt, usage_scope="judge.response_quality"
            )

            try:
                score_data = json.loads(response)
                response_score = max(1, min(5, int(score_data.get("response_score", 3))))
                reasoning = str(score_data.get("reasoning") or "").strip()
                answered = str(score_data.get("answered") or "").strip().lower()
                return {"response_score": response_score, "reasoning": reasoning,
                        "answered": answered if answered in ("answered", "partial", "unanswered") else None}
            except (json.JSONDecodeError, ValueError, TypeError):
                # Fallback to default score if JSON parsing fails
                return {"response_score": 3, "reasoning": "", "answered": None}

        except Exception as e:
            logger.info(f"Error in score_response_quality: {e}")
            return {"response_score": 3, "reasoning": "", "answered": None}  # Default middle score on error

    # --------------------------------------------------------------
    # ContextHub helpers (AgentV2 integration)
    # --------------------------------------------------------------
    async def score_instructions_and_context_from_planner_input(self, planner_input: PlannerInput) -> tuple[int, int, str]:
        """Use the exact same context that PlannerV2 used (via PlannerInput)."""
        try:
            return await self.score_instructions_and_context(
                prompt=planner_input.user_message,
                instructions_context=planner_input.instructions,
                schemas=planner_input.schemas_excerpt,
                previous_messages=planner_input.messages_context,
            )
        except Exception:
            return 3, 3, ""

    async def score_response_quality_with_hub(self, original_prompt, context_hub) -> tuple[int, str]:
        """
        Convenience wrapper that pulls observation data from ContextHub for AgentV2.
        """
        try:
            observation_data = context_hub.observation_builder.to_dict()
            messages_context = await context_hub.get_messages_context(max_messages=20)

            return await self.score_response_quality(original_prompt, messages_context, observation_data=observation_data)
        except Exception:
            return 3, ""