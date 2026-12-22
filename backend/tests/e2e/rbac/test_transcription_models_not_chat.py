"""Transcription models (speech to text) must never become the model a chat
runs on — whatever screen or API picks it — and must not be listed where a
chat model is chosen.
"""
import uuid

import pytest

from app.dependencies import async_session_maker
from tests.fixtures.aio import run as _run
from tests.fixtures.http import auth_headers as _h


@pytest.fixture
def world(test_client, bootstrap_admin):
    """An OpenAI provider: the catalog sync adds chat models and the
    transcription model."""
    admin = bootstrap_admin(f"stt-{uuid.uuid4().hex[:6]}")
    t, org = admin["token"], admin["org_id"]
    r = test_client.post("/api/llm/providers", json={
        "name": "oai", "provider_type": "openai", "credentials": {"api_key": "dummy-key"}, "models": [],
    }, headers=_h(t, org))
    assert r.status_code == 200, r.json()
    models = test_client.get("/api/llm/models?kind=all", headers=_h(t, org)).json()
    stt = [m for m in models if m["model_kind"] == "transcription"]
    chat = [m for m in models if m["model_kind"] == "chat" and not m.get("supports_image_generation") and m["is_enabled"]]
    assert stt and chat, "the OpenAI catalog should provide both kinds"
    return {"t": t, "org": org, "uid": admin["user_id"], "stt": stt, "chat": chat}


@pytest.mark.e2e
def test_new_provider_never_makes_a_transcription_model_a_default(test_client, world):
    for m in world["stt"]:
        assert not m["is_default"] and not m["is_small_default"]


@pytest.mark.e2e
@pytest.mark.parametrize("query", ["", "?kind=chat", "?is_enabled=true"])
def test_chat_model_listings_leave_transcription_models_out(test_client, world, query):
    listed = test_client.get(f"/api/llm/models{query}", headers=_h(world["t"], world["org"])).json()
    assert listed
    assert not {m["id"] for m in listed} & {m["id"] for m in world["stt"]}


@pytest.mark.e2e
@pytest.mark.parametrize("small", [False, True])
def test_transcription_model_cannot_be_the_org_default(test_client, world, small):
    r = test_client.post(f"/api/llm/models/{world['stt'][0]['id']}/set_default", params={"small": small},
                         headers=_h(world["t"], world["org"]))
    assert r.status_code == 400, r.text


@pytest.mark.e2e
def test_transcription_model_cannot_be_a_personal_default(test_client, world):
    h = _h(world["t"], world["org"])
    r = test_client.put("/api/users/me/default_model", json={"model_id": world["stt"][0]["id"]}, headers=h)
    assert r.status_code == 400, r.text
    r = test_client.put("/api/users/me/default_model", json={"model_id": world["chat"][0]["id"]}, headers=h)
    assert r.status_code == 200, r.text


@pytest.mark.e2e
def test_transcription_model_cannot_be_a_report_model(test_client, world):
    h = _h(world["t"], world["org"])
    rep = test_client.post("/api/reports", json={"title": "x", "files": [], "data_sources": []}, headers=h).json()
    r = test_client.put(f"/api/reports/{rep['id']}", json={"model_id": world["stt"][0]["id"]}, headers=h)
    assert r.status_code == 400, r.text


@pytest.mark.e2e
def test_explicit_completion_pick_of_a_transcription_model_is_rejected(test_client, world):
    from fastapi import HTTPException
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User
    from app.services.completion_service import CompletionService

    h = _h(world["t"], world["org"])
    rep = test_client.post("/api/reports", json={"title": "x", "files": [], "data_sources": []}, headers=h).json()

    async def _go(model_id):
        async with async_session_maker() as db:
            o = await db.get(Organization, world["org"])
            u = await db.get(User, world["uid"])
            r = await db.get(Report, rep["id"])
            return await CompletionService()._resolve_completion_models(db, o, u, r, model_id)

    with pytest.raises(HTTPException) as exc:
        _run(_go(world["stt"][0]["id"]))
    assert exc.value.status_code == 400


@pytest.mark.e2e
def test_default_resolution_never_lands_on_a_transcription_model(test_client, world):
    """Even when it is the only enabled model left."""
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.llm_service import LLMService

    h = _h(world["t"], world["org"])
    everything = test_client.get("/api/llm/models?kind=all", headers=h).json()

    async def _go():
        from sqlalchemy import update
        from app.models.llm_model import LLMModel
        async with async_session_maker() as db:
            # Direct write: the API refuses to disable a default model, and the
            # point is what resolution does when no chat model is left.
            await db.execute(update(LLMModel)
                             .where(LLMModel.id.in_([m["id"] for m in everything if m["model_kind"] != "transcription"]))
                             .values(is_enabled=False))
            await db.commit()
            o, u = await db.get(Organization, world["org"]), await db.get(User, world["uid"])
            return await LLMService().get_default_model(db, o, u)

    assert _run(_go()) is None
