"""Classification of provider errors — with an emphasis on quota exhaustion.

The fallback chain decides whether to substitute a model purely from the code
``classify`` returns, and it does so from a *string*: planner_v3 wraps the
provider exception as ``PlannerError(message=str(exc))`` and agent_v2
re-classifies ``Exception(err_msg)``. So the cases below are written the way
they actually reach that decision — the wrapped RuntimeError text, not a live
SDK exception object.

The distinction that matters most here is quota vs rate_limit: both usually
arrive as a 429, but a rate limit heals in seconds (retry it) and an exhausted
allowance does not heal at all (switch providers, don't retry).
"""
import pytest

from app.ai.llm.errors import classify


def _wrapped(provider: str, body: str) -> Exception:
    """The exception shape the agent's fallback path actually classifies."""
    return Exception(
        f"LLM v2 streaming failed (provider={provider}, model=m): {body}"
    )


def _code(provider: str, body: str) -> str:
    return classify(_wrapped(provider, body), provider=provider, model="m").code


# ── quota / credit exhaustion, per provider ────────────────────────────────


# ── rate limits stay rate limits ───────────────────────────────────────────

RATE_LIMIT_CASES = [
    (
        "openai",
        "Error code: 429 - {'error': {'message': 'Rate limit reached for gpt-4o in "
        "organization org-x on tokens per min (TPM): Limit 30000.', 'code': "
        "'rate_limit_exceeded'}}",
    ),
    (
        "anthropic",
        "Error code: 429 - {'type': 'error', 'error': {'type': 'rate_limit_error', "
        "'message': 'Number of request tokens has exceeded your per-minute rate limit'}}",
    ),
    (
        "azure",
        "Error code: 429 - {'error': {'code': '429', 'message': 'Requests to the "
        "ChatCompletions_Create Operation have exceeded token rate limit of your current "
        "OpenAI S0 pricing tier.'}}",
    ),
    (
        # Google reuses RESOURCE_EXHAUSTED and the word "quota" for plain
        # per-minute throttling — transient, and must not read as exhaustion.
        "google",
        "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': \"Quota exceeded for "
        "quota metric 'GenerateContent requests per minute'\", 'status': "
        "'RESOURCE_EXHAUSTED'}}",
    ),
    (
        "bedrock",
        "An error occurred (ThrottlingException) when calling the ConverseStream "
        "operation (reached max retries: 4): Too many requests, please wait before "
        "trying again.",
    ),
]


@pytest.mark.parametrize("provider,body", RATE_LIMIT_CASES)
def test_transient_throttling_is_classified_as_rate_limit(provider, body):
    assert _code(provider, body) == "rate_limit"


# ── our own usage caps are not provider quota ──────────────────────────────

# Every message UsageLimitExceeded can carry, monthly and daily, taken from the
# service itself so a new cap or reworded message can't silently fall out of
# the classifier's _INTERNAL_QUOTA_MARKERS. The daily ones carry a reset hint.
from app.services.usage_policy_service import (  # noqa: E402
    _LIMIT_MESSAGES,
    METRIC_LLM_TOKENS,
    WINDOW_DAILY,
    build_limit_exceeded,
)

_INTERNAL_CAP_MESSAGES = sorted(set(_LIMIT_MESSAGES.values())) + [
    build_limit_exceeded(
        METRIC_LLM_TOKENS, WINDOW_DAILY, limit=10, used=10, requested=1, tz_name="Asia/Jerusalem"
    ).detail,
]


@pytest.mark.parametrize(
    "detail",
    _INTERNAL_CAP_MESSAGES,
)
def test_internal_usage_cap_headline_does_not_blame_the_provider(detail):
    """The headline must name the org's own limit, not the vendor.

    The report UI renders "{summary}: {provider_message}". While these fell
    through to the terminal 'unknown' branch the summary was
    "openai call failed", so an admin-set budget read as a vendor outage and
    sent users to OpenAI support instead of to their own admin.
    """
    err = classify(_wrapped("openai", detail), provider="openai", model="m")

    assert err.code == "usage_cap"
    assert "openai" not in err.summary.lower()
    assert "call failed" not in err.summary.lower()
    # The cap's own wording still reaches the user verbatim.
    assert detail.rstrip(".").lower() in err.provider_message.lower()


# ── providers previously invisible to the classifier ───────────────────────


def test_google_apierror_object_exposes_status_on_code():
    """Live google.genai APIError: int status on .code, string enum on .status."""

    class _APIError(Exception):
        code = 429
        status = "RESOURCE_EXHAUSTED"

    err = classify(_APIError("resource exhausted"), provider="google", model="m")
    assert err.status == 429


# ── context_length coverage across providers ──────────────────────────────
# The overflow remediation (shrink trim budget, forced compaction, window-
# aware fallback) triggers ONLY on code == context_length, so every
# provider's real overflow wording must land there — in both the typed-
# exception form (loop rescue) and the stringified form (planner path).


def _openai_sdk_error(error: dict):
    """The exception the openai SDK raises for a 400 with this error body."""
    import httpx
    import openai
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(400, request=request, json={"error": error})
    return openai.BadRequestError(
        f"Error code: 400 - {{'error': {error!r}}}", response=response, body=error,
    )


def test_other_openai_400_codes_stay_what_they_were():
    error = {"message": "Invalid value for 'temperature'.", "type": "invalid_request_error",
             "param": "temperature", "code": "invalid_value"}
    assert classify(_openai_sdk_error(error), provider="openai", model="m").code != "context_length"


def test_bedrock_legacy_overflow_wording_classifies_as_context_length():
    body = ("An error occurred (ValidationException) when calling the InvokeModelWithResponseStream "
            "operation: Input is too long for requested model.")
    assert classify(Exception(body), provider="bedrock", model="m").code == "context_length"


# ── untouched classes ──────────────────────────────────────────────────────

def test_auth_and_context_length_still_win_over_quota():
    # An invalid key is not a billing problem, and neither is an over-long
    # prompt — both must keep their non-eligible codes.
    assert _code(
        "anthropic",
        "Error code: 401 - {'type': 'error', 'error': {'message': 'invalid x-api-key'}}",
    ) == "auth"
    assert _code(
        "anthropic",
        "Error code: 400 - {'type': 'error', 'error': {'message': 'prompt is too long: "
        "250000 tokens > maximum context length'}}",
    ) == "context_length"


def test_provider_message_is_preserved_on_quota():
    """The user sees what the provider actually said, never just our headline."""
    err = classify(
        _wrapped(
            "openai",
            "Error code: 429 - {'error': {'message': 'You exceeded your current quota, "
            "please check your plan and billing details.', 'type': 'insufficient_quota'}}",
        ),
        provider="openai",
        model="m",
    )
    assert "exceeded your current quota" in err.provider_message
    assert err.summary and err.summary != err.provider_message


class TestModelNotFound:
    """A missing deployment/route is permanent, so it must not be retried.

    Reported as an Azure AI Foundry Claude deployment that appeared to hang:
    the endpoint answered 404 in ~200ms, but 'provider_error' is retryable, so
    the LLM facade, the planner and the fallback chain each replayed it with
    backoff. The user saw ~46s of "thinking" and no error at all.
    """

    @staticmethod
    def _err(body, status=404, cls_name="NotFoundError"):
        exc = type(cls_name, (Exception,), {})(f"Error code: {status} - {body}")
        exc.status_code = status
        return exc

    @pytest.mark.parametrize("body", [
        # Azure AI Foundry, OpenAI-compatible surface asked for a Claude model
        {"error": {"code": "api_not_supported", "message": "Requested API is currently not supported"}},
        # Azure OpenAI, deployment name that does not exist
        {"error": {"code": "DeploymentNotFound",
                   "message": "The API deployment for this resource does not exist."}},
        # OpenAI proper
        {"error": {"code": "model_not_found",
                   "message": "The model 'x' does not exist or you do not have access to it."}},
    ])
    def test_classified_as_model_not_found(self, body):
        err = classify(self._err(body), provider="azure", model="claude-haiku-4-5")
        assert err.code == "model_not_found"
        assert err.status == 404


# ── content filter ──────────────────────────────────────────────────────────
# A provider safety filter rejects the same prompt every time. It must not
# fall through to provider_error (retried, fallback-eligible), and the user
# must be told which filter fired. The bodies below are the shapes production
# actually produced: Azure's JSON relayed by LiteLLM, LiteLLM's own
# ContentPolicyViolationError (Python-repr dict), and OpenAI's error code.

_AZURE_PROMPT_SHIELD = (
    "Error code: 400 - {'error': {'message': 'litellm.BadRequestError: AzureException BadRequestError - {\\n"
    "  \"error\": {\\n    \"message\": \"The response was filtered due to the prompt triggering Azure OpenAI's "
    "content management policy.\",\\n    \"type\": \"invalid_request_error\",\\n    \"param\": \"prompt\",\\n"
    "    \"code\": \"content_filter\",\\n    \"content_filters\": [{\\n      \"blocked\": true,\\n"
    "      \"source_type\": \"prompt\",\\n      \"content_filter_results\": {\\n"
    "        \"hate\": {\"filtered\": false, \"severity\": \"safe\"},\\n"
    "        \"jailbreak\": {\"detected\": true, \"filtered\": true}\\n      }\\n    }]\\n  }\\n}', 'code': '400'}}"
)
_LITELLM_POLICY_VIOLATION = (
    "Error code: 400 - {'error': {'message': \"litellm.BadRequestError: litellm.ContentPolicyViolationError: "
    "The response was filtered due to the prompt triggering Azure OpenAI's content management policy.\", "
    "'type': 'invalid_request_error', 'code': '400', 'provider_specific_fields': {'innererror': "
    "{'code': 'ResponsibleAIPolicyViolation', 'content_filter_result': {'hate': {'filtered': False, "
    "'severity': 'safe'}, 'violence': {'filtered': True, 'severity': 'high'}, "
    "'self_harm': {'filtered': False, 'severity': 'safe'}}}}}}"
)
_OPENAI_POLICY_VIOLATION = (
    "Error code: 400 - {'error': {'message': 'Your request was rejected as a result of our safety system.', "
    "'type': 'invalid_request_error', 'param': None, 'code': 'content_policy_violation'}}"
)


@pytest.mark.parametrize("body, expected", [
    (_AZURE_PROMPT_SHIELD, ["jailbreak"]),
    (_LITELLM_POLICY_VIOLATION, ["violence"]),
    (_OPENAI_POLICY_VIOLATION, []),
])
def test_content_filter_names_only_the_categories_that_fired(body, expected):
    from app.ai.llm.errors import content_filter_categories

    assert content_filter_categories(body) == expected
    err = classify(_wrapped("custom", body), provider="custom", model="m")
    for category in expected:
        assert category in err.summary
    for not_fired in ("hate", "self_harm"):
        assert not_fired not in err.summary
