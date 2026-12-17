from typing import Dict, Any, Optional, List, Literal
from pydantic import BaseModel, Field


class ToolMetadata(BaseModel):
    """Comprehensive tool metadata for registry and discovery."""
    
    name: str = Field(..., description="Unique tool identifier")
    description: str = Field(..., description="Human-readable tool description")
    summary: Optional[str] = Field(
        default=None,
        description="One line naming what the tool does, shown where the tool is listed but not "
                    "loaded (deferred tools). Defaults to the description's first sentence.",
    )
    category: Literal["research", "action", "both"] = Field(default="action", description="Tool access category")
    version: str = Field(default="1.0.0", description="Tool version for compatibility")
    
    # Schema information
    input_schema: Optional[Dict[str, Any]] = Field(default=None, description="JSON schema for tool input")
    output_schema: Optional[Dict[str, Any]] = Field(default=None, description="JSON schema for tool output")
    
    # Access control
    enabled_for_orgs: Optional[List[str]] = Field(default=None, description="Org whitelist (None = all)")
    required_permissions: List[str] = Field(default_factory=list, description="Required user permissions")
    
    # Execution policies
    max_retries: int = Field(default=2, description="Default retry attempts")
    timeout_seconds: int = Field(default=30, description="Default execution timeout")
    idempotent: bool = Field(default=False, description="Safe to retry without side effects")
    is_active: bool = Field(default=True, description="If false, hide from catalog and disallow execution")
    # Background runs (docs/design/background-tool-execution.md). A
    # backgroundable tool may outlive the agent's wait: it must emit a progress
    # event at least every 30 s and never write through runtime_ctx["db"]
    # (its value is None once detached; use session_maker sessions).
    backgroundable: bool = Field(default=False, description="May keep running in the background after the agent stops waiting")
    default_wait_s: int = Field(default=120, description="Seconds to wait inline when the call omits wait_s")
    max_background_s: int = Field(default=1800, description="Hard limit from tool start once a call may detach")
    # A tool whose setup reads through the agent's session (schemas, audit,
    # table resolution) sets this, then sets runtime_ctx["_background_ready"]
    # once that setup is done: a detach (wait elapsed or "Run in background")
    # that comes due earlier waits for it, still attached.
    detach_after_setup: bool = Field(default=False, description="Detach only after the tool signals its setup is done")
    observation_policy: Optional[Literal["never", "on_trigger", "always"]] = Field(
        default="on_trigger", description="History persistence policy"
    )
    # Observation fields worth keeping when this tool's result ages out of the
    # context window. The digest is what the model sees at that point, so these
    # should be the values a LATER step can still act on — ids, counts, shape —
    # not the payload itself. Empty falls back to a generic reference set.
    digest_keys: Optional[List[str]] = Field(
        default=None,
        description="Observation keys preserved in this tool's decayed digest.",
    )
    
    # Mode access control
    allowed_modes: Optional[List[str]] = Field(
        default=None,
        description="Modes where tool is available (None = all modes). E.g., ['training'] for training-only tools."
    )

    # Platform access control
    allowed_platforms: Optional[List[str]] = Field(
        default=None,
        description="Platforms where tool is available (None = all platforms). E.g., ['excel'] for Excel-only tools."
    )

    # Capability gating — if set, the tool only appears in the catalog when at
    # least one of the report's attached connections exposes this capability.
    # Values match `app.data_sources.clients.base.Capability` (e.g. "list_files",
    # "read_file", "search_files"). Used so file-source tools don't pollute the
    # catalog of agents that have no file connection attached.
    requires_capability: Optional[str] = Field(
        default=None,
        description="Capability name that at least one attached connection must expose for this tool to be available."
    )

    # Discovery and UI
    tags: List[str] = Field(default_factory=list, description="Searchable tags")
    examples: List[Dict[str, Any]] = Field(default_factory=list, description="Usage examples")
    
    class Config:
        extra = "forbid"  # Strict schema validation