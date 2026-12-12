"""Both artifact code fields tell the model where quoted text goes.

JSX attribute values ignore backslash escapes, so text with a quote mark has
to be written as a template literal. The guidance must ride on every field
the model writes artifact code into (create's ``code``, edit's ``replace``),
and stay language-neutral.
"""
import pytest

from app.ai.tools.schemas.create_artifact import CreateArtifactInput
from app.ai.tools.schemas.edit_artifact import EditArtifactInput


def _code_field_descriptions():
    edit_schema = EditArtifactInput.model_json_schema()
    replace = edit_schema["$defs"]["ArtifactEditOp"]["properties"]["replace"]["description"]
    code = CreateArtifactInput.model_json_schema()["properties"]["code"]["description"]
    return {"create_artifact.code": code, "edit_artifact.edits.replace": replace}


@pytest.mark.parametrize("field", ["create_artifact.code", "edit_artifact.edits.replace"])
def test_code_field_points_quoted_text_to_a_template_literal(field):
    description = _code_field_descriptions()[field]
    assert "template literal" in description
    assert "backslash" in description and "JSX attribute" in description
