"""Speech-to-text through the LLM facade: the OpenAI client call, the model
kind gate, and usage recorded as seconds of audio. No network, no DB."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.clients.openai_responses_client import OpenAIResponsesClient
from app.ai.llm.llm import LLM
from app.ai.llm.types import Transcription
from app.models.llm_model import LLM_MODEL_DETAILS, NON_CHAT_MODEL_KINDS, TRANSCRIPTION_KIND
from app.services.llm_usage_recorder import LLMUsageRecorderService


def _response(text, seconds=None, languages=None):
    usage = SimpleNamespace(type="duration", seconds=seconds) if seconds is not None else None
    return SimpleNamespace(text=text, usage=usage, model_extra={"languages": languages} if languages else {})


# OpenAI providers run on either client, depending on the model and endpoint.
@pytest.mark.parametrize("cls", [OpenAi, OpenAIResponsesClient])
def test_openai_client_sends_the_recording_and_reads_the_answer(cls):
    client = cls(api_key="x")
    client.client.audio.transcriptions.create = MagicMock(
        return_value=_response(" How many orders? ", seconds=5, languages=[{"code": "en"}]))
    out = asyncio.run(client.transcribe("gpt-transcribe", b"OggS...", filename="voice.ogg"))

    assert out == Transcription(text="How many orders?", seconds=5.0, language="en")
    _, kwargs = client.client.audio.transcriptions.create.call_args
    assert kwargs == {"model": "gpt-transcribe", "file": ("voice.ogg", b"OggS...")}


def test_openai_client_tolerates_an_answer_without_usage_or_language():
    client = OpenAi(api_key="x")
    client.client.audio.transcriptions.create = MagicMock(return_value=_response("hi"))
    out = asyncio.run(client.transcribe("gpt-transcribe", b"x", filename="voice.mp3"))
    assert out == Transcription(text="hi", seconds=0.0, language=None)


def test_providers_without_speech_to_text_say_so():
    with pytest.raises(NotImplementedError):
        asyncio.run(LLMClient.transcribe(SimpleNamespace(), "m", b"x", filename="voice.ogg"))


def _llm(kind, result=None, error=None):
    llm = LLM.__new__(LLM)  # bypass provider/credential setup
    llm.model = SimpleNamespace(model_kind=kind)
    llm.model_id, llm.provider = "some-model", "openai"
    llm.recorded, llm.counted = [], []

    async def _transcribe(model_id, audio, filename):
        if error:
            raise error
        return result

    async def _count(**kw):
        llm.counted.append(kw)

    llm.client = SimpleNamespace(transcribe=_transcribe)
    llm._schedule_usage_record = lambda **kw: llm.recorded.append(kw)
    llm._record_usage_limit_async = _count
    return llm


@pytest.mark.parametrize("seconds, billed", [(5, 5), (4.2, 5), (0, 0), (61, 61)])
def test_usage_is_recorded_as_whole_seconds_of_audio(seconds, billed):
    llm = _llm(TRANSCRIPTION_KIND, Transcription(text="hello", seconds=seconds))
    out = asyncio.run(llm.transcribe(b"x", filename="voice.ogg", usage_scope="voice_message"))

    assert out.text == "hello"
    assert [(r["scope"], r["prompt_tokens"], r["completion_tokens"]) for r in llm.recorded] == [
        ("voice_message", billed, 0)]
    assert [c["prompt_tokens"] for c in llm.counted] == [billed]


@pytest.mark.parametrize("kind", ["chat", "decision"])
def test_only_a_transcription_model_transcribes(kind):
    llm = _llm(kind, Transcription(text="hello"))
    with pytest.raises(ValueError):
        asyncio.run(llm.transcribe(b"x", filename="voice.ogg"))
    assert llm.recorded == []


def test_a_failed_call_is_not_billed():
    llm = _llm(TRANSCRIPTION_KIND, error=TimeoutError("slow"))
    with pytest.raises(RuntimeError):
        asyncio.run(llm.transcribe(b"x", filename="voice.ogg"))
    assert llm.recorded == []


@pytest.mark.parametrize("kind", NON_CHAT_MODEL_KINDS)
def test_non_chat_models_refuse_to_chat(kind):
    llm = _llm(kind)
    with pytest.raises(ValueError):
        llm._ensure_chat_model()


def test_catalog_transcription_models_are_priced_per_minute_of_audio():
    """Seconds are recorded as prompt tokens, so the input rate is the price
    of a million seconds: a minute must cost what the provider charges."""
    per_minute = {"gpt-transcribe": 0.0045}  # developers.openai.com/api/docs/pricing
    models = [m for m in LLM_MODEL_DETAILS if m.get("model_kind") == TRANSCRIPTION_KIND]
    assert {m["model_id"] for m in models} == set(per_minute)
    for m in models:
        assert not m.get("is_default") and not m.get("is_small_default")
        row = SimpleNamespace(
            model_id=m["model_id"], config=None,
            input_cost_per_million_tokens_usd=m["input_cost_per_million_tokens_usd"],
            output_cost_per_million_tokens_usd=m["output_cost_per_million_tokens_usd"],
            get_input_cost_rate=lambda m=m: m["input_cost_per_million_tokens_usd"],
            get_output_cost_rate=lambda m=m: m["output_cost_per_million_tokens_usd"],
        )
        cost = LLMUsageRecorderService._calc_input_cost(row, 60, 0, 0, m["provider_type"])
        assert cost == pytest.approx(per_minute[m["model_id"]])
