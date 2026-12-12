from typing import Optional, Literal, Dict, Any, List
from pydantic import BaseModel, Field, model_validator


from app.schemas.artifact_resource_schema import ResourceDefinition


class CreateArtifactInput(BaseModel):
    """Input for create_artifact tool.

    - prompt: user's goal/instruction for the artifact (can include style preferences)
    - title: optional title for the artifact
    - mode: 'page' for dashboards, 'slides' for presentations
    - visualization_ids: ordered list of visualization IDs to include
    """

    resources: List[ResourceDefinition] = Field(default_factory=list, max_length=50, description="Optional collection/file/AI resource definitions. Private by default. No user records or sharing changes.")

    prompt: str = Field(..., description=(
        "PRECONDITION: If existing viz_ids in `past_observations` or message history already cover the user's dashboard ask, call this tool directly with those viz_ids. Only call `create_data` first when the dashboard needs data those viz_ids don't provide.\n\n"
        "THE DESIGN PLAN — the build spec for this artifact, written BEFORE the code and then followed exactly. Six short lines:\n"
        "Describe the user task, primary working surface, data bindings, supported interactions, "
        "visual direction, and loading/error/empty states. A dashboard is one possible data-app view. "
        "Themes, hero numbers, KPI rows, cards, and tabs are optional; choose by the task.\n\n"
        "CONTRACT: If your plan specifies a cross-viz behavior (global filter, time comparison, slice/groupby, rank-across, drill-down), you MUST have already completed the Dashboard Contract preflight (see planner instructions): every viz_id in `visualization_ids` satisfies that contract directly, or you rebuilt its data via `create_data` this turn, or it was dropped/substituted because it was meaningless under the contract.\n\n"
        "CONTINUITY: When a `current_artifact` exists and the user is asking to improve/enhance/rework it, your plan describes a CHANGE to that artifact, not a fresh build. "
        "Preserve the existing title and theme unless the user asked to change them. Describe ALL existing vizs in the layout plus the new additions. "
        "Prefer `edit_artifact` for changes to an existing artifact; only use `create_artifact` for a from-scratch rebuild — and even then, carry all prior viz_ids forward.\n\n"
        "PERSONALIZATION: personalization is a RUNTIME BINDING, never resolved text. Write the INSTRUCTION ('greet the viewing user by name via current_user, with a neutral "
        "fallback') — NEVER substitute the requester's actual name/email into this plan. The artifact is shared: every viewer gets their own identity at render time. "
        "If a preview/screenshot appears to lack personalization, that preview renders as an ANONYMOUS viewer — the fix is NEVER a literal name.\n\n"
        "Do NOT use this tool to modify an existing artifact; use edit_artifact instead. "
        "For a WRITTEN report/document/memo (not an interactive dashboard), use create_doc instead."
    ))
    code: Optional[str] = Field(default=None, description=(
        "THE ARTIFACT SOURCE, AUTHORED BY YOU — this is the primary path. "
        "For mode='page': the complete `<script type=\"text/babel\">...</script>` JSX per the "
        "ARTIFACT AUTHORING REFERENCE: id-keyed data access via vizById, custom React/CSS or "
        "optional design-kit components, and useParams() for declared backend query parameters. "
        "Text containing ' or \" goes in a template literal, e.g. title={`…`}; "
        "backslash escapes do not work in JSX attribute values. "
        "For mode='slides': the complete python-pptx script (must call prs.save(_pptx_output_path)). "
        "The tool applies the deterministic contracts (viz references, params wiring) and render-validates "
        "ONCE — on failure it returns the exact errors and persists nothing; fix the code and call again. "
        "When you supply code, `prompt` is stored as the build spec but triggers NO generation. "
        "Omitting code falls back to legacy in-tool generation (deprecated — always author the code yourself)."
    ))
    title: Optional[str] = Field(None, description="Title for the artifact, make it concise and descriptive for end users. Should be in the same language as the user/prompt. Must be viewer-agnostic: never a person's name/email or a possessive built from one ('Yochay's Catalog' -> 'Album Catalog') — artifacts are shared, and per-viewer personalization happens inside the artifact via current_user, not in its title.")
    mode: Literal["page", "slides"] = Field(default="page", description="Artifact mode: 'page' for data apps (including dashboards) or 'slides' for presentations")
    upgrade_ui: bool = Field(default=False, description=(
        "Only for an explicit user request to upgrade an existing page to UI v1 on a full rebuild. "
        "Ordinary edits preserve both versions. Full rebuilds keep the UI selection and use the current runtime."
    ))
    replaces_artifact_id: Optional[str] = Field(default=None, description=(
        "REBUILD TARGET. When this call rebuilds/redesigns an EXISTING artifact from scratch "
        "(Step A cases (b)/(c)), pass `<current_artifact>.<artifact_id>` — the result is saved "
        "as the next VERSION of that artifact, keeping its history in one chain. OMIT for a "
        "brand-new artifact (case (a)): it starts its own history at v1 even when the report "
        "already has other artifacts. Must reference an artifact of the same report and the "
        "same mode; otherwise the tool creates a new artifact and notes the fallback in its "
        "observation."
    ))
    file_ids: Optional[List[str]] = Field(
        default=None,
        description=(
            "Optional list of File IDs (UUIDs) to embed as visual assets — generated images "
            "(from generate_image) or uploaded images/PDFs. Reference them in the code with the "
            "<BowFile id=\"<file_id>\" /> component (see the sandbox runtime docs). Their content "
            "type (image vs pdf) is resolved from the file automatically; do NOT inline base64."
        ),
    )
    visualization_ids: List[str] = Field(default_factory=list, description=(
        "Ordered list of visualization IDs (UUIDs) to include. Find these in previous create_data results as 'viz_id: <uuid>'. "
        "Required for analytical dashboards; may be empty for static pages, resource-backed apps, or when `file_ids` is provided "
        "or when `mode` is 'slides' (a deck may open with a title/agenda slide and may be narrative-only). "
        "CONTINUITY: When a `current_artifact` exists in context, this list MUST be a superset of its existing viz_ids — carry forward every viz unless the user explicitly asked to remove one. "
        "Phrases like 'improve', 'add KPIs', 'make it amazing', 'redesign', 'add a chart' are ADDITIVE — they never imply removal. "
        "Drop a viz only on explicit instruction ('remove the customers chart', 'get rid of the KPI row') OR when the Dashboard Contract preflight classified it as meaningless under the contract (e.g., `Total Customers` under a customer filter = 1). "
        "Every viz in this list must be able to participate in any cross-viz contract your prompt declares (filter/compare/slice/rank/drill) — if it can't, rebuild its data via `create_data` first and swap in the new viz_id, or drop it."
    ))

    @model_validator(mode='after')
    def resources_require_page(self):
        if self.resources and self.mode != 'page':
            raise ValueError('Live resources require a page artifact')
        return self


class CreateArtifactOutput(BaseModel):
    """Output from create_artifact tool.

    - artifact_id: ID of the created artifact
    - code: the generated React/JSX code
    - mode: the artifact mode (page/slides)
    - title: the artifact title
    """

    resource_artifact_id: Optional[str] = Field(default=None, description='Stable parent identity for resources, independent of UI versions.')
    verification_hint: Optional[dict[str, Any]] = Field(default=None, description="Advisory interaction check: recommendation, focus, exact artifact version, and availability.")
    artifact_id: str = Field(..., description="ID of the created artifact in the database")
    code: str = Field(..., description="The generated React/JSX code")
    mode: str = Field(..., description="Artifact mode, eiither 'page' for dashboards/reports or 'slides' for presentation, deck or powerpoint export")
    title: Optional[str] = Field(None, description="Artifact title")
    visualization_ids: List[str] = Field(default_factory=list, description="All visualization IDs included in this artifact. Use these when making further edits with edit_artifact.")
    version: int = Field(default=1, description="Version number of the artifact")
    render_checked: Optional[bool] = Field(default=None, description="Page mode: False when the page was saved without a render check (the server could not start its browser).")
