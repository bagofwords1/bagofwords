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
