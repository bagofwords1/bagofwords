"""Request/response for cloning an agent (POST /data_sources/{id}/clone)."""
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.schemas.data_source_schema import DataSourceSchema


class AgentCloneIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    # copy: the new agent gets its own copies, independent from then on.
    # link: the same instructions, now used by both agents.
    # none: the new agent starts without the source's instructions.
    instructions: Literal["copy", "link", "none"] = "copy"
    # copy: the new agent gets its own copies of the published saved queries.
    # Never linked: a saved query on two agents is visible only to people who
    # can use both.
    queries: Literal["copy", "none"] = "copy"
    # copy: the new agent gets its own copies of the evals, testing it.
    # Never linked: one eval on two agents runs against both together.
    evals: Literal["copy", "none"] = "copy"
    # same: the source's members and groups, with their permissions.
    # only_me: the person cloning only (it can be shared later).
    access: Literal["same", "only_me"] = "only_me"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("name is required")
        return v


class CloneSkipped(BaseModel):
    id: str
    name: Optional[str] = None
    reason: str


class CloneComponent(BaseModel):
    copied: int = 0
    linked: int = 0
    # Instructions copied with a change that waits for approval on the clone too.
    pending: int = 0
    skipped: List[CloneSkipped] = []
    # Copied, but to look at: the code (of a saved query, or that an eval checks
    # for) may still name the source agent; an eval that also tests other agents
    # was copied as a draft.
    to_check: List[CloneSkipped] = []


class AgentCloneOut(BaseModel):
    data_source: DataSourceSchema
    # Per component (tables, tool_policies, prompts, files, access, folder,
    # queries, evals, instructions): what was carried over and what was left out, and why.
    summary: Dict[str, CloneComponent]
