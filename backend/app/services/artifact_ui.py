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


def prepare_browser_page(schema, request, response) -> None:
    """Adapt only the response for tabs opened before UI v1 shipped.

    The old iframe ignores ui_version but runs classic scripts in document
    order before JSX. Give it a blocking script tag. Precompiled JS would
    bypass that tag, so only use the compile cache on the normal path.
    """
    from app.services.artifact_precompile import attach_compiled

    content = schema.content or {}
    if schema.mode == "page" and content.get("ui_version") == 1 and content.get("code"):
        response.headers.add_vary_header("Sec-Fetch-Dest")
        response.headers.add_vary_header("X-Artifact-UI")
        if request.headers.get("sec-fetch-dest") == "empty" and request.headers.get("x-artifact-ui") != "1":
            prefix = '<script src="/libs/artifact-ui-v1.js?revision=ui-2"></script>\n'
            schema.content = {**content, "code": prefix + content["code"]}
            return
    attach_compiled(schema)
