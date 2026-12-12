"""Page UI generation is independent of the legacy/themed runtime threshold."""

import os


def new_pages_use_ui() -> bool:
    return os.environ.get("BOW_ARTIFACT_UI_V1", "1") == "1"


def page_versions(runtime_version: int, source: dict | None, *, upgrade: bool = False) -> dict:
    """Full rebuilds use the current runtime and preserve the saved UI selection."""
    if source is not None and not (upgrade and new_pages_use_ui()):
        versions = {"runtime_version": runtime_version}
        if "ui_version" in source:
            versions["ui_version"] = source["ui_version"]
        return versions
    return {"runtime_version": runtime_version, **({"ui_version": 1} if new_pages_use_ui() else {})}


def artifact_runtime(content: dict | None) -> dict:
    content = content or {}
    runtime = {"version": int(content.get("runtime_version") or 0)}
    if content.get("ui_version") is not None:
        runtime["ui_version"] = content["ui_version"]
    return runtime
