"""Explicit effort overrides triggers/defaults and reaches the provider SDK."""
import asyncio

import pytest

from unittest.mock import AsyncMock

from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.clients.openai_responses_client import OpenAIResponsesClient
from app.ai.llm.reasoning import _effort_to_thinking_config, _resolve_reasoning_effort
from app.ai.llm.types import Message


# ── OpenAI (Responses and Chat Completions) ─────────────────────────────

async def _empty_stream():
    if False:
        yield


def _openai_request(api: str, model_id: str, *, prompt: str = "revenue by month",
                    per_completion=None, model_default=None, **attrs) -> dict:
    if api == "responses":
        client = OpenAIResponsesClient(api_key="test-key")
        create = AsyncMock(side_effect=lambda **kw: _empty_stream())
        client.async_client.responses.create = create
    else:
        client = OpenAi(api_key="test-key", base_url="https://gateway.example/v1")
        create = AsyncMock(side_effect=lambda **kw: _empty_stream())
        client.async_client.chat.completions.create = create
    for k, v in attrs.items():
        setattr(client, k, v)
    effort = _resolve_reasoning_effort(
        per_completion=per_completion, prompt_text=prompt, model_default=model_default,
    )

    async def _run():
        async for _ in client.inference_stream_v2(
            model_id, [Message(role="user", content=prompt)],
            thinking=_effort_to_thinking_config(effort, model_id),
        ):
            pass

    asyncio.run(_run())
    return create.call_args.kwargs


def _openai_effort(api: str, request: dict):
    if api == "responses":
        return (request.get("reasoning") or {}).get("effort")
    return request.get("reasoning_effort")


APIS = ["responses", "chat"]


@pytest.mark.parametrize("api", APIS)
@pytest.mark.parametrize("attrs", [
    {"reasoning_mode": "generic"},
    {"reasoning_mode": "custom", "reasoning_params": {"high": {"reasoning_effort": "high"}}},
])
def test_off_leaves_admin_configured_endpoints_alone(api, attrs):
    # Generic/custom endpoints only get what the admin configured for a level.
    assert _openai_effort(api, _openai_request(api, "my-gateway-model", **attrs)) is None
