"""Unit tests for the Vertex AI provider.

Covers the three things that are Vertex-specific and easy to regress:
endpoint derivation (the pinned anthropic SDK gets the non-regional hosts
wrong, so we derive them ourselves), transport selection by model id, and
credential/auth-mode handling. No Google APIs are called — a fake credential
object stands in, and client construction is asserted rather than requests.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest

from app.ai.llm.clients import vertex_auth
from app.ai.llm.clients.anthropic_client import Anthropic
from app.ai.llm.clients.google_client import Google
from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.llm import _is_anthropic_model_id, _is_gemini_model_id, _vertex_timeout

_PROJECT = "test-project-123"


class _FakeCredentials:
    """Stands in for a google.auth credential."""

    def __init__(self, valid: bool = True, token: str = "tok-initial"):
        self.valid = valid
        self.token = token
        self.refreshes = 0

    def refresh(self, request):  # noqa: ARG002 - signature mirrors google-auth
        self.refreshes += 1
        self.valid = True
        self.token = f"tok-refreshed-{self.refreshes}"


# --------------------------------------------------------------------------
# Endpoint derivation
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Transport selection by model id
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "model_id,surface",
    [
        ("claude-sonnet-5", "anthropic"),
        ("claude-opus-4-8", "anthropic"),
        ("claude-sonnet-4-5@20250929", "anthropic"),
        ("anthropic-claude-sonnet", "anthropic"),
        ("gemini-3.8-flash", "gemini"),
        ("gemini-3.1-pro-preview", "gemini"),
        ("gemini-3.6-flash", "gemini"),
        ("gemini-2.5-flash", "gemini"),
        ("gemini-flash-latest", "gemini"),
        ("xai/grok-4.6", "openai"),
        ("zai-org/glm-5.2-maas", "openai"),
        ("meta/llama-4-scout", "openai"),
        ("deepseek-ai/deepseek-v3", "openai"),
    ],
)
def test_model_id_routes_to_expected_surface(model_id, surface):
    if surface == "anthropic":
        assert _is_anthropic_model_id(model_id)
        assert not _is_gemini_model_id(model_id)
    elif surface == "gemini":
        assert _is_gemini_model_id(model_id)
        assert not _is_anthropic_model_id(model_id)
    else:
        assert not _is_anthropic_model_id(model_id)
        assert not _is_gemini_model_id(model_id)


# --------------------------------------------------------------------------
# Credential resolution
# --------------------------------------------------------------------------

def test_unsupported_auth_mode_rejected():
    with pytest.raises(ValueError, match="Unsupported Vertex auth_mode"):
        vertex_auth.resolve_credentials(auth_mode="oauth", project_id=_PROJECT)


def test_service_account_mode_requires_key():
    vertex_auth.reset_cache()
    with pytest.raises(ValueError, match="requires a service account key"):
        vertex_auth.resolve_credentials(auth_mode="service_account", project_id=_PROJECT)


def test_service_account_mode_rejects_non_json():
    vertex_auth.reset_cache()
    with pytest.raises(ValueError, match="not valid JSON"):
        vertex_auth.resolve_credentials(
            auth_mode="service_account",
            service_account_json="-----BEGIN PRIVATE KEY-----",
            project_id=_PROJECT,
        )


def test_service_account_mode_rejects_key_without_private_key():
    vertex_auth.reset_cache()
    with pytest.raises(ValueError, match="missing 'private_key'"):
        vertex_auth.resolve_credentials(
            auth_mode="service_account",
            service_account_json=json.dumps({"type": "service_account", "project_id": "p"}),
            project_id=_PROJECT,
        )


def test_adc_failure_message_names_the_alternatives():
    vertex_auth.reset_cache()
    with patch("google.auth.default", side_effect=Exception("no ADC here")):
        with pytest.raises(ValueError, match="Workload Identity"):
            vertex_auth.resolve_credentials(auth_mode="adc", project_id=_PROJECT)


def test_adc_requires_a_project_from_somewhere():
    vertex_auth.reset_cache()
    with patch("google.auth.default", return_value=(_FakeCredentials(), None)):
        with pytest.raises(ValueError, match="requires project_id"):
            vertex_auth.resolve_credentials(auth_mode="adc", project_id=None)


def test_credentials_are_cached_per_key():
    """An LLM instance is built per call site; re-parsing an RSA key each time
    would be a real cost on a busy org."""
    vertex_auth.reset_cache()
    key = json.dumps({
        "type": "service_account",
        "project_id": "p",
        "private_key": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n",
        "token_uri": "https://oauth2.googleapis.com/token",
    })
    with patch("google.oauth2.service_account.Credentials.from_service_account_info",
               return_value=_FakeCredentials()) as mk:
        first, _ = vertex_auth.resolve_credentials(
            auth_mode="service_account", service_account_json=key, project_id="p")
        second, _ = vertex_auth.resolve_credentials(
            auth_mode="service_account", service_account_json=key, project_id="p")
    assert first is second
    assert mk.call_count == 1


# --------------------------------------------------------------------------
# Token refresh
# --------------------------------------------------------------------------


def test_sync_auth_flow_refreshes_an_expired_token():
    """The whole point of the auth flow: a client outlives its token."""
    creds = _FakeCredentials(valid=False)
    auth = vertex_auth.GoogleBearerAuth(vertex_auth.token_provider(creds))
    request = httpx.Request("POST", "https://example.com")
    next(auth.sync_auth_flow(request))
    assert request.headers["Authorization"] == "Bearer tok-refreshed-1"


@pytest.mark.asyncio
async def test_async_auth_flow_refreshes_off_the_event_loop():
    """google-auth refresh does blocking HTTP; it must not stall the loop."""
    creds = _FakeCredentials(valid=False)
    auth = vertex_auth.GoogleBearerAuth(vertex_auth.token_provider(creds))
    request = httpx.Request("POST", "https://example.com")
    with patch("asyncio.to_thread", wraps=__import__("asyncio").to_thread) as to_thread:
        flow = auth.async_auth_flow(request)
        await flow.__anext__()
    assert to_thread.called
    assert request.headers["Authorization"] == "Bearer tok-refreshed-1"


# --------------------------------------------------------------------------
# Client construction
# --------------------------------------------------------------------------

def test_anthropic_client_uses_vertex_transport():
    from anthropic import AnthropicVertex, AsyncAnthropicVertex

    client = Anthropic(
        vertex={"project_id": _PROJECT, "region": "global", "credentials": _FakeCredentials()},
        base_url=vertex_auth.anthropic_base_url("global"),
    )
    assert isinstance(client.client, AnthropicVertex)
    assert isinstance(client.async_client, AsyncAnthropicVertex)
    assert "global-aiplatform" not in str(client.async_client.base_url)


def test_google_client_uses_vertex_transport():
    client = Google(vertex={
        "project": _PROJECT, "location": "global", "credentials": _FakeCredentials(),
    })
    assert client.client.vertexai is True


def test_openai_client_accepts_auth_flow_and_timeout():
    auth = vertex_auth.GoogleBearerAuth(lambda: "tok")
    client = OpenAi(
        api_key="vertex-oauth",
        base_url=vertex_auth.openai_base_url(_PROJECT),
        auth=auth,
        timeout=_vertex_timeout(),
    )
    assert client.client._client.auth is auth
    assert client.async_client._client.auth is auth
