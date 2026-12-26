"""Speech-to-text on an Azure resource: the Azure Speech "fast transcription"
REST API with a MAI-Transcribe model.

This is not the Azure OpenAI surface: there is no deployment, the model is
named in the request, and the key travels in ``Ocp-Apim-Subscription-Key``.
The API answers on every hostname of the resource (``*.openai.azure.com``,
``*.cognitiveservices.azure.com``, ``*.services.ai.azure.com``).

https://learn.microsoft.com/en-us/azure/ai-services/speech-service/mai-transcribe
"""
from __future__ import annotations

import json
from typing import Callable, Optional

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.types import Transcription

API_VERSION = "2025-10-15"
PATH = "/speechtotext/transcriptions:transcribe"
TIMEOUT_SECONDS = 120.0

# Formats a MAI-Transcribe model reads (the API names the format from the
# bytes, not from this type). AAC, M4A and WebM are refused as invalid audio.
CONTENT_TYPES = {"ogg": "audio/ogg", "mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac"}


class AzureSpeechError(RuntimeError):
    """The service refused the request. ``status`` is the HTTP status and
    ``code`` the service's own error code, when it gave one."""

    def __init__(self, message: str, *, status: int, code: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.code = code


def _error(status: int, body: str) -> AzureSpeechError:
    """The service's error, whichever of its shapes it came in:
    ``{"error": {code, message}}``, ``{code, message}``, or that JSON after a
    text prefix ("MAI service returned an error: BadRequest - {...}")."""
    code = message = None
    start = body.find("{")
    if start >= 0:
        try:
            parsed = json.loads(body[start:])
            err = parsed.get("error") if isinstance(parsed.get("error"), dict) else parsed
            code, message = err.get("code"), err.get("message")
        except (ValueError, AttributeError):
            pass
    return AzureSpeechError(
        f"Azure Speech answered {status}: {message or body.strip()[:300] or 'no detail'}",
        status=status, code=str(code) if code is not None else None,
    )


class AzureSpeechClient(LLMClient):
    """Transcription only: every chat method keeps the base class's refusal."""

    def __init__(
        self,
        resource_url: str,
        api_key: Optional[str] = None,
        token_provider: Optional[Callable[[], str]] = None,
        default_headers: Optional[dict] = None,
    ):
        super().__init__()
        self.url = resource_url.rstrip("/") + PATH
        self.api_key = api_key
        self.token_provider = token_provider
        self.default_headers = dict(default_headers or {})

    def inference(self, model_id: str, prompt: str, *args, **kwargs):
        raise NotImplementedError("A transcription model does not chat")

    async def inference_stream(self, model_id: str, prompt: str, *args, **kwargs):
        raise NotImplementedError("A transcription model does not chat")
        if False:  # pragma: no cover - makes this an async generator
            yield ""

    def _headers(self) -> dict:
        headers = dict(self.default_headers)
        if self.token_provider is not None:
            # Microsoft Entra ID: the role needed is "Cognitive Services User".
            headers["Authorization"] = f"Bearer {self.token_provider()}"
        else:
            headers["Ocp-Apim-Subscription-Key"] = self.api_key or ""
        return headers

    async def transcribe(self, model_id: str, audio: bytes, *, filename: str) -> Transcription:
        """What was said in ``audio``. No language is sent: the model detects
        it, and without ``enhancedMode`` the service assumes English."""
        from app.core.egress import Policy, pinned_async_client

        extension = filename.rsplit(".", 1)[-1].lower()
        definition = {"enhancedMode": {"enabled": True, "model": model_id}}
        # The endpoint is admin-configured: pinned to the checked address, as
        # for every other provider URL.
        async with pinned_async_client(Policy.ADMIN, timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(
                self.url,
                params={"api-version": API_VERSION},
                headers=self._headers(),
                files={
                    "audio": (filename, audio, CONTENT_TYPES.get(extension, "application/octet-stream")),
                    "definition": (None, json.dumps(definition), "application/json"),
                },
            )
        if response.status_code != 200:
            raise _error(response.status_code, response.text)
        data = response.json()
        text = " ".join(
            (p.get("text") or "").strip() for p in data.get("combinedPhrases") or []
        ).strip()
        phrases = data.get("phrases") or []
        return Transcription(
            text=text,
            seconds=float(data.get("durationMilliseconds") or 0) / 1000.0,
            language=(phrases[0].get("locale") if phrases else None) or None,
        )
