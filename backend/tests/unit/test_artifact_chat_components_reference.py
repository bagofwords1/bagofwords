"""The authoring reference teaches the chat building blocks first.

Generated chat apps copy what the reference shows. Its CHAT BUILDING BLOCKS part
must name only sandbox globals that exist (``useConversation``, ``ChatMessage``,
``ChatResult`` in ``artifact-globals.js``), document the hook's return keys and
the note labels exactly as the globals define them, and come before the
low-level ``bow.conversations`` lines, which stay for what the blocks cannot do.
"""
from __future__ import annotations

import re
from pathlib import Path

from app.ai.agents.planner.artifact_sdk_reference import ARTIFACT_SDK_REFERENCE as REF

ROOT = Path(__file__).resolve().parents[3]
GLOBALS = (ROOT / "frontend" / "public" / "libs" / "artifact-globals.js").read_text(encoding="utf-8")
BLOCKS = ("useConversation", "ChatMessage", "ChatResult")


def _blocks_part() -> str:
    assert "CHAT BUILDING BLOCKS" in REF and "LOW LEVEL" in REF
    return REF[REF.index("CHAT BUILDING BLOCKS"):REF.index("LOW LEVEL")]


def _keys(braced: str) -> set[str]:
    return set(re.findall(r"([A-Za-z_]\w*)\s*(?=[,:}])", braced))


def test_every_building_block_the_reference_names_is_a_sandbox_global():
    part = _blocks_part()
    named = set(re.findall(r"\b(use[A-Z]\w*|Chat[A-Z]\w*)\b", part))
    assert set(BLOCKS) <= named
    for name in named:
        assert re.search(rf"^\s*window\.{re.escape(name)} = ", GLOBALS, re.M), f"{name} is not a sandbox global"


def test_the_documented_hook_return_keys_are_the_hooks_return_keys():
    part = _blocks_part()
    documented = re.search(r"//\s*(\{messages,[^}]*\})", part)
    assert documented, "the useConversation return keys are documented"
    hook = GLOBALS[GLOBALS.index("function useConversation("):]
    returned = re.search(r"return \{([^}]*)\};", hook)
    assert returned
    assert _keys(documented.group(1)) == _keys("{" + returned.group(1) + "}")


def test_the_documented_labels_are_the_globals_labels():
    """The reference lists the label key names only; the English defaults stay
    in the globals. Listing every default would not fit the reference's size
    budget once the chat components add their labels (OD-7)."""
    part = _blocks_part()
    documented = re.search(r"labels=\{\{(.*?)\}\}", part, re.S)
    assert documented, "the labels are documented"
    defaults = re.search(r"var _CHAT_LABELS = \{(.*?)\};", GLOBALS, re.S)
    assert defaults
    # Wrapped in braces: _keys needs a name to be followed by , : or }.
    documented_keys = _keys("{" + documented.group(1) + "}")
    default_keys = set(re.findall(r"([A-Za-z_]\w*)\s*:\s*'", defaults.group(1)))
    assert documented_keys == default_keys != set()


def test_the_reference_stays_within_its_size_budget():
    assert len(REF) <= 10500
