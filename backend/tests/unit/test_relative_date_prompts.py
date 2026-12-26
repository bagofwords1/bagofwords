"""Unit tests for the relative-time-filter policy in codegen prompts.

Generated step code is saved and re-executed verbatim later (dashboard
refresh, scheduled runs — step_service.rerun_step), so a relative ask
("yesterday", "latest day") frozen into a literal date returns permanently
stale data on every rerun. These tests pin:

* the shared time-filter rules section in the Coder's codegen prompts,
* the per-dialect ``relative_date_hint`` riding along with each client's
  description in the <connection_clients> block (all four assembly sites
  render through ``render_ds_client_entry``),
* the planner-facing guidance (interpreted_prompt schema field and the
  create_data / inspect_data tool descriptions).
"""
import pytest

from app.ai.agents.coder.coder import Coder
from app.ai.schemas.codegen import CodeGenContext


class _StubSettings:
    def get_config(self, key, default=None):
        return default


class _StubLLM:
    def __init__(self):
        self.prompts = []

    def inference(self, text, **kwargs):
        self.prompts.append(text)
        return "def generate_df(ds_clients, excel_files):\n    return df"

    async def inference_stream_v2(self, messages, system=None, **kwargs):
        # generate_code splits its prompt into a cacheable `system` half and a
        # per-call user half; record both so assertions stay channel-agnostic.
        self.prompts.append(f"{system or ''}\n{messages[0].content}")
        return
        yield  # pragma: no cover - makes this an async generator


    # No relative_date_hint attribute at all — like a client predating the hook.


def _make_coder() -> Coder:
    coder = Coder.__new__(Coder)
    coder.llm = _StubLLM()
    coder.organization_settings = _StubSettings()
    coder.enable_llm_see_data = True
    coder.instruction_context_builder = None
    coder.context_hub = None
    return coder


def _codegen_context(**kwargs) -> CodeGenContext:
    base = {"user_prompt": "total sales yesterday", "schemas_excerpt": "<schemas/>"}
    base.update(kwargs)
    return CodeGenContext(**base)


# ---------------------------------------------------------------------------
# The shared rules section itself
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Codegen prompts carry the rules (and drop the old resolve-to-literal wording)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_transform_code_prompt_carries_time_filter_rules():
    coder = _make_coder()
    await coder.generate_transform_code(
        prompt="export sales for the last 7 days",
        schemas="<schemas/>",
        ds_clients={},
        excel_files=[],
        code_and_error_messages=[],
        memories="",
        previous_messages=[],
        retries=0,
        context=_codegen_context(),
    )
    prompt = coder.llm.prompts[0]
    assert "NEVER freeze a relative ask into a literal date" in prompt


# ---------------------------------------------------------------------------
# Per-client relative_date_hint rendering (<connection_clients>)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Planner-facing guidance
# ---------------------------------------------------------------------------


def test_inspect_data_tool_description_warns_against_baking_dates():
    from app.ai.tools.implementations.inspect_data import InspectDataTool

    desc = InspectDataTool.__new__(InspectDataTool).metadata.description
    assert "do NOT bake a discovered" in desc
