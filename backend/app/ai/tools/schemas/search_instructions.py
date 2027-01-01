from typing import List, Optional
from pydantic import BaseModel, Field


class SearchInstructionsInput(BaseModel):
    """Input schema for search_instructions tool.

    Searches existing organization instructions by keyword and/or filters.
    Use this before creating a new instruction to check for duplicates,
    or to find a related instruction to edit instead of creating one.
    """

    query: Optional[List[str]] = Field(
        None,
        description=(
            "List of keywords OR regex patterns to search for (case-insensitive). "
            "An instruction matches if ANY query hits its text or title. Each entry "
            "can be: "
            "(1) a plain keyword/phrase — matched as a literal substring (e.g. 'revenue', "
            "'album revenue', 'black-elephant'); or "
            "(2) a regex pattern — detected automatically by the presence of regex "
            "metacharacters (`^$.*+?[](){}|`), e.g. `revenue\\s*>\\s*\\$?\\d+`, "
            "`\\b(album|track)_revenue\\b`, `.*cancel.*`. "
            "Cast a wide net: pass 3-6 queries in ONE call covering different angles "
            "of the topic (the clarified term, the metric, the tables involved, "
            "synonyms). Leave empty to list all instructions filtered by other params."
        ),
        max_length=10,
    )

    category: Optional[str] = Field(
        None,
        description=(
            "Filter by category: 'general', 'code_gen', 'visualization', "
            "'dashboard', or 'system'."
        ),
    )

    data_source_ids: Optional[List[str]] = Field(
        None,
        description=(
            "Filter to instructions associated with these data source IDs. "
            "Useful when looking for instructions about specific tables. In a chat or "
            "training session only this session's agents are searched; any other one "
            "named here comes back in agents_not_searched."
        ),
    )

    limit: int = Field(
        20,
        description="Maximum number of instructions to return (1-50).",
        ge=1,
        le=50,
    )


class PendingEdit(BaseModel):
    """An unapproved edit already staged against an instruction.

    Edits are staged as versions and the live row is only updated when the
    build is promoted, so ``text`` above does NOT reflect this change yet.
    """

    build_id: str
    version_number: Optional[int] = None
    is_current_session: bool = Field(
        False,
        description=(
            "True when this suggestion belongs to the build this session is "
            "already writing to — editing the instruction is safe and your edit "
            "stacks on top. False means another, separate review is pending: do "
            "NOT re-propose the same learning."
        ),
    )
    evidence: Optional[str] = Field(
        None, description="One-sentence rationale recorded by the proposing run."
    )
    delta: Optional[str] = Field(
        None, description="What the staged version adds on top of the live text (clamped)."
    )


class SearchInstructionsItem(BaseModel):
    """A single instruction in the search results."""
    id: str
    title: Optional[str] = None
    text: str
    category: Optional[str] = None
    load_mode: Optional[str] = None
    status: Optional[str] = None
    pending_edit: Optional[PendingEdit] = Field(
        None,
        description=(
            "Set when an unapproved suggestion is already staged for this "
            "instruction. `text` does not include it."
        ),
    )


class AgentNotSearched(BaseModel):
    """An agent the call asked for and the search did not cover."""
    id: str
    name: Optional[str] = Field(None, description="Only when the caller can open the agent.")


class SearchInstructionsOutput(BaseModel):
    """Output schema for search_instructions tool response."""

    success: bool = Field(..., description="Whether the search succeeded")
    instructions: List[SearchInstructionsItem] = Field(
        default_factory=list,
        description="Matching instructions, ordered by relevance.",
    )
    total: int = Field(
        0,
        description="Total number of matching instructions (may exceed returned count).",
    )
    agents_not_searched: List[AgentNotSearched] = Field(
        default_factory=list,
        description=(
            "Requested agents outside this session: nothing is known about their "
            "instructions, so an empty result says nothing about them."
        ),
    )
    message: Optional[str] = Field(
        None,
        description="Status or error message.",
    )
