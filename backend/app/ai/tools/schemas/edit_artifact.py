from typing import Any, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator


class ArtifactEditOp(BaseModel):
    """One exact find/replace operation. `find` must match the current code
    EXACTLY ONCE (whitespace included). Keep finds as short as possible while
    still unique."""

    find: str = Field(..., description="Exact text to locate in the current artifact code — must occur exactly once.")
    replace: str = Field(..., description=(
        "Replacement text (empty string deletes the found text). "
        "Text containing ' or \" goes in a template literal, e.g. title={`…`}; "
        "backslash escapes do not work in JSX attribute values."
    ))


class EditArtifactInput(BaseModel):
    """Input for edit_artifact — the MECHANICAL artifact edit path.

    YOU author the exact code edits (no second model involved): the tool
    applies them atomically, enforces the viz-reference and params-wiring
    contracts, render-validates once, and persists a new version. If any op
    fails to match, NOTHING is applied and the error names the closest match
    so you can correct the find text.
    """

    artifact_id: str = Field(..., description="Id of the page-mode artifact to edit.")
    expected_latest_version: Optional[int] = Field(default=None, ge=1, description='Optional concurrency guard: reject if the artifact has gained a newer UI version since it was read.')
    purpose: Literal["requested_change", "visual_refinement"] = Field(
        default="requested_change",
        description="Use visual_refinement for an optional screenshot-driven aesthetic edit after success (at most one per user request). Requested edits and functional repairs use requested_change.",
    )
    edits: List[ArtifactEditOp] = Field(..., min_length=1, description="Ordered find/replace operations, applied atomically (all or none).")
    visualization_ids: Optional[List[str]] = Field(default=None, description="NEW visualization ids to add to the artifact's data payload (existing ones are kept automatically). Your edits must add code sections rendering them via vizById(\"<uuid>\").")
    remove_visualization_ids: Optional[List[str]] = Field(default=None, description="Visualization ids to REMOVE from the payload. Your edits must delete every code section referencing them.")
    file_ids: Optional[List[str]] = Field(default=None, description="NEW image or PDF file ids (uploaded or from generate_image) to attach to the artifact (files already attached are kept automatically). Required whenever your edits add a <BowFile id=\"<id>\" /> for a file the artifact does not have yet.")
    remove_file_ids: Optional[List[str]] = Field(default=None, description="Attached file ids to DETACH (a replaced logo, a file attached by mistake). Viewers of the artifact can no longer open them, through this or any earlier version, unless a later edit attaches them again. Your edits must delete every <BowFile> showing them. Ids that aren't attached are ignored.")
    title: Optional[str] = Field(default=None, description="Updated artifact title (kept if omitted).")

    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_shape(cls, data: Any) -> Any:
        """Bridge for stale patterns: the pre-mechanical edit_artifact took an
        English `edit_prompt`. Reject it with guidance instead of a confusing
        missing-field error, so a model imitating old history self-corrects."""
        if isinstance(data, dict) and data.get("edit_prompt") and not data.get("edits"):
            raise ValueError(
                "edit_artifact no longer takes an English edit_prompt — YOU author the "
                "edit: pass `edits` as exact find/replace ops against the current code "
                "in <current_artifact>.<code> (see the ARTIFACT AUTHORING REFERENCE). "
                "Call read_artifact first if the code is not in your context."
            )
        return data


class EditArtifactOutput(BaseModel):
    """Output from edit_artifact."""

    success: bool = Field(...)
    verification_hint: Optional[dict[str, Any]] = Field(default=None, description="Advisory interaction check: recommendation, focus, exact artifact version, and availability.")
    artifact_id: str = Field(...)
    version: Optional[int] = Field(default=None)
    applied_ops: Optional[int] = Field(default=None)
    render_checked: Optional[bool] = Field(default=None, description="Page mode: False when the edit was saved without a render check (the server could not start its browser).")
    error: Optional[str] = Field(default=None)
