from pydantic import BaseModel, Field, model_validator
from typing import Optional, List, Dict, Any, Literal
from enum import Enum

from app.schemas.view_schema import ViewSchema
from app.schemas.data_source_schema import DataSourceMinimalSchema
from app.schemas.user_schema import UserSchema
from app.schemas.base import NonBlankStr, OptionalUTCDatetime, UTCDatetime


class EntityPrivateStatus(str, Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class EntityGlobalStatus(str, Enum):
    SUGGESTED = "suggested"
    APPROVED = "approved"
    REJECTED = "rejected"


# The units a live query's max age may be given in (app.services.entity_live).
LIVE_MAX_AGE_UNITS = ("minutes", "hours", "days")


class LiveSettingsInput(BaseModel):
    """The live setting a save may send: ``auto_refresh_enabled`` runs the
    query on every read; ``auto_refresh_interval`` + ``_unit`` are the
    optional max age of a result that may be reused (both or neither)."""
    auto_refresh_interval: Optional[int] = Field(default=None, ge=1, le=10000)
    auto_refresh_interval_unit: Optional[str] = None

    @model_validator(mode="after")
    def _max_age_complete(self):
        sent = self.model_fields_set & {"auto_refresh_interval", "auto_refresh_interval_unit"}
        if not sent:
            return self
        unit = self.auto_refresh_interval_unit
        if unit is not None and unit not in LIVE_MAX_AGE_UNITS:
            raise ValueError(f"auto_refresh_interval_unit must be one of {', '.join(LIVE_MAX_AGE_UNITS)}")
        if (self.auto_refresh_interval is None) != (unit is None):
            raise ValueError("auto_refresh_interval and auto_refresh_interval_unit are set together")
        return self


class EntityBase(BaseModel):
    type: str  # 'model' | 'metric'
    title: str = ""
    slug: str
    description: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    code: str  # SQL or expression
    data: Dict[str, Any] = Field(default_factory=dict)
    # Declared ParamSpec dicts + the values the shared snapshot ran with
    parameters: Optional[list] = None
    applied_params: Optional[Dict[str, Any]] = None
    data_model: Optional[Dict[str, Any]] = Field(default=None, alias="original_data_model")
    view: Optional[ViewSchema] = None
    status: str = "draft"  # 'draft' | 'published'
    published_at: OptionalUTCDatetime = None
    pinned: bool = False
    last_refreshed_at: OptionalUTCDatetime = None
    auto_refresh_enabled: bool = False
    auto_refresh_interval: Optional[int] = None
    auto_refresh_interval_unit: Optional[str] = None
    
    # Dual-status lifecycle fields
    private_status: Optional[str] = None    # draft, published, archived (null for global-only)
    global_status: Optional[str] = None     # null, suggested, approved, rejected
    
    # Audit and relationships
    reviewed_by_user_id: Optional[str] = None
    ai_source: Optional[str] = None  # If created by AI, the provenance source label


# What a write may send. EntityBase keeps plain strings: it also reads rows
# stored before these were checked.
EntityType = Literal["model", "metric"]
EntityStatus = Literal["draft", "published", "archived"]


class EntityCreate(LiveSettingsInput, EntityBase):
    type: EntityType
    title: NonBlankStr
    code: NonBlankStr
    status: EntityStatus = "draft"
    private_status: Optional[Literal["draft", "published", "archived"]] = None
    global_status: Optional[Literal["suggested", "approved", "rejected"]] = None
    # Optional on create: the service derives one from the title (unique per
    # org) when the caller — the manual "New query" form — doesn't send one.
    slug: Optional[str] = None
    data_source_ids: Optional[List[str]] = []


class EntityUpdate(LiveSettingsInput):
    # None = unchanged; the max age is cleared by sending both as null.
    auto_refresh_enabled: Optional[bool] = None
    type: Optional[EntityType] = None
    title: Optional[NonBlankStr] = None
    slug: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    code: Optional[NonBlankStr] = None
    data: Optional[Dict[str, Any]] = None
    # Declared ParamSpec dicts — they travel with the code (None = unchanged)
    parameters: Optional[list] = None
    view: Optional[ViewSchema] = None
    status: Optional[EntityStatus] = None
    published_at: OptionalUTCDatetime = None
    last_refreshed_at: OptionalUTCDatetime = None
    data_source_ids: Optional[List[str]] = None
    private_status: Optional[Literal["draft", "published", "archived"]] = None
    global_status: Optional[Literal["suggested", "approved", "rejected"]] = None
    is_admin_approval: Optional[bool] = False


class EntityUpdateBody(EntityUpdate):
    """EntityUpdate as PUT receives it: these are checked against the stored
    row (app.schemas.base.checked_update)."""
    type: Optional[str] = None
    title: Optional[str] = None
    code: Optional[str] = None
    status: Optional[str] = None
    private_status: Optional[str] = None
    global_status: Optional[str] = None


class EntityFromStepCreate(LiveSettingsInput):
    auto_refresh_enabled: bool = False
    type: Optional[EntityType] = None
    title: Optional[str] = None
    slug: Optional[str] = None
    description: Optional[str] = None
    publish: Optional[bool] = False
    data_source_ids: Optional[List[str]] = None


class EntityFromStepOverwrite(BaseModel):
    """Overwrite an existing saved query from a step. A field left out keeps
    the query's own value; `data_source_ids` None keeps its agents."""
    type: Optional[EntityType] = None
    title: Optional[str] = None
    description: Optional[str] = None
    data_source_ids: Optional[List[str]] = None


class EntitySchema(EntityBase):
    id: str
    organization_id: str
    owner_id: str
    owner: Optional[UserSchema] = None
    reviewed_by: Optional[UserSchema] = None
    data_sources: List[DataSourceMinimalSchema] = []
    created_at: UTCDatetime
    updated_at: UTCDatetime
    source_step_id: Optional[str] = None
    trigger_reason: Optional[str] = None
    # True when the materialized `data` snapshot was withheld from this reader
    # because the entity reads a credential-differentiated source (user_required
    # or RLS) and they are not the owner. `data` is empty in that case.
    snapshot_withheld: bool = False
    # Set only on a /run response: "shared" when the run rewrote the shared
    # snapshot everyone sees, "personal" when the result is the caller's own.
    run_scope: Optional[str] = None

    class Config:
        from_attributes = True
        populate_by_name = True  # Allow both 'data_model' and 'original_data_model'
    
    # Keep only essential helpers
    def is_suggested(self) -> bool:
        return self.global_status == "suggested"
    
    def is_global(self) -> bool:
        return self.global_status == "approved"
    
    def is_private(self) -> bool:
        return self.private_status == "published" and not self.global_status


class EntityListSchema(BaseModel):
    id: str
    type: str
    title: str
    description: Optional[str] = None
    slug: str
    status: str
    organization_id: str
    owner_id: str
    data_sources: List[DataSourceMinimalSchema] = []
    updated_at: UTCDatetime
    pinned: bool = False
    auto_refresh_enabled: bool = False
    auto_refresh_interval: Optional[int] = None
    auto_refresh_interval_unit: Optional[str] = None
    
    # Dual-status lifecycle fields
    private_status: Optional[str] = None
    global_status: Optional[str] = None
    reviewed_by_user_id: Optional[str] = None
    # Set only on the deleted list (GET /entities/deleted).
    deleted_at: Optional[UTCDatetime] = None

    class Config:
        from_attributes = True
    
    @property
    def entity_type(self) -> str:
        """Returns the type of entity based on status combination"""
        if self.private_status and not self.global_status:
            return "private"
        elif self.private_status and self.global_status == "suggested":
            return "suggested"
        elif not self.private_status and self.global_status == "approved":
            return "global"
        else:
            return "unknown"


class EntityOverwriteTargets(BaseModel):
    """The saved queries a step may overwrite, for the Save Query dialog."""
    targets: List[EntityListSchema] = Field(default_factory=list)
    # The query this step most plausibly updates, and why: "same_query" (saved
    # from an earlier version of the same query) or "same_title".
    suggested_entity_id: Optional[str] = None
    suggested_reason: Optional[str] = None


class EntityRunPayload(BaseModel):
    type: Optional[str] = None
    title: Optional[str] = None
    slug: Optional[str] = None
    description: Optional[str] = None
    code: Optional[str] = None
    view: Optional[ViewSchema] = None
    status: Optional[str] = None
    # Parameter VALUES for this run ({name: value}). When present the run is
    # viewer-mode: the entity's saved code executes with these values as the
    # caller, the result is cached per (entity, user, values) and returned
    # in `data`/`applied_params` — the shared snapshot is never rewritten.
    # Identity-source params are server-resolved; client values for them
    # are rejected.
    params: Optional[Dict[str, Any]] = None
    # Viewer-mode only: bypass the cached per-user result.
    force_refresh: bool = False
    # The query's page opened: run a live query unless its rows are within
    # its max age; a query that is not live is returned as it is, not run.
    auto: bool = False


class EntityPreviewPayload(BaseModel):
    code: str
    # Optional: the declarations the Edit form is about to save (None = use
    # the entity's saved ones) and test values for the input params.
    parameters: Optional[list] = None
    params: Optional[Dict[str, Any]] = None


class EntityCodePreviewPayload(BaseModel):
    """Stateless preview for the manual "New query" flow: run `code` against
    the listed agents without any Entity row existing yet."""
    code: str
    data_source_ids: List[str] = Field(default_factory=list)
    # Declared ParamSpec dicts the form will save with the query, and test
    # values for the input ones — resolved like a saved entity's would be.
    parameters: Optional[list] = None
    params: Optional[Dict[str, Any]] = None


