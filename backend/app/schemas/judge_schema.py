from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


def _stripped(value: Optional[str]) -> Optional[str]:
    return " ".join(value.split()) if isinstance(value, str) else value


class JudgeQuestionCreate(BaseModel):
    """A yes/no question asked about every answer. Yes is a problem."""
    question: str = Field(..., min_length=3, max_length=300)
    yes_when: Optional[str] = Field(default=None, max_length=1000)

    _strip = field_validator("question", "yes_when", mode="before")(_stripped)


class JudgeQuestionUpdate(BaseModel):
    question: Optional[str] = Field(default=None, min_length=3, max_length=300)
    yes_when: Optional[str] = Field(default=None, max_length=1000)

    _strip = field_validator("question", "yes_when", mode="before")(_stripped)


class JudgeQuestionSchema(BaseModel):
    id: str
    source: Literal["organization", "harness"]
    question: str
    yes_when: Optional[str] = None


class JudgeQuestions(BaseModel):
    """The questions of one harness, or of the organization (``own`` only).
    ``inherited``: the organization's, asked with this harness too."""
    own: List[JudgeQuestionSchema] = Field(default_factory=list)
    inherited: List[JudgeQuestionSchema] = Field(default_factory=list)
    can_edit: bool = False
    limit: int


class JudgeModel(BaseModel):
    id: str
    name: str
    # Two providers can serve a model of one name.
    provider: Optional[str] = None
    kind: Literal["chat", "decision"]


class JudgeModels(BaseModel):
    """What judges now when nothing is chosen, and what can be chosen."""
    automatic_first: Optional[JudgeModel] = None
    automatic_second: Optional[JudgeModel] = None
    first: List[JudgeModel] = Field(default_factory=list)
    second: List[JudgeModel] = Field(default_factory=list)
