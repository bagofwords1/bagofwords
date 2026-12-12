"""Page UI generation is independent of the legacy/themed runtime threshold."""

import os


def new_pages_use_ui() -> bool:
    return os.environ.get("BOW_ARTIFACT_UI_V1", "0") == "1"


def page_versions(runtime_version: int, source: dict | None, *, upgrade: bool = False) -> dict:
    """Keep even absent stamps on rebuild. Rollback affects new pages only."""
    if source is not None and not (upgrade and new_pages_use_ui()):
        return {k: source[k] for k in ("runtime_version", "ui_version") if k in source}
    return {"runtime_version": runtime_version, **({"ui_version": 1} if new_pages_use_ui() else {})}


def artifact_runtime(content: dict | None) -> dict:
    content = content or {}
    runtime = {"version": int(content.get("runtime_version") or 0)}
    if content.get("ui_version") is not None:
        runtime["ui_version"] = content["ui_version"]
    return runtime
