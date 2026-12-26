"""Unit tests for image generation (GPT Image models) support.

Covers the client generate_image method (both OpenAI clients), the LLM facade
capability gate, the catalog entry, tool registration, the create_artifact
file-embedding schema/prompt wiring, and the <BowFile> sandbox contract doc.
Deterministic — no network, no DB.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.clients.openai_responses_client import OpenAIResponsesClient
from app.ai.llm.types import ImageOutput
from app.models.llm_model import LLM_MODEL_DETAILS


def _fake_image_response():
    item = SimpleNamespace(b64_json="QUJDRA==", revised_prompt="a cat, revised")
    usage = SimpleNamespace(input_tokens=11, output_tokens=222)
    return SimpleNamespace(data=[item], usage=usage)


@pytest.mark.parametrize("cls", [OpenAi, OpenAIResponsesClient])
def test_client_generate_image(cls):
    client = cls(api_key="x")
    client.client.images.generate = MagicMock(return_value=_fake_image_response())
    out = asyncio.run(client.generate_image("gpt-image-1", "a cat", size="1024x1024", quality="high"))
    assert isinstance(out, ImageOutput)
    assert out.data == "QUJDRA==" and out.media_type == "image/png"
    assert out.revised_prompt == "a cat, revised"
    assert out.usage.prompt_tokens == 11 and out.usage.completion_tokens == 222
    # size + quality forwarded
    _, kwargs = client.client.images.generate.call_args
    assert kwargs["size"] == "1024x1024" and kwargs["quality"] == "high"


def test_client_generate_image_no_payload_raises():
    client = OpenAi(api_key="x")
    empty = SimpleNamespace(data=[SimpleNamespace(b64_json=None)], usage=None)
    client.client.images.generate = MagicMock(return_value=empty)
    with pytest.raises(RuntimeError):
        asyncio.run(client.generate_image("gpt-image-1", "x"))


def test_facade_gate_rejects_non_image_model():
    """LLM.generate_image must refuse a model without supports_image_generation."""
    from app.ai.llm.llm import LLM

    llm = LLM.__new__(LLM)  # bypass provider/credential setup
    llm.model = SimpleNamespace(supports_image_generation=False)
    llm.model_id = "gpt-5.6-luna"
    llm.provider = "openai"
    with pytest.raises(ValueError):
        llm._validate_image_generation_support()


def test_page_prompt_mentions_bowfile_for_files():
    from app.ai.tools.implementations.create_artifact import CreateArtifactTool
    tool = CreateArtifactTool()
    prompt = tool._build_page_prompt(
        user_prompt="show the image",
        title="Gallery",
        viz_profiles=[],
        instructions_context="",
        report_title="Gallery",
        allow_llm_see_data=True,
        files=[{"id": "file-xyz", "content_type": "image/png", "filename": "a.png"}],
    )
    assert "BowFile" in prompt
    assert "file-xyz" in prompt


def test_generate_image_digest_surfaces_file_id():
    """On later turns the planner must see a generated image's file_id inline in
    history, so it can pass it to create_artifact (file_ids) or read it."""
    from app.ai.context.builders.message_context_builder import _digest_generate_image

    class _TE:
        def __init__(self, rj):
            self.tool_name = "generate_image"
            self.result_json = rj

    ok = _digest_generate_image(_TE({
        "success": True, "file_id": "abc-123", "filename": "elephant.png",
        "revised_prompt": "a cheerful cartoon elephant",
    }))
    assert "file_id: abc-123" in ok
    assert "elephant.png" in ok
    assert "create_artifact" in ok  # tells the planner what to do with it

    assert "failed" in _digest_generate_image(_TE({"success": False, "error_message": "no image model"}))
    assert _digest_generate_image(_TE({"success": True})) == ""  # no file_id -> nothing


def test_file_embed_token_roundtrip():
    """A minted token verifies only for its own file id; a tampered/foreign
    token or file id fails."""
    from app.core.file_tokens import mint_file_token, verify_file_token, file_embed_url
    fid = "11111111-1111-1111-1111-111111111111"
    tok = mint_file_token(fid, organization_id="org-1")
    assert verify_file_token(tok, fid) is True
    assert verify_file_token(tok, "22222222-2222-2222-2222-222222222222") is False
    assert verify_file_token("not-a-token", fid) is False
    assert verify_file_token("", fid) is False
    assert file_embed_url(fid, tok) == f"/api/files/{fid}/embed?token={tok}"


def test_catalog_sync_flags_image_models():
    """Synced catalog image models must carry supports_image_generation, or the
    generate_image tool never finds them and the chat picker lists them."""
    from app.models.llm_model import LLMModel
    from app.services.llm_service import LLMService
    entry = next(m for m in LLM_MODEL_DETAILS if m["model_id"] == "gpt-image-2.5-sunburst")
    model = LLMModel(name="x", model_id=entry["model_id"], is_preset=True, is_enabled=True)
    LLMService._apply_catalog_model_details(model, entry)
    assert model.supports_image_generation is True
    # An admin un-marking it survives the sync.
    model.supports_image_generation_override = False
    LLMService._apply_catalog_model_details(model, entry)
    assert model.supports_image_generation is False


def test_image_tool_prefers_catalog_models_over_retired_ones():
    """With several image models enabled, the pick is deterministic: catalog
    order first, retired/custom ids (gpt-image-1) last."""
    from unittest.mock import AsyncMock
    from app.ai.tools.implementations.generate_image import GenerateImageTool

    def _row(model_id):
        return SimpleNamespace(model_id=model_id)

    rows = [_row("gpt-image-1"), _row("gpt-image-2.5-flare"), _row("my-custom-image"), _row("gpt-image-2.5-sunburst")]
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: rows))))
    picked = asyncio.run(GenerateImageTool()._find_image_model(db, "org"))
    assert picked.model_id == "gpt-image-2.5-sunburst"

    rows[:] = [_row("gpt-image-1"), _row("gpt-image-2.5-flare")]
    assert asyncio.run(GenerateImageTool()._find_image_model(db, "org")).model_id == "gpt-image-2.5-flare"

    # The 2.6 models outrank 2.5 when both are enabled.
    rows[:] = [_row("gpt-image-2.5-sunburst"), _row("gpt-image-2.6-flare"), _row("gpt-image-2.6-sunburst")]
    assert asyncio.run(GenerateImageTool()._find_image_model(db, "org")).model_id == "gpt-image-2.6-sunburst"

    rows[:] = []
    assert asyncio.run(GenerateImageTool()._find_image_model(db, "org")) is None
