"""Unit tests for the Google client's JSON Schema → Gemini FunctionDeclaration
translation.

Regression guard: Gemini's schema validator rejects a handful of JSON Schema
keywords ("title", "default", "examples", ...), so we strip them — but the keys
inside a "properties" map are *parameter names*, not keywords. Stripping there
silently deleted required parameters such as create_data's `title`, so Gemini
never emitted them and every call failed downstream with
"title: Field required".
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.ai.llm.clients.google_client import Google  # noqa: E402


def test_refs_inlined_and_nested_properties_preserved():
    schema = {
        "type": "object",
        "properties": {
            "rows": {"type": "array", "items": {"$ref": "#/$defs/Row"}},
            "kind": {"$ref": "#/$defs/Kind"},
        },
        "required": ["rows"],
        "$defs": {
            "Row": {
                "type": "object",
                "title": "Row",
                "properties": {"title": {"type": "string", "title": "Title"}},
                "required": ["title"],
            },
            "Kind": {"const": "table", "title": "Kind"},
        },
    }
    out = Google._resolve_schema_refs(schema)

    assert "$defs" not in out
    row = out["properties"]["rows"]["items"]
    assert set(row["properties"]) == {"title"}
    assert row["required"] == ["title"]
    # const → enum, keyword "title" stripped from the def itself
    assert out["properties"]["kind"] == {"enum": ["table"]}
