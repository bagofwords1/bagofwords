from typing import List, Optional
from pydantic import BaseModel, Field, model_validator


class MoveEvalsInput(BaseModel):
    """Input schema for ``move_evals`` — file one or more cases into a suite."""

    case_ids: List[str] = Field(
        ..., min_length=1, max_length=50,
        description="The eval cases to move (from search_evals). Up to 50 per call.",
    )
    suite_id: Optional[str] = Field(
        None, description="Destination suite id (from list_eval_suites). Give this OR suite_name.",
    )
    suite_name: Optional[str] = Field(
        None, min_length=1, max_length=200,
        description=(
            "Destination suite by name (case-insensitive, exact). Give this OR suite_id. "
            "If two suites share the name the call is rejected with both ids."
        ),
    )
    create_if_missing: bool = Field(
        False,
        description=(
            "With suite_name: create the suite when none has that name. It is homed on "
            "the single agent all moved cases target, or org-wide when they span several "
            "agents or none. Only when the user asked for a new suite."
        ),
    )

    @model_validator(mode="after")
    def _one_destination(self):
        if bool(self.suite_id) == bool(self.suite_name and self.suite_name.strip()):
            raise ValueError("Provide exactly one of suite_id or suite_name.")
        if self.create_if_missing and not self.suite_name:
            raise ValueError("create_if_missing needs suite_name.")
        self.case_ids = list(dict.fromkeys(str(c) for c in self.case_ids))
        return self


class MoveEvalsRejected(BaseModel):
    case_id: str
    case_name: Optional[str] = None
    reason: str
    message: Optional[str] = None


class MoveEvalsCandidate(BaseModel):
    id: str
    name: str
    home_agent_id: Optional[str] = None


class MoveEvalsOutput(BaseModel):
    success: bool
    suite_id: Optional[str] = None
    suite_name: Optional[str] = None
    created_suite: bool = False
    moved: List[str] = Field(default_factory=list)
    unchanged: List[str] = Field(default_factory=list)
    rejected: List[MoveEvalsRejected] = Field(default_factory=list)
    candidates: List[MoveEvalsCandidate] = Field(default_factory=list)
    rejected_reason: Optional[str] = None
    message: Optional[str] = None
