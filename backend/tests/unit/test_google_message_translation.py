"""Unit tests for the Google client's Message → Gemini Content translation.

Regression guard: Gemini gives function calls no ids of its own, so the client
mints them — and the counter restarts at 0 on every request. Resolving
tool_use_id → tool name from a map built over the *whole* history therefore let
a later turn's "call_0" overwrite an earlier one, and every earlier
function_response went to Gemini labelled with the wrong tool's name.
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.ai.llm.clients.google_client import Google  # noqa: E402
from app.ai.llm.types import Message  # noqa: E402


def test_non_string_tool_result_is_json_encoded():
    messages = [
        Message(role="assistant", content=[
            {"type": "tool_use", "id": "call_0", "name": "create_data", "input": {}},
        ]),
        Message(role="user", content=[
            {"type": "tool_result", "tool_use_id": "call_0", "content": {"rows": 412}},
        ]),
    ]
    contents = Google._translate_messages(messages)
    assert contents[-1].parts[0].function_response.response == {"output": '{"rows": 412}'}


def test_thought_signature_round_trips_onto_the_replayed_call():
    """Gemini 3 rejects a replayed function call with no thought_signature
    (400 "Function call is missing a thought_signature in functionCall parts"),
    so the opaque bytes must survive the trip through the str-typed event."""
    raw = b"\x00\x8a\xff signature bytes"
    encoded = Google._encode_signature(raw)
    assert isinstance(encoded, str)
    assert Google._decode_signature(encoded) == raw

    messages = [
        Message(role="assistant", content=[
            {"type": "tool_use", "id": "call_0", "name": "create_data",
             "input": {"title": "t"}, "signature": encoded},
        ]),
    ]
    part = Google._translate_messages(messages)[0].parts[0]
    assert part.function_call.name == "create_data"
    assert part.thought_signature == raw


def test_missing_signature_is_left_off():
    messages = [
        Message(role="assistant", content=[
            {"type": "tool_use", "id": "call_0", "name": "create_data", "input": {}},
        ]),
    ]
    part = Google._translate_messages(messages)[0].parts[0]
    assert part.thought_signature is None
    assert Google._encode_signature(None) is None
    assert Google._decode_signature(None) is None
