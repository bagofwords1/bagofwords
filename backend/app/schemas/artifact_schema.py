from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Optional, List, Literal
from datetime import datetime


class SlideContent(BaseModel):
    """Content for a single slide in slides mode."""
    code: str
    title: Optional[str] = None
    order: int = 0


class ArtifactContentPage(BaseModel):
    """Content structure for page mode artifacts."""
    code: str


class ArtifactContentSlides(BaseModel):
    """Content structure for slides mode artifacts."""
    slides: List[SlideContent]


class ArtifactContentDoc(BaseModel):
    """Content structure for doc mode artifacts (markdown documents)."""
    markdown: str
    visualization_ids: List[str] = Field(default_factory=list)


def check_artifact_content(mode: str, content: dict) -> None:
    """Raise ValueError unless ``content`` is something ``mode`` can render.

    Everything that reads a version takes these types for granted, and a page
    without code is a blank dashboard. Keys not named here pass as they are."""
    required = {"page": "code", "doc": "markdown"}.get(mode)
    if required and required not in content:
        raise ValueError(f"content.{required} is required")
    for key in ("code", "markdown"):
        if key in content and not isinstance(content[key], str):
            raise ValueError(f"content.{key} must be a string")
    if "slides" in content and not isinstance(content["slides"], list):
        raise ValueError("content.slides must be a list")
    ids = content.get("visualization_ids", [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("content.visualization_ids must be a list of ids")


class ArtifactBase(BaseModel):
    """Base schema for Artifact."""
    title: Optional[str] = "Untitled Artifact"
    mode: Literal["page", "slides", "doc"] = "page"


class ArtifactCreate(ArtifactBase):
    """Schema for creating a new artifact."""
    report_id: str
    content: dict  # Either ArtifactContentPage or ArtifactContentSlides
    generation_prompt: Optional[str] = None
    completion_id: Optional[str] = None

    @model_validator(mode="after")
    def _content_fits_mode(self):
        check_artifact_content(self.mode, self.content)
        return self


class ArtifactUpdate(BaseModel):
    """Schema for updating an existing artifact."""
    title: Optional[str] = Field(default=None, max_length=255)
    content: Optional[dict] = None
    generation_prompt: Optional[str] = None

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: Optional[str]) -> Optional[str]:
        # A rename from the UI must never leave the dashboard nameless: the
        # column is nullable and the service writes whatever it gets, so an
        # empty/whitespace title would render as a blank dropdown label and
        # a blank browser tab on the share page. Omitting the field (None)
        # still means "leave the title alone".
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("title must not be blank")
        return v


class ArtifactSchema(ArtifactBase):
    """Full artifact schema for API responses.

    `id` is a VERSION id; `artifact_id` is the parent identity shared by all
    versions of the same dashboard/deck/doc — the UI groups by it.
    """
    id: str
    artifact_id: str
    report_id: str
    user_id: str
    organization_id: str
    version: int
    content: dict
    generation_prompt: Optional[str] = None
    completion_id: Optional[str] = None
    status: str = "completed"
    created_at: datetime
    updated_at: datetime
    # Whether the editor's iframe sandbox is relaxed to permit popups/new-tab
    # links and modals. Lives on the parent Artifact; the editor routes set it
    # explicitly (not a column_property) so no subquery rides on every version
    # SELECT. The frame computes its sandbox attribute from this.
    allow_popups: bool = False
    # Which of content.visualization_ids the page code actually renders.
    # Membership in visualization_ids only means "attached to the dashboard";
    # a viz whose id the code never binds silently disappears from the page —
    # this is how clients tell the two states apart.
    used_visualization_ids: List[str] = Field(default_factory=list)
    # Page mode only: the artifact code precompiled exactly as babel-standalone
    # would compile it in the iframe, when already available (read routes
    # fill it from cache; see app.services.artifact_precompile). The host uses
    # it only when compiled_js_key matches the code it is about to render.
    compiled_js: Optional[str] = None
    compiled_js_key: Optional[str] = None

    @model_validator(mode="after")
    def _compute_used_visualization_ids(self):
        content = self.content or {}
        viz_ids = [str(v) for v in (content.get("visualization_ids") or [])]
        code = content.get("code")
        if code is None:
            # doc/slides content has no page code to scan — every member counts
            self.used_visualization_ids = viz_ids
        else:
            # Lazy: importing the tools package at module load would drag in
            # every tool implementation (and risk cycles)
            from app.ai.tools.implementations._artifact_refs import referenced_viz_ids
            self.used_visualization_ids = referenced_viz_ids(code, viz_ids)
        return self

    class Config:
        from_attributes = True


class ArtifactListSchema(BaseModel):
    """Schema for listing artifacts (lighter weight).

    `id` is a VERSION id; `artifact_id` groups versions of the same artifact.
    """
    id: str
    artifact_id: str
    report_id: str
    title: Optional[str]
    mode: str
    version: int
    # A name someone gave this version (collab01), e.g. "Q3 launch".
    name: Optional[str] = None
    status: str = "completed"
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


