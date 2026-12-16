from typing import Any, Optional
from pydantic import BaseModel, Field, model_validator


class ClarifyQuestion(BaseModel):
    text: str = Field(
        ...,
        min_length=1,
        description="The question shown to the user. Keep it concise.",
    )
    options: Optional[list[str]] = Field(
        None,
        description=(
            "Clickable answer choices rendered as selectable chips. "
            "Omit for free-form text input. "
            "Do NOT add an 'Other' entry here — set `allow_other` instead."
        ),
    )
    allow_other: bool = Field(
        False,
        description=(
            "Set true when `options` may not cover every case. The UI then adds its own "
            "'Other' choice (in the user's language) with a text box for a custom answer. "
            "Ignored for free-form questions."
        ),
    )
    multi_select: bool = Field(
        False,
        description=(
            "Set true when the user may pick several of `options` at once "
            "(select-all-that-apply, e.g. 'which metrics should the dashboard include?'). "
            "Ignored for free-form questions. Defaults to single choice."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _question_as_text(cls, data: Any) -> Any:
        # Models asking a question name its field "question" (seen live on
        # Gemma 4, every T4 run): accept it as `text` when `text` is absent.
        if isinstance(data, dict) and "text" not in data and isinstance(data.get("question"), str):
            data = {**{k: v for k, v in data.items() if k != "question"}, "text": data["question"]}
        return data


class ClarifyInput(BaseModel):
    """Input schema for the clarify tool.

    Each entry in ``questions`` becomes an interactive form row: a chip-picker
    when ``options`` is supplied, a text field otherwise. All questions are
    shown at once; the user submits all answers in a single reply.
    """

    questions: list[ClarifyQuestion] = Field(
        ...,
        min_length=1,
        description="One or more questions to ask the user before proceeding.",
    )
    context: Optional[str] = Field(
        None,
        description="Brief internal note about why clarification is needed (not shown to the user).",
    )


class ClarifyOutput(BaseModel):
    """Output schema for the clarify tool."""

    status: str = Field(
        default="awaiting_response",
        description="Status of the clarification request.",
    )
