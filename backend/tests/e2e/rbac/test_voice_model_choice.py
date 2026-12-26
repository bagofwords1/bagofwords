"""Which transcription model voice messages go to, and that a transcription
model can only be switched on when it answers.

The contract: an admin adds a transcription model to an OpenAI or Azure
provider (it is tested first), chooses the voice model in the WhatsApp
settings (a model, off, or automatic), and a chosen model that stops being
usable turns voice off rather than sending audio somewhere else.

Mocked boundary: the test call to the provider. Routes, settings, model rows
and the choice are real.
"""
import uuid

import pytest

from app.services import voice_transcription as voice
from tests.fixtures.http import auth_headers as _h


@pytest.fixture
def probe(monkeypatch):
    """The provider's answer to the built-in test recording, per model id.
    Unlisted ids work."""
    answers, calls = {}, []

    async def _test(model):
        calls.append((model.provider.provider_type, model.model_id))
        failure = answers.get(model.model_id)
        if failure:
            return {"success": False, "transcript": None, "message": failure}
        return {"success": True, "transcript": "This is a test of voice messages.", "message": "Transcription works."}

    monkeypatch.setattr(voice, "test_model", _test)
    return type("Probe", (), {"answers": answers, "calls": calls})


@pytest.fixture
def org(test_client, bootstrap_admin):
    admin = bootstrap_admin(f"voice-{uuid.uuid4().hex[:6]}")
    h = _h(admin["token"], admin["org_id"])

    class Org:
        headers = h

        def provider(self, provider_type, **credentials):
            r = test_client.post("/api/llm/providers", json={
                "name": f"{provider_type}-{uuid.uuid4().hex[:6]}", "provider_type": provider_type,
                "credentials": credentials or {"api_key": "dummy-key"}, "models": [],
            }, headers=h)
            assert r.status_code == 200, r.text
            return r.json()["id"]

        def azure(self):
            return self.provider("azure", endpoint_url="https://res1.cognitiveservices.azure.com", api_key="dummy")

        def add(self, provider_id, model_id="mai-transcribe-2", **extra):
            return test_client.post("/api/llm/models", json={
                "provider_id": provider_id, "model_id": model_id, "name": model_id, "is_custom": True,
                "model_kind": "transcription", **extra,
            }, headers=h)

        def models(self):
            return test_client.get("/api/llm/models?kind=all", headers=h).json()

        def transcription(self):
            return [m for m in self.models() if m["model_kind"] == "transcription"]

        def status(self):
            r = test_client.get("/api/llm/voice", headers=h)
            assert r.status_code == 200, r.text
            return r.json()

        def choose(self, value):
            return test_client.put("/api/organization/settings",
                                   json={"config": {"whatsapp_voice_model_id": value}}, headers=h)

        def toggle(self, model_id, enabled):
            return test_client.post(f"/api/llm/models/{model_id}/toggle", params={"enabled": enabled}, headers=h)

    return Org()


# ── Adding a transcription model ────────────────────────────────────────────

@pytest.mark.parametrize("model_id", ["mai-transcribe-2", "mai-transcribe-2.5"])
def test_adding_a_model_to_azure_tests_it_and_saves_it_ready(org, probe, model_id):
    r = org.add(org.azure(), model_id, input_cost_per_million_tokens_usd=150.0, output_cost_per_million_tokens_usd=0)
    assert r.status_code == 200, r.text
    assert probe.calls == [("azure", model_id)]

    row = next(m for m in org.transcription() if m["model_id"] == model_id)
    assert row["is_enabled"] and not row["is_default"] and not row["is_small_default"]
    assert row["input_cost_per_million_tokens_usd"] == 150.0
    assert org.status()["effective_model_id"] == row["id"]


def test_a_model_that_does_not_answer_is_not_saved(org, probe):
    probe.answers["mai-transcribe-2"] = "The provider has no speech-to-text service at this endpoint (404)."
    r = org.add(org.azure())
    assert r.status_code == 400
    assert "404" in r.json()["detail"]
    assert org.transcription() == []


@pytest.mark.parametrize("provider_type", ["anthropic", "google"])
def test_providers_without_speech_to_text_are_refused(org, probe, provider_type):
    r = org.add(org.provider(provider_type), "some-model")
    assert r.status_code == 400
    assert probe.calls == []


@pytest.mark.parametrize("flag", ["is_default", "is_small_default"])
def test_a_transcription_model_cannot_be_added_as_a_default(org, probe, flag):
    r = org.add(org.azure(), **{flag: True})
    assert r.status_code == 400


def test_trying_a_model_before_saving_changes_nothing(org, probe, test_client):
    azure = org.azure()
    probe.answers["nope-1"] = "The provider does not know this model id."
    ok = test_client.post("/api/llm/transcription/test",
                          json={"provider_id": azure, "model_id": "mai-transcribe-2"}, headers=org.headers).json()
    bad = test_client.post("/api/llm/transcription/test",
                           json={"provider_id": azure, "model_id": "nope-1"}, headers=org.headers).json()
    assert ok["success"] and ok["transcript"]
    assert not bad["success"] and "model id" in bad["message"]
    assert org.transcription() == []


def test_trying_a_model_on_someone_elses_provider_is_not_found(org, probe, test_client, bootstrap_admin):
    azure = org.azure()
    other = bootstrap_admin(f"other-{uuid.uuid4().hex[:6]}")
    r = test_client.post("/api/llm/transcription/test", json={"provider_id": azure, "model_id": "mai-transcribe-2"},
                         headers=_h(other["token"], other["org_id"]))
    assert r.status_code == 404
    assert probe.calls == []


# ── Switching it on ─────────────────────────────────────────────────────────

def test_a_model_is_only_switched_on_when_it_answers(org, probe):
    model = org.add(org.azure()).json()
    assert org.toggle(model["id"], False).status_code == 200
    assert org.status()["effective_model_id"] is None

    probe.answers["mai-transcribe-2"] = "The provider rejected the credentials (401)."
    r = org.toggle(model["id"], True)
    assert r.status_code == 400 and "401" in r.json()["detail"]
    assert not next(m for m in org.transcription() if m["id"] == model["id"])["is_enabled"]

    probe.answers.clear()
    assert org.toggle(model["id"], True).status_code == 200
    assert org.status()["effective_model_id"] == model["id"]


def test_switching_a_model_off_is_never_tested(org, probe):
    model = org.add(org.azure()).json()
    probe.calls.clear()
    probe.answers["mai-transcribe-2"] = "down"
    assert org.toggle(model["id"], False).status_code == 200
    assert probe.calls == []


# ── Choosing the voice model ────────────────────────────────────────────────

def test_without_a_model_voice_is_off_and_says_how_to_add_one(org):
    status = org.status()
    assert status["effective_model_id"] is None and status["models"] == []
    assert not status["setting_unavailable"]
    assert {s["model_id"] for s in status["suggestions"]["azure"]} >= {"mai-transcribe-2", "mai-transcribe-2.5"}


def test_automatic_prefers_the_provider_the_organization_chats_on(org, probe):
    """Audio then goes where the organization's prompts already go."""
    org.provider("openai")                      # brings chat models and gpt-transcribe
    azure_model = org.add(org.azure()).json()
    names = {m["id"]: m["provider_type"] for m in org.status()["models"]}
    default = next(m for m in org.models() if m["is_default"])

    status = org.status()
    assert names[status["effective_model_id"]] == default["provider"]["provider_type"] == "openai"
    assert status["setting"] is None and len(status["models"]) == 2
    assert azure_model["id"] in names


def test_the_chosen_model_is_used_whatever_automatic_would_pick(org, probe):
    org.provider("openai")
    azure_model = org.add(org.azure()).json()
    assert org.status()["effective_model_id"] != azure_model["id"]

    assert org.choose(azure_model["id"]).status_code == 200
    status = org.status()
    assert status["setting"] == status["effective_model_id"] == azure_model["id"]

    assert org.choose(None).status_code == 200      # back to automatic
    assert org.status()["effective_model_id"] != azure_model["id"]


def test_off_turns_voice_off_even_with_models_enabled(org, probe):
    org.add(org.azure())
    assert org.choose("off").status_code == 200
    status = org.status()
    assert status["setting"] == "off" and status["effective_model_id"] is None
    assert not status["setting_unavailable"] and len(status["models"]) == 1


def test_a_chosen_model_that_is_switched_off_does_not_fall_back_to_another(org, probe):
    """The admin chose where audio goes: it is not sent to a different provider."""
    org.provider("openai")
    azure_model = org.add(org.azure()).json()
    assert org.choose(azure_model["id"]).status_code == 200
    assert org.toggle(azure_model["id"], False).status_code == 200

    status = org.status()
    assert status["effective_model_id"] is None and status["setting_unavailable"]
    assert len(status["models"]) == 1  # the OpenAI one is there, and not used


@pytest.mark.parametrize("value", ["not-a-model", 7, ["x"]])
def test_only_an_enabled_transcription_model_can_be_chosen(org, probe, value):
    org.add(org.azure())
    assert org.choose(value).status_code == 400
    assert org.status()["setting"] is None


def test_a_chat_model_cannot_be_chosen_for_voice(org, probe):
    org.provider("openai")
    chat = next(m for m in org.models() if m["model_kind"] == "chat" and m["is_enabled"])
    assert org.choose(chat["id"]).status_code == 400


def test_another_organizations_model_cannot_be_chosen(org, probe, test_client, bootstrap_admin):
    mine = org.add(org.azure()).json()
    other = bootstrap_admin(f"other-{uuid.uuid4().hex[:6]}")
    r = test_client.put("/api/organization/settings", json={"config": {"whatsapp_voice_model_id": mine["id"]}},
                        headers=_h(other["token"], other["org_id"]))
    assert r.status_code == 400
