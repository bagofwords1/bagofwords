from datetime import datetime
from typing import Annotated, List, Optional, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, SecretStr, field_validator

from app.utils.reasoning_effort import normalize_effort


WebhookSource = Literal["github", "jira", "linear", "generic"]
AuthMode = Literal["hmac", "token", "url_token"]
TriggerMode = Literal["chat"]
# A signing key issued by the sending service. Write-only: no response returns it.
ProviderSecret = Annotated[
    SecretStr,
    BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v),
    Field(min_length=16, max_length=512),
]


class WebhookCreate(BaseModel):
    """Report-bound webhook creation (legacy scope)."""
    name: str = "Webhook"
    source: WebhookSource = "generic"
    auth_mode: AuthMode = "token"
    auth_header_name: Optional[str] = "Authorization"
    secret: Optional[ProviderSecret] = None
    classify_enabled: bool = True
    classifier_prompt: Optional[str] = None
    is_active: bool = True


class WebhookUpdate(BaseModel):
    name: Optional[str] = None
    source: Optional[WebhookSource] = None
    auth_mode: Optional[AuthMode] = None
    auth_header_name: Optional[str] = None
    secret: Optional[ProviderSecret] = None
    classify_enabled: Optional[bool] = None
    classifier_prompt: Optional[str] = None
    is_active: Optional[bool] = None


class TriggerCreate(BaseModel):
    agent_folder_ids: Optional[List[str]] = None
    """Standalone trigger (spawn mode): user-owned, carries its own run spec."""
    name: str = "Trigger"
    source: WebhookSource = "generic"
    # Secret-URL by default: most providers (Intercom, Zapier, cron/curl) only
    # offer a URL field and cannot send a custom auth header, so a header-token
    # default silently 401s every delivery. The unguessable path token is the
    # credential; HMAC/token remain opt-in for providers that support them.
    auth_mode: AuthMode = "url_token"
    auth_header_name: Optional[str] = "Authorization"
    secret: Optional[ProviderSecret] = None
    classify_enabled: bool = False
    classifier_prompt: Optional[str] = None
    # Drafts: the UI creates the trigger up-front (so the delivery URL exists and
    # can be copied immediately) and activates it once configured.
    is_active: bool = True
    # Run spec (mirrors Prompt's execution shape)
    task_template: Optional[str] = None
    mode: TriggerMode = "chat"
    model_id: Optional[str] = None
    # Reasoning level paired with model_id (null = Default).
    reasoning_effort: Optional[str] = None
    data_source_ids: List[str] = Field(default_factory=list)

    @field_validator("reasoning_effort", mode="before")
    @classmethod
    def _validate_reasoning_effort(cls, v):
        return normalize_effort(v)
    # Optional project home: spawned sessions are created inside it.
    project_id: Optional[str] = None


class TriggerUpdate(BaseModel):
    agent_folder_ids: Optional[List[str]] = None
    name: Optional[str] = None
    source: Optional[WebhookSource] = None
    auth_mode: Optional[AuthMode] = None
    auth_header_name: Optional[str] = None
    secret: Optional[ProviderSecret] = None
    classify_enabled: Optional[bool] = None
    classifier_prompt: Optional[str] = None
    is_active: Optional[bool] = None
    task_template: Optional[str] = None
    mode: Optional[TriggerMode] = None
    model_id: Optional[str] = None
    # Explicit null clears back to Default.
    reasoning_effort: Optional[str] = None
    data_source_ids: Optional[List[str]] = None

    @field_validator("reasoning_effort", mode="before")
    @classmethod
    def _validate_reasoning_effort(cls, v):
        return normalize_effort(v)
    # "" clears the project (back to the root), mirroring ReportUpdate.
    project_id: Optional[str] = None


class WebhookDataSourceInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    type: Optional[str] = None


class WebhookSchema(BaseModel):
    """Public representation — never includes the raw signing secret."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    report_id: Optional[str] = None  # NULL for standalone triggers
    name: str
    token: str
    source: WebhookSource
    auth_mode: AuthMode
    auth_header_name: Optional[str] = None
    classify_enabled: bool
    classifier_prompt: Optional[str] = None
    is_active: bool
    last_delivery_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    # Most recent verified delivery (auth headers stripped) — powers the setup
    # UI's "event received" confirmation and the sample-payload viewer.
    last_event: Optional[dict] = None

    # Trigger run spec (spawn mode)
    agent_folder_ids: Optional[List[str]] = None
    task_template: Optional[str] = None
    mode: TriggerMode = "chat"

    @field_validator("mode", mode="before")
    @classmethod
    def _coerce_retired_mode(cls, v):
        """Retired modes (e.g. the removed 'deep') read back as chat, so a
        single un-migrated trigger cannot 500 the whole triggers list.
        TriggerCreate / TriggerUpdate stay strict on the write path.

        chat is currently the only TriggerMode, so everything collapses onto
        it; widen this alongside TriggerMode if another mode is added.
        """
        return "chat"

    model_id: Optional[str] = None
    reasoning_effort: Optional[str] = None
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    # 'private' | 'shared' | 'internal' (see TriggerSharingUpdate).
    visibility: Optional[str] = "private"
    # Owner — every delivery runs as this user, with their access and quota.
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    data_sources: List[WebhookDataSourceInfo] = []

    # Computed/derived fields filled by the service
    delivery_url: Optional[str] = None
    # Full secret — only present in the create / rotate responses, shown once.
    secret: Optional[str] = None
    # The sending service issues the signing key and it has not been pasted yet.
    needs_signing_key: bool = False
    # Number of sessions this trigger has spawned (list view).
    run_count: int = 0
    # Verdict of the most recent spawned session, so a trigger whose runs are
    # failing is visible in the list without opening it. Derived, not stored.
    last_run_status: Optional[str] = None


class TriggerRunSchema(BaseModel):
    """One spawned session in a trigger's run history."""
    report_id: str
    title: str
    created_at: Optional[datetime] = None
    status: Optional[str] = None  # latest system-completion status in the report
    event_summary: Optional[str] = None


class TriggerRunListResponse(BaseModel):
    runs: List[TriggerRunSchema]
    total: int


class TriggerSharingUpdate(BaseModel):
    """Who a trigger is open to. 'shared': these people and groups; 'internal':
    everyone in the organization; 'private': the owner alone."""
    visibility: Literal["private", "shared", "internal"] = "private"
    user_ids: List[str] = Field(default_factory=list)
    group_ids: List[str] = Field(default_factory=list)


class TriggerEnrollmentUpdate(BaseModel):
    """A person's own switch for a trigger shared with them."""
    is_active: Optional[bool] = None
    # True: they looked, so the "Updated" badge clears.
    seen: Optional[bool] = None


class AutomationTransferCreate(BaseModel):
    automation_type: Literal["trigger", "scheduled_task", "watch"]
    automation_id: str
    to_user_id: str
    # Triggers: issue a new secret (and a new URL for secret-URL triggers) on accept.
    rotate_secret: bool = False
