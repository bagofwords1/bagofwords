"""Speech-to-text on Azure: the request the Azure Speech client sends, what it
makes of each answer, and that an Azure transcription model is routed to it
whatever endpoint the admin pasted. No network, no DB."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.ai.llm.clients import azure_speech_client as speech
from app.ai.llm.clients.azure_speech_client import AzureSpeechClient, AzureSpeechError
from app.ai.llm.llm import LLM
from app.ai.llm.types import Transcription

OK = {
    "durationMilliseconds": 4750,
    "combinedPhrases": [{"text": "How many orders today?"}],
    "phrases": [{"offsetMilliseconds": 0, "durationMilliseconds": 4750, "text": "How many orders today?",
                 "locale": "en", "confidence": 0}],
}


@pytest.fixture
def azure(monkeypatch):
    """Azure Speech: records each request, answers with ``reply``."""
    state = SimpleNamespace(requests=[], reply=httpx.Response(200, json=OK))

    def handle(request: httpx.Request) -> httpx.Response:
        state.requests.append(request)
        return state.reply

    def client(policy, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)

    from app.core import egress
    monkeypatch.setattr(egress, "pinned_async_client", client)
    return state


def _form(request: httpx.Request) -> dict:
    """The multipart fields of a request: name -> (filename, content type, bytes)."""
    boundary = request.headers["content-type"].split("boundary=")[1].encode()
    fields = {}
    for part in request.content.split(b"--" + boundary):
        if b"\r\n\r\n" not in part:
            continue
        head, body = part.split(b"\r\n\r\n", 1)
        head = head.decode()
        name = head.split('name="')[1].split('"')[0]
        filename = head.split('filename="')[1].split('"')[0] if 'filename="' in head else None
        ctype = next((line.split(":", 1)[1].strip() for line in head.split("\r\n")
                      if line.lower().startswith("content-type")), None)
        fields[name] = (filename, ctype, body.rsplit(b"\r\n", 1)[0])
    return fields


def _transcribe(client, model_id="mai-transcribe-2", audio=b"OggS-bytes", filename="voice.ogg"):
    return asyncio.run(client.transcribe(model_id, audio, filename=filename))


@pytest.mark.parametrize("model_id", ["mai-transcribe-2", "mai-transcribe-2.5"])
def test_request_names_the_model_and_no_language(azure, model_id):
    out = _transcribe(AzureSpeechClient("https://res1.cognitiveservices.azure.com", api_key="k1"), model_id)

    assert out == Transcription(text="How many orders today?", seconds=4.75, language="en")
    request = azure.requests[0]
    assert request.method == "POST"
    assert str(request.url) == (
        "https://res1.cognitiveservices.azure.com/speechtotext/transcriptions:transcribe?api-version=2025-10-15")
    assert request.headers["ocp-apim-subscription-key"] == "k1"
    assert "authorization" not in request.headers
    form = _form(request)
    assert form["audio"] == ("voice.ogg", "audio/ogg", b"OggS-bytes")
    # The model must be named (the service otherwise assumes English) and no
    # language may be: the model detects it.
    assert json.loads(form["definition"][2]) == {"enhancedMode": {"enabled": True, "model": model_id}}


def test_entra_sign_in_sends_a_bearer_token_instead_of_the_key(azure):
    client = AzureSpeechClient("https://res1.openai.azure.com", token_provider=lambda: "tok-1",
                               default_headers={"x-team": "data"})
    _transcribe(client)
    headers = azure.requests[0].headers
    assert headers["authorization"] == "Bearer tok-1"
    assert "ocp-apim-subscription-key" not in headers
    assert headers["x-team"] == "data"


@pytest.mark.parametrize("answer, text, language", [
    ({"durationMilliseconds": 2000, "combinedPhrases": [{"text": ""}], "phrases": []}, "", None),  # silence
    ({"durationMilliseconds": 1000, "combinedPhrases": [{"text": " one "}, {"text": "two"}],
      "phrases": [{"locale": "he"}]}, "one two", "he"),
    ({}, "", None),
])
def test_answers_without_speech_or_with_several_channels(azure, answer, text, language):
    azure.reply = httpx.Response(200, json=answer)
    out = _transcribe(AzureSpeechClient("https://res1.cognitiveservices.azure.com", api_key="k"))
    assert (out.text, out.language) == (text, language)


@pytest.mark.parametrize("status, body, code, said", [
    # The three shapes the service answers a refusal in.
    (401, '{"error":{"code":"401","message":"Access denied due to invalid subscription key."}}',
     "401", "Access denied"),
    (400, '{"code":"InvalidRequest","message":"Requested MAI transcription model \'x\' is not supported."}',
     "InvalidRequest", "is not supported"),
    (400, 'MAI service returned an error: BadRequest - {"error":{"code":"invalid_audio","message":"Format not recognised."}}',
     "invalid_audio", "Format not recognised"),
    (404, "Resource not found", None, "Resource not found"),
    (500, "", None, "no detail"),
])
def test_a_refusal_carries_the_status_and_the_services_own_words(azure, status, body, code, said):
    azure.reply = httpx.Response(status, text=body)
    with pytest.raises(AzureSpeechError) as raised:
        _transcribe(AzureSpeechClient("https://res1.cognitiveservices.azure.com", api_key="secret-key"))
    assert (raised.value.status, raised.value.code) == (status, code)
    assert said in str(raised.value) and "secret-key" not in str(raised.value)


def test_the_client_does_not_chat():
    client = AzureSpeechClient("https://res1.cognitiveservices.azure.com", api_key="k")
    with pytest.raises(NotImplementedError):
        client.inference("mai-transcribe-2", "hello")


def _azure_model(endpoint, kind="transcription", model_id="mai-transcribe-2", **config):
    provider = SimpleNamespace(
        provider_type="azure", additional_config={"endpoint_url": endpoint, **config},
        organization_id=None, decrypt_credentials=lambda: ("k1", None),
    )
    return SimpleNamespace(model_id=model_id, model_kind=kind, provider=provider, config=None,
                           organization_id=None)


@pytest.mark.parametrize("pasted", [
    "https://res1.cognitiveservices.azure.com",
    "https://res1.cognitiveservices.azure.com/",
    "https://res1.openai.azure.com/openai/deployments/gpt-x/chat/completions?api-version=2024-10-21",
    "https://res1.services.ai.azure.com/api/projects/p1",
    "https://res1.services.ai.azure.com/openai/v1/",
])
def test_azure_transcription_model_talks_to_the_resource_root(pasted):
    """Whatever the admin pasted for chat, speech-to-text hangs off the host."""
    llm = LLM(_azure_model(pasted))
    assert isinstance(llm.client, AzureSpeechClient)
    host = pasted.split("/")[2]
    assert llm.client.url == f"https://{host}{speech.PATH}"
    assert llm.client.api_key == "k1"


def test_azure_chat_models_keep_their_own_client():
    llm = LLM(_azure_model("https://res1.openai.azure.com", kind="chat", model_id="gpt-4o"))
    assert not isinstance(llm.client, AzureSpeechClient)


def test_a_gateway_url_is_refused_with_a_reason():
    with pytest.raises(ValueError, match="gateway"):
        LLM(_azure_model("https://gw.example.com/team/deployments/d1/chat/completions"))


def test_transcription_through_the_facade_bills_whole_seconds(azure):
    llm = LLM(_azure_model("https://res1.cognitiveservices.azure.com"))
    recorded = []
    llm._schedule_usage_record = lambda **kw: recorded.append(kw)

    async def _count(**kw):
        recorded.append(kw)

    llm._record_usage_limit_async = _count
    out = asyncio.run(llm.transcribe(b"x", filename="voice.ogg", usage_scope="voice_message"))
    assert out.text == "How many orders today?"
    assert {r["prompt_tokens"] for r in recorded} == {5}  # 4.75 s, billed per started second
