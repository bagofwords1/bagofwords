"""Tool input schemas in the plain shape every tool-calling model can read.

Tool input schemas come straight from Pydantic (``model_json_schema()``): a
nested model is a ``{"$ref": "#/$defs/Finding"}`` pointing into ``$defs``,
and every ``Optional[X]`` field is ``anyOf: [X, {"type": "null"}]``. Frontier
APIs resolve both. The chat templates that open-weight models are served with
(vLLM, SGLang and the gateways in front of them) render the schema into the
prompt themselves and often do not: the model is shown a field typed as a bare
reference, or an ``anyOf`` without its enum, and guesses. Seen live on Gemma 4
and gpt-oss: ``evidence`` items sent as plain ids and ``findings`` with
invented keys (both behind ``$ref``), clarify questions without their
``text`` field, ``visualization_type: "bar"`` for an ``Optional`` enum whose
choices end in ``_chart``.

``flatten_tool_schema`` returns the same contract without either construct:
local references are inlined and a nullable ``anyOf``/``oneOf`` collapses to
its one non-null branch. The model may still send ``null`` for such a field;
validation (the Pydantic model) still accepts it, so nothing that validated
before is rejected now. A recursive definition is left as a reference, with
its ``$defs`` kept, rather than expanded forever.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, Optional

_DEF_KEYS = ("$defs", "definitions")
# Keywords whose values map author-chosen NAMES to sub-schemas.
_NAME_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})


def _ref_name(ref: Any) -> Optional[str]:
    if not isinstance(ref, str):
        return None
    for key in _DEF_KEYS:
        prefix = f"#/{key}/"
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return None


def _is_null_schema(node: Any) -> bool:
    return isinstance(node, dict) and node.get("type") == "null" and len(node) == 1


def flatten_tool_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Inline local ``$ref``s and collapse nullable unions; see the module doc."""
    if not isinstance(schema, dict):
        return schema
    defs: Dict[str, Any] = {}
    for key in _DEF_KEYS:
        if isinstance(schema.get(key), dict):
            defs.update(schema[key])
    kept_refs: set = set()

    def resolve(node: Any, stack: tuple, root: bool = False) -> Any:
        if isinstance(node, list):
            return [resolve(item, stack) for item in node]
        if not isinstance(node, dict):
            return node

        name = _ref_name(node.get("$ref"))
        if name is not None and name in defs:
            if name in stack:
                kept_refs.add(name)
                return {k: resolve(v, stack) for k, v in node.items()}
            target = resolve(copy.deepcopy(defs[name]), stack + (name,))
            siblings = {k: resolve(v, stack) for k, v in node.items() if k != "$ref"}
            return {**target, **siblings} if isinstance(target, dict) else target

        out: Dict[str, Any] = {}
        for key, value in node.items():
            if key in _DEF_KEYS and root:
                continue
            if key in _NAME_MAPS and isinstance(value, dict):
                out[key] = {prop: resolve(sub, stack) for prop, sub in value.items()}
            else:
                out[key] = resolve(value, stack)

        for union in ("anyOf", "oneOf"):
            branches = out.get(union)
            if not isinstance(branches, list) or not any(_is_null_schema(b) for b in branches):
                continue
            rest = [b for b in branches if not _is_null_schema(b)]
            if len(rest) == 1 and isinstance(rest[0], dict):
                merged = {k: v for k, v in out.items() if k != union}
                # The branch's own keywords describe the value; the wrapper's
                # (description, default, title) describe the field and win.
                out = {**rest[0], **merged}
            elif rest:
                out[union] = rest
        return out

    flat = resolve(schema, (), root=True)
    if kept_refs:
        flat["$defs"] = {
            name: resolve(copy.deepcopy(defs[name]), (name,)) for name in sorted(kept_refs)
        }
    return flat
