from typing import List, Optional
from pydantic import BaseModel, Field


class ListEvalSuitesInput(BaseModel):
    """Input schema for ``list_eval_suites`` — the shelves eval cases live on."""

    query: Optional[str] = Field(
        None,
        max_length=200,
        description="Case-insensitive substring of the suite name or description. Leave empty to list all.",
    )
    data_source_id: Optional[str] = Field(
        None,
        description=(
            "Only suites homed on this agent. Org-wide suites (no home agent) "
            "and the suites of this conversation's folder are always included."
        ),
    )
    limit: int = Field(50, ge=1, le=100, description="Maximum suites to return (1-100).")


class ListEvalSuitesItem(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    # The agent this suite is homed on (its default bucket); None = org-wide.
    home_agent_id: Optional[str] = None
    home_agent_name: Optional[str] = None
    # Set for a folder's own suite, which holds that folder's routing evals:
    # cases can't be moved in or out of it.
    folder_id: Optional[str] = None
    folder_name: Optional[str] = None
    # Cases in the suite that the caller may see; a suite can also hold cases
    # for agents they do not manage, which are not counted.
    case_count: int = 0
    draft_count: int = 0


class ListEvalSuitesOutput(BaseModel):
    success: bool
    items: List[ListEvalSuitesItem] = Field(default_factory=list)
    total: int = 0
    message: Optional[str] = None
