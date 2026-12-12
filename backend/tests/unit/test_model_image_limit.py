"""Models that accept only a few images per request (self-hosted vLLM
``--limit-mm-per-prompt``).

A Gemma deployment started with ``image=1`` answered the agent's second render
screenshot with ``400: At most 1 image(s) may be provided in one prompt`` and
the whole turn died: the harness keeps up to MAX_RETAINED_IMAGES (24) images
per request.

Contracts:
1. Retention: with a per-model limit N a request carries at most N images —
   the newest tool images, the user's own images first, the rest replaced by a
   marker. Without a limit nothing changes (the 24-image rule, byte-identical).
2. Client: a 400 naming the limit is retried ONCE with the images trimmed to
   the newest N, and later requests are capped up front. Other 400s are not
   retried, and a second failure surfaces.
3. Config: only a positive integer is a limit.
"""
from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3  # noqa: E402
from app.ai.context.parts import ToolCallPart, ToolResultPart  # noqa: E402
from app.ai.context.transcript import MAX_RETAINED_IMAGES, Transcript  # noqa: E402
from app.ai.llm import image_limit  # noqa: E402
from app.ai.llm.clients.openai_client import OpenAi  # noqa: E402
from app.ai.llm.types import ImageInput, Message  # noqa: E402
from app.schemas.ai.planner import PlannerInput  # noqa: E402

VLLM_400 = "Error code: 400 - {'error': {'message': 'At most 1 image(s) may be provided in one prompt. (parameter=image)'}}"


@pytest.fixture(autouse=True)
def _fresh_learned_limits(monkeypatch):
    monkeypatch.delenv("BOW_PLANNER_TRANSCRIPT", raising=False)
    image_limit.reset_learned_image_limits()
    yield
    image_limit.reset_learned_image_limits()


def _img(tag: str) -> dict:
    return {"data": tag, "media_type": "image/png", "source_type": "base64"}


# --- 1. retention (transcript path, through the prompt builder) -------------

def _live_with_screenshots(n: int) -> Transcript:
    live = Transcript()
    for i in range(n):
        live.add_assistant_step(calls=[ToolCallPart(id=f"c{i}", tool_name="render_dashboard")])
        live.add_tool_results([ToolResultPart(
            call_id=f"c{i}", tool_name="render_dashboard",
            content=f'{{"render":"failed {i}"}}', tokens=5, images=[_img(f"SHOT{i}")],
        )])
    return live


def _build(live: Transcript, *, limit=None, images=None):
    # A window large enough that budget decay never releases an image here.
    pi = PlannerInput(
        organization_name="Org", organization_ai_analyst_name="AI", timezone="UTC",
        user_message="fix the dashboard", tool_catalog=[], mode="chat",
        use_transcript=True, transcript=live, images=images,
        max_images_per_request=limit, context_window_tokens=10_000_000,
    )
    return PromptBuilderV3.build(pi).messages


def _image_payloads(messages) -> list[str]:
    out = []
    for m in messages:
        if isinstance(m["content"], list):
            out += [b["source"]["data"] for b in m["content"] if b.get("type") == "image"]
    return out


@pytest.mark.parametrize("shots,limit", [(3, 1), (5, 2), (4, 3)])
def test_limit_keeps_only_the_newest_tool_images(shots, limit):
    messages = _build(_live_with_screenshots(shots), limit=limit)
    sent = _image_payloads(messages)
    assert sorted(sent) == sorted(f"SHOT{i}" for i in range(shots - limit, shots))
    blob = json.dumps(messages)
    assert f"at most {limit} per request" in blob, "dropped images must leave a marker"


def test_no_limit_keeps_the_retention_rule():
    messages = _build(_live_with_screenshots(MAX_RETAINED_IMAGES + 3))
    sent = _image_payloads(messages)
    assert len(sent) == MAX_RETAINED_IMAGES
    assert "per request" not in json.dumps(messages)


def test_no_limit_is_byte_identical():
    """Hosted models (no setting, nothing learned) render exactly as before."""
    plain = json.dumps(_build(_live_with_screenshots(3)))
    explicit_none = json.dumps(_build(_live_with_screenshots(3), limit=None))
    assert plain == explicit_none
    t = _live_with_screenshots(3)
    before = json.dumps([m.content for m in t.to_model_messages()], default=str)
    assert t.apply_image_cap(None) == 0
    assert json.dumps([m.content for m in t.to_model_messages()], default=str) == before


def test_users_image_wins_over_screenshots_on_a_one_image_model():
    user = [ImageInput(data="USERPIC", media_type="image/png", source_type="base64")]
    messages = _build(_live_with_screenshots(2), limit=1, images=user)
    assert _image_payloads(messages) == ["USERPIC"]
    assert "at most 1 per request" in json.dumps(messages), "the omitted screenshot is noted"


def test_limit_does_not_touch_the_live_transcript():
    live = _live_with_screenshots(3)
    _build(live, limit=1)
    assert live.image_count() == 3


# --- 1b. retention (legacy side channel) -------------------------------------

def test_legacy_channel_applies_the_same_rule():
    from app.ai.agent_v2 import AgentV2

    shots = [ImageInput(data=f"SHOT{i}", media_type="image/png", source_type="base64") for i in range(3)]
    agent = SimpleNamespace(
        _recent_vision_images=[{"loop_index": i, "images": [s]} for i, s in enumerate(shots)],
        planner=object(),  # not PlannerV3: legacy channel
        model=SimpleNamespace(model_id="gemma", config={"max_images_per_request": 1}),
    )
    observation = {"summary": "render failed"}
    pi = SimpleNamespace(last_observation=observation)

    images = AgentV2._planner_images(agent, pi, [], shots)
    assert [i.data for i in images] == ["SHOT2"]
    assert "at most 1 per request" in observation["images_omitted"]

    user = [ImageInput(data="USERPIC", media_type="image/png", source_type="base64")]
    images = AgentV2._planner_images(agent, pi, user, shots)
    assert [i.data for i in images] == ["USERPIC"]

    agent.model.config = {}
    images = AgentV2._planner_images(agent, SimpleNamespace(last_observation={}), user, shots)
    assert [i.data for i in images] == ["USERPIC", "SHOT0", "SHOT1", "SHOT2"]


# --- 2. client: learn the limit from the endpoint's 400 ----------------------

def _bad_request(message: str) -> openai.BadRequestError:
    response = httpx.Response(400, request=httpx.Request("POST", "http://vllm.local/v1/chat/completions"))
    return openai.BadRequestError(message, response=response, body=None)


class _Stream:
    def __init__(self):
        self._chunks = [SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(
                delta=SimpleNamespace(content="ok", tool_calls=None),
                finish_reason="stop",
            )],
        )]

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)


class _FakeCompletions:
    """Fails with the queued errors first, then streams "ok"."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.sent = []  # image count of every request

    async def create(self, **kwargs):
        self.sent.append(image_limit.count_openai_images(copy.deepcopy(kwargs["messages"])))
        if self.errors:
            raise self.errors.pop(0)
        return _Stream()


def _client(errors) -> tuple[OpenAi, _FakeCompletions]:
    client = OpenAi(api_key="k", base_url="http://vllm.local/v1")
    fake = _FakeCompletions(errors)
    client.async_client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    return client, fake


def _three_screenshot_request():
    messages = [Message(role="user", content="fix the dashboard")]
    for i in range(3):
        messages.append(Message(role="assistant", content=[
            {"type": "tool_use", "id": f"c{i}", "name": "render", "input": {}},
        ]))
        messages.append(Message(role="user", content=[
            {"type": "tool_result", "tool_use_id": f"c{i}", "content": "failed"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": f"SHOT{i}"}},
        ]))
    return messages


async def _run(client, model_id="gemma-4"):
    events = []
    async for evt in client.inference_stream_v2(model_id=model_id, messages=_three_screenshot_request()):
        events.append(evt)
    return events


def test_image_limit_400_is_retried_once_with_the_newest_images():
    client, fake = _client([_bad_request(VLLM_400)])
    events = asyncio.run(_run(client))
    assert fake.sent == [3, 1]
    assert any(getattr(e, "stop_reason", None) == "end_turn" for e in events)


def test_learned_limit_caps_the_next_request_up_front():
    client, fake = _client([_bad_request(VLLM_400)])
    asyncio.run(_run(client))
    other, fake2 = _client([])  # a fresh client in the same process
    asyncio.run(_run(other))
    assert fake2.sent == [1]


def test_other_400s_are_not_retried():
    client, fake = _client([_bad_request("Error code: 400 - context length exceeded")])
    with pytest.raises(openai.BadRequestError):
        asyncio.run(_run(client))
    assert fake.sent == [3]
    assert image_limit.learned_image_limit("gemma-4") is None


def test_a_second_failure_surfaces_without_looping():
    client, fake = _client([_bad_request(VLLM_400), _bad_request(VLLM_400)])
    with pytest.raises(openai.BadRequestError):
        asyncio.run(_run(client))
    assert fake.sent == [3, 1]


def test_configured_limit_caps_up_front():
    client, fake = _client([])
    client.max_images_per_request = 2
    asyncio.run(_run(client))
    assert fake.sent == [2]


def test_plain_inference_retries_once_too():
    client = OpenAi(api_key="k", base_url="http://vllm.local/v1")
    calls = []

    def create(**kwargs):
        calls.append(image_limit.count_openai_images(kwargs["messages"]))
        if len(calls) == 1:
            raise _bad_request("At most 2 images may be provided in one request.")
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    client.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    images = [ImageInput(data=f"P{i}", media_type="image/png", source_type="base64") for i in range(4)]
    assert client.inference("gemma-4", "describe", images=images).text == "ok"
    assert calls == [4, 2]


@pytest.mark.parametrize("message,expected", [
    (VLLM_400, 1),
    ("At most 3 images may be provided in one request.", 3),
    ("You set `image=2` (or defaulted to 1) in `--limit-mm-per-prompt`, but passed 5 items in the same prompt.", 2),
    ("context length exceeded", None),
])
def test_limit_is_read_from_vllm_wordings(message, expected):
    assert image_limit.image_limit_from_error(_bad_request(message)) == expected


def test_limit_wording_on_a_non_400_is_ignored():
    response = httpx.Response(500, request=httpx.Request("POST", "http://vllm.local/v1"))
    exc = openai.InternalServerError(VLLM_400, response=response, body=None)
    assert image_limit.image_limit_from_error(exc) is None


# --- 3. config parsing -------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    (1, 1), (4, 4), ("2", 2), (3.0, 3),
    (None, None), (0, None), (-1, None), ("abc", None), ("", None),
    ("-2", None), (1.5, None), (True, None), ([1], None),
])
def test_config_value_parsing(raw, expected):
    model = SimpleNamespace(model_id="m", config={"max_images_per_request": raw})
    assert image_limit.configured_image_limit(model) == expected
    assert image_limit.effective_image_limit(model) == expected


def test_effective_limit_is_the_smaller_of_config_and_learned():
    model = SimpleNamespace(model_id="gemma-4", config={"max_images_per_request": 3})
    image_limit.remember_image_limit("gemma-4", 1)
    assert image_limit.effective_image_limit(model) == 1
