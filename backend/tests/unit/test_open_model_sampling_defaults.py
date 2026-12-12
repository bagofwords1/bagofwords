"""Open-weight model families get their publisher's sampling unless an admin set one.

Without these, an OpenAI-compatible endpoint samples at whatever its server
defaults to. Contract:
- a request to a Gemma 4 / gpt-oss / Nemotron 3.5 Super model (any gateway
  namespace or casing) carries the publisher's temperature/top_p (and Gemma's
  top_k, as a body extension);
- an admin's temperature (model or provider setting) and the admin's raw
  request fields win;
- other models (Claude, OpenAI's own, Llama, ...) get no sampling parameter;
- an endpoint that rejects ``top_k`` gets the request again without it, and
  never sees it again from that client;
- only the agent's tool-streaming requests get them: one-shot calls (titles,
  judges) keep the endpoint's sampling.
"""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.types import Message

GEMMA = {"temperature": 1.0, "top_p": 0.95, "extra_body": {"top_k": 64}}
GPT_OSS = {"temperature": 1.0, "top_p": 1.0}
NEMOTRON = {"temperature": 1.0, "top_p": 0.95}


async def _empty():
    for c in [NS(usage=None, choices=[NS(finish_reason="stop", delta=NS(content="ok", tool_calls=None,
                                                                          reasoning_content=None, reasoning=None))])]:
        yield c


def _client(**kw):
    return OpenAi(api_key="k", base_url="https://compat.example/v1", **kw)


async def _sent(client, model_id, thinking=None):
    create = AsyncMock(side_effect=lambda **kw: _empty())
    client.async_client.chat.completions.create = create
    async for _ in client.inference_stream_v2(model_id, [Message(role="user", content="hi")], thinking=thinking):
        pass
    return [c.kwargs for c in create.call_args_list]


def _sampling(params):
    out = {k: params[k] for k in ("temperature", "top_p", "top_k") if k in params}
    if params.get("extra_body", {}).get("top_k") is not None:
        out["extra_body"] = {"top_k": params["extra_body"]["top_k"]}
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id, expected", [
    ("google/gemma-4-31B-it", GEMMA), ("gemma-4-26b-a4b-it", GEMMA), ("Gemma4-E4B", GEMMA),
    ("openai/gpt-oss-120b", GPT_OSS), ("gpt-oss-20b", GPT_OSS),
    ("nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B", NEMOTRON), ("nemotron-3.5-super", NEMOTRON),
])
async def test_family_defaults_reach_the_request(model_id, expected):
    client = _client()
    (params,) = await _sent(client, model_id)
    assert _sampling(params) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", [
    "claude-haiku-5-5", "anthropic/claude-sonnet-5", "gpt-5.2", "gpt-4o", "meta-llama/Llama-3.3-70B-Instruct",
    "google/gemma-3-27b-it", "gemma-40", "nemotron-3-nano",
])
async def test_other_models_get_no_sampling_parameters(model_id):
    (params,) = await _sent(_client(), model_id)
    assert _sampling(params) == {}


@pytest.mark.asyncio
async def test_admin_temperature_wins():
    (params,) = await _sent(_client(temperature=0.2), "google/gemma-4-31B-it")
    assert params["temperature"] == 0.2
    assert params["top_p"] == 0.95 and params["extra_body"]["top_k"] == 64


@pytest.mark.asyncio
async def test_admin_raw_request_fields_win():
    client = _client()
    client.reasoning_mode = "custom"
    client.reasoning_params = {"high": {"top_k": 20, "top_p": 0.8, "chat_template_kwargs": {"enable_thinking": True}}}
    (params,) = await _sent(client, "google/gemma-4-31B-it", thinking={"type": "adaptive", "effort": "high"})
    assert params["extra_body"]["top_k"] == 20 and params["extra_body"]["top_p"] == 0.8
    assert "top_p" not in params  # the admin's value is the only one sent


@pytest.mark.asyncio
async def test_endpoint_rejecting_top_k_gets_the_request_without_it_from_then_on():
    client = _client()
    calls = []

    def create(**kw):
        calls.append(kw)
        if "top_k" in (kw.get("extra_body") or {}):
            raise RuntimeError("Error code: 400 - {'error': 'Unrecognized request argument supplied: top_k'}")
        return _empty()

    client.async_client.chat.completions.create = AsyncMock(side_effect=create)
    async for _ in client.inference_stream_v2("google/gemma-4-31B-it", [Message(role="user", content="hi")]):
        pass
    async for _ in client.inference_stream_v2("google/gemma-4-31B-it", [Message(role="user", content="hi")]):
        pass

    assert [("top_k" in (c.get("extra_body") or {})) for c in calls] == [True, False, False]
    assert all(c["top_p"] == 0.95 and c["temperature"] == 1.0 for c in calls)


@pytest.mark.asyncio
async def test_other_errors_are_not_retried():
    client = _client()
    client.async_client.chat.completions.create = AsyncMock(side_effect=RuntimeError("Error code: 400 - context too long"))
    with pytest.raises(RuntimeError):
        async for _ in client.inference_stream_v2("google/gemma-4-31B-it", [Message(role="user", content="hi")]):
            pass
    assert client.async_client.chat.completions.create.call_count == 1


def _sync_completion():
    return NS(usage=None, choices=[NS(message=NS(content="ok"))])


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", ["google/gemma-4-31B-it", "openai/gpt-oss-120b", "nemotron-3.5-super"])
async def test_one_shot_calls_get_no_family_sampling(model_id):
    client = _client()
    client.client.chat.completions.create = MagicMock(side_effect=lambda **kw: _sync_completion())
    client.inference(model_id, "Title for this chat")
    (sync_params,) = [c.kwargs for c in client.client.chat.completions.create.call_args_list]

    client.async_client.chat.completions.create = AsyncMock(side_effect=lambda **kw: _empty())
    async for _ in client.inference_stream(model_id, "Judge this answer"):
        pass
    (stream_params,) = [c.kwargs for c in client.async_client.chat.completions.create.call_args_list]

    assert _sampling(sync_params) == {} and _sampling(stream_params) == {}
    # An admin's temperature still reaches them.
    admin = _client(temperature=0.3)
    admin.client.chat.completions.create = MagicMock(side_effect=lambda **kw: _sync_completion())
    admin.inference(model_id, "Title")
    assert _sampling(admin.client.chat.completions.create.call_args.kwargs) == {"temperature": 0.3}
