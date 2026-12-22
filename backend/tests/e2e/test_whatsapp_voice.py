"""Voice messages sent to the WhatsApp number reach the agent as text.

The contract: with a transcription model enabled, what the person said is the
question; without one a voice message is answered like any type we can't
read; and nobody is left without an answer when a recording can't be fetched
or understood.

Mocked boundaries: Meta's Graph API, the speech-to-text call and the agent
run. Webhook, identity, model lookup and reports are real.
"""
import pytest

from tests.e2e.test_whatsapp_photos import chat, meta  # noqa: F401  (fixtures)

OGG = "audio/ogg; codecs=opus"


@pytest.fixture
def heard(monkeypatch):
    """The speech-to-text call: maps a recording's bytes to what is 'heard'
    (None when it can't be understood). LLM.transcribe itself is covered in
    tests/unit/test_transcription.py: the ``meta`` fixture replaces
    httpx.AsyncClient, which the provider's SDK needs intact."""
    from app.services import external_platform_manager

    said, calls = {}, []

    async def _transcribe(model, audio, filename, *, usage_scope):
        calls.append({"model_id": model.model_id, "filename": filename, "audio": audio})
        return said.get(audio)

    monkeypatch.setattr(external_platform_manager, "transcribe", _transcribe)
    return type("Heard", (), {"said": said, "calls": calls})


@pytest.fixture
def voice_models(chat, test_client):  # noqa: F811
    """An OpenAI provider on the person's organization: the catalog brings
    the transcription model with it."""
    r = test_client.post("/api/llm/providers", json={
        "name": "oai", "provider_type": "openai", "credentials": {"api_key": "dummy-key"}, "models": [],
    }, headers=chat.headers)
    assert r.status_code == 200, r.json()
    models = test_client.get("/api/llm/models?kind=all", headers=chat.headers).json()
    found = [m for m in models if m["model_kind"] == "transcription"]
    assert found, "the OpenAI catalog should provide a transcription model"
    return found


def _voice(chat, content, mime_type=OGG):  # noqa: F811
    media_id = chat.meta.add(content)
    chat.send("audio", {"id": media_id, "mime_type": mime_type, "voice": True})
    return media_id


@pytest.mark.parametrize("spoken", [
    "How many orders did we get today?",
    "כמה הזמנות קיבלנו היום?",
])
def test_what_was_said_is_the_question(chat, heard, voice_models, spoken):  # noqa: F811
    heard.said[b"recording"] = spoken
    _voice(chat, b"recording")

    assert [q["text"] for q in chat.questions] == [spoken]
    assert chat.meta.replies == []
    assert [c["model_id"] for c in heard.calls] == [voice_models[0]["model_id"]]
    # The recording went to Meta for download only with our token on Meta's hosts.
    assert chat.meta.tokens_sent_to <= {"graph.facebook.com", "lookaside.fbsbx.com"}


@pytest.mark.parametrize("mime_type, extension", [
    (OGG, "ogg"), ("audio/ogg", "ogg"), ("audio/mpeg", "mp3"), ("audio/mp4", "m4a"),
])
def test_the_recording_is_named_by_its_format(chat, heard, voice_models, mime_type, extension):  # noqa: F811
    heard.said[b"recording"] = "hello"
    _voice(chat, b"recording", mime_type)
    assert [c["filename"].rsplit(".", 1)[-1] for c in heard.calls] == [extension]


def test_without_a_transcription_model_voice_is_answered_as_unreadable(chat, heard):  # noqa: F811
    media_id = _voice(chat, b"recording")
    assert chat.questions == []
    assert len(chat.meta.replies) == 1
    assert heard.calls == [] and media_id not in chat.meta.downloads


def test_turning_the_model_off_turns_voice_off(chat, heard, voice_models, test_client):  # noqa: F811
    for m in voice_models:
        r = test_client.post(f"/api/llm/models/{m['id']}/toggle", params={"enabled": False}, headers=chat.headers)
        assert r.status_code == 200, r.text
    _voice(chat, b"recording")
    assert chat.questions == [] and heard.calls == []
    assert len(chat.meta.replies) == 1


def test_recording_that_cannot_be_understood_is_reported_to_the_person(chat, heard, voice_models):  # noqa: F811
    _voice(chat, b"recording")
    assert len(heard.calls) == 1
    assert chat.questions == []
    assert len(chat.meta.replies) == 1


def test_recording_that_cannot_be_fetched_is_reported_to_the_person(chat, heard, voice_models):  # noqa: F811
    chat.send("audio", {"id": "gone", "mime_type": OGG, "voice": True})
    assert chat.questions == [] and heard.calls == []
    assert len(chat.meta.replies) == 1


@pytest.mark.parametrize("mime_type", ["audio/amr", "audio/aac", "application/octet-stream", None])
def test_audio_formats_we_cannot_transcribe_are_answered_as_unreadable(chat, heard, voice_models, mime_type):  # noqa: F811
    body = {"id": chat.meta.add(b"recording")}
    if mime_type:
        body["mime_type"] = mime_type
    chat.send("audio", body)
    assert chat.questions == [] and heard.calls == []
    assert len(chat.meta.replies) == 1


def test_voice_from_someone_not_linked_is_not_transcribed(chat, heard, voice_models):  # noqa: F811
    chat.wa_id = "1666000" + chat.wa_id[-4:]
    media_id = _voice(chat, b"recording")
    assert chat.questions == [] and heard.calls == []
    assert media_id not in chat.meta.downloads


# ── More than one provider ──────────────────────────────────────────────────

@pytest.fixture
def azure_model(chat, test_client, monkeypatch):  # noqa: F811
    """A tested MAI-Transcribe model on an Azure provider of the organization."""
    from app.services import voice_transcription

    async def _works(model):
        return {"success": True, "transcript": "ok", "message": "Transcription works."}

    monkeypatch.setattr(voice_transcription, "test_model", _works)
    r = test_client.post("/api/llm/providers", json={
        "name": "az", "provider_type": "azure", "models": [],
        "credentials": {"endpoint_url": "https://res1.cognitiveservices.azure.com", "api_key": "dummy"},
    }, headers=chat.headers)
    assert r.status_code == 200, r.text
    r = test_client.post("/api/llm/models", json={
        "provider_id": r.json()["id"], "model_id": "mai-transcribe-2", "name": "MAI Transcribe 2",
        "is_custom": True, "model_kind": "transcription",
    }, headers=chat.headers)
    assert r.status_code == 200, r.text
    return r.json()


def _choose(chat, test_client, value):  # noqa: F811
    r = test_client.put("/api/organization/settings",
                        json={"config": {"whatsapp_voice_model_id": value}}, headers=chat.headers)
    assert r.status_code == 200, r.text


def test_the_model_chosen_in_the_whatsapp_settings_transcribes(chat, heard, voice_models, azure_model, test_client):  # noqa: F811
    heard.said[b"recording"] = "hello"
    _voice(chat, b"recording")
    _choose(chat, test_client, azure_model["id"])
    _voice(chat, b"recording")
    _choose(chat, test_client, None)
    _voice(chat, b"recording")

    automatic = voice_models[0]["model_id"]  # the organization chats on OpenAI
    assert [c["model_id"] for c in heard.calls] == [automatic, "mai-transcribe-2", automatic]
    assert len(chat.questions) == 3


def test_voice_switched_off_in_the_whatsapp_settings_is_answered_as_unreadable(chat, heard, voice_models, test_client):  # noqa: F811
    _choose(chat, test_client, "off")
    media_id = _voice(chat, b"recording")
    assert chat.questions == [] and heard.calls == []
    assert len(chat.meta.replies) == 1 and media_id not in chat.meta.downloads


@pytest.mark.parametrize("mime_type, read", [(OGG, True), ("audio/mpeg", True), ("audio/mp4", False)])
def test_each_provider_gets_only_the_formats_it_reads(chat, heard, azure_model, mime_type, read):  # noqa: F811
    """Azure refuses M4A, which OpenAI reads: it is not sent there to fail."""
    heard.said[b"recording"] = "hello"
    _voice(chat, b"recording", mime_type)
    assert len(heard.calls) == (1 if read else 0)
    assert len(chat.questions) == (1 if read else 0)
    assert len(chat.meta.replies) == (0 if read else 1)
