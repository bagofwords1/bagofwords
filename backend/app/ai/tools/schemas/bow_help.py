from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.ai.bow_help import ACTIONS, EVERYDAY, EVERYDAY_LABEL


class BowHelpInput(BaseModel):
    """Search BOW's documentation, or read parts of it. Give ``query``,
    ``read``, or both."""

    query: Optional[str] = Field(
        None,
        description=(
            "What to look up, as a few ENGLISH keywords naming the feature or task, whatever language the user "
            "writes in: \"schedule report\", \"connect snowflake\", \"roles permissions\"."
        ),
        max_length=300,
    )
    read: Optional[List[str]] = Field(
        None,
        description=(
            "Up to 3 ids from earlier results to read in full: a section (\"using-bow/dashboards#share-and-schedule\") "
            "or a whole page (\"using-bow/dashboards\")."
        ),
        max_length=3,
    )
    wants_to: Optional[str] = Field(
        None,
        description=(
            "Set it whenever the user asks how to do something, or whether or why they can('t): the result then says "
            "if they are allowed to. Not for \"what is X\". "
            f"{EVERYDAY} = {EVERYDAY_LABEL}; "
            + "; ".join(f"{key} = {action.label}" for key, action in ACTIONS.items())
        ),
        json_schema_extra={"enum": [EVERYDAY, *ACTIONS]},
    )

    @field_validator("wants_to")
    @classmethod
    def _known_action(cls, value: Optional[str]) -> Optional[str]:
        # Only adds a permission note: an unknown value must not cost the answer.
        return value if value == EVERYDAY or value in ACTIONS else None


class BowHelpItem(BaseModel):
    id: str
    title: str
    heading: str = ""
    url: str
    # Markdown the agent read; empty when it only saw the snippet.
    text: str = ""
    snippet: str = ""
    truncated: bool = False


class BowHelpOutput(BaseModel):
    success: bool
    query: Optional[str] = None
    # True when the call asked for pages by id.
    read: bool = False
    items: List[BowHelpItem] = Field(default_factory=list)
    not_found: List[str] = Field(default_factory=list)
    message: Optional[str] = None
