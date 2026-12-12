"""Tool schemas sent to OpenAI-compatible endpoints carry no $ref and no nullable anyOf.

Open-weight models behind vLLM-style servers read the tool schema as their
chat template renders it, and the templates do not resolve ``$ref`` or show
the enum inside ``anyOf: [{enum}, {type: null}]``. The model then never sees
the fields of a nested record (finish_subtask findings/evidence, clarify
questions) or the choices of an Optional enum (create_data
visualization_type), and guesses.

Contract: the flattened schema describes the same values — every field,
type, enum and constraint of the referenced definitions is inline — with no
``$ref``/``$defs`` and no ``null`` branch, for every tool the agent offers.
"""
import json
from typing import List, Literal, Optional

import pytest
from pydantic import BaseModel, Field

from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.tool_schema import flatten_tool_schema
from app.ai.llm.types import ToolSpec


class Leaf(BaseModel):
    kind: Literal["step", "viz"]
    note: Optional[str] = Field(None, max_length=10, description="A note.")


class Branch(BaseModel):
    leaves: List[Leaf] = Field(default_factory=list)
    best: Optional[Leaf] = Field(None, description="The best leaf.")
    mode: Optional[Literal["a_chart", "b_chart"]] = None
    either: Optional[str | List[str]] = None


class Node(BaseModel):
    name: str
    children: List["Node"] = Field(default_factory=list)


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_nested_records_and_optional_enums_are_inline():
    flat = flatten_tool_schema(Branch.model_json_schema())
    text = json.dumps(flat)
    assert "$ref" not in text and "$defs" not in text
    assert not any(b == {"type": "null"} for n in _walk(flat) for b in n.get("anyOf", []))

    props = flat["properties"]
    leaf = props["leaves"]["items"]
    assert leaf["properties"]["kind"]["enum"] == ["step", "viz"]
    assert leaf["required"] == ["kind"]
    assert leaf["properties"]["note"]["maxLength"] == 10
    # The field's own description wins over the referenced record's.
    assert props["best"]["description"] == "The best leaf." and props["best"]["properties"]["kind"]
    assert props["mode"]["enum"] == ["a_chart", "b_chart"]
    # A real union keeps its branches; only the null branch goes.
    assert [b.get("type") for b in props["either"]["anyOf"]] == ["string", "array"]


def test_recursive_definitions_stay_referenced():
    flat = flatten_tool_schema(Node.model_json_schema())
    assert flat["properties"]["children"]["items"] == {"$ref": "#/$defs/Node"}
    assert "Node" in flat["$defs"]


def test_flattening_does_not_change_the_input_schema():
    schema = Branch.model_json_schema()
    before = json.dumps(schema, sort_keys=True)
    flatten_tool_schema(schema)
    assert json.dumps(schema, sort_keys=True) == before


@pytest.mark.parametrize("module, model", [
    ("app.ai.tools.schemas.sub_agents", "FinishSubtaskInput"),
    ("app.ai.tools.schemas.clarify", "ClarifyInput"),
    ("app.ai.tools.schemas.create_data", "CreateDataInput"),
    ("app.ai.tools.schemas.edit_artifact", "EditArtifactInput"),
    ("app.ai.tools.schemas.create_artifact", "CreateArtifactInput"),
])
def test_agent_tool_schemas_flatten_completely(module, model):
    import importlib

    schema = getattr(importlib.import_module(module), model).model_json_schema()
    flat = flatten_tool_schema(schema)
    text = json.dumps(flat)
    assert "$ref" not in text and "$defs" not in text
    assert not any(b == {"type": "null"} for n in _walk(flat) for b in n.get("anyOf", []) + n.get("oneOf", []))
    assert set(flat["properties"]) == set(schema["properties"])
    assert flat.get("required") == schema.get("required")


def test_openai_compatible_request_carries_the_flat_schema():
    spec = ToolSpec(name="branch", description="d", input_schema=Branch.model_json_schema())
    sent = OpenAi._translate_tools([spec])[0]["function"]["parameters"]
    assert sent == flatten_tool_schema(Branch.model_json_schema())
    assert "$ref" not in json.dumps(sent)
