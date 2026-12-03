"""Pydantic schemas for the set_report_agents tool."""
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class SetReportAgentsInput(BaseModel):
    agent_ids: List[str] = Field(
        default_factory=list,
        description=(
            "The agent (data source) ids to load. Their schema is added to your context "
            "at the next step; other agents stay in the thin roster. Pass an empty list "
            "to clear the focus (revert to the automatic selection). Get ids from "
            "search_agents or the <available_agents> roster. In a selected folder, an "
            "exact unique agent name also resolves to its ID."
        ),
    )
    mode: Literal["add", "replace"] = Field(
        "add",
        description=(
            "add (default): load these agents next to the ones already loaded. "
            "replace: keep ONLY these agents — use it to drop agents you no longer need, "
            "so later turns don't carry their schema."
        ),
    )
    reason: Optional[str] = Field(
        None,
        description=(
            "One short sentence for the USER explaining why these agents are needed "
            "(e.g. 'Need the Sales agent for order-level revenue')."
        ),
    )
    title: Optional[str] = Field(
        None,
        description="Short active-voice status label shown to the user, e.g. 'Focusing on the Sales agent'.",
    )


class SetReportAgentsOutput(BaseModel):
    success: bool = Field(..., description="Whether the focus was updated")
    focused_agent_ids: List[str] = Field(default_factory=list)
    focused_agent_names: List[str] = Field(default_factory=list)
    # Names actually ATTACHED to the report by this call (training-mode
    # curation) — UI says "Added X to the report" for these vs "Focused on X".
    added_agent_names: List[str] = Field(default_factory=list)
    rejected_ids: List[str] = Field(default_factory=list)
    message: Optional[str] = None
