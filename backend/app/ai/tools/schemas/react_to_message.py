from typing import Literal, Optional

from pydantic import BaseModel, Field

ReactionName = Literal["thumbs_up", "heart", "check", "eyes", "laugh"]

# What WhatsApp is sent (and the report UI shows) for each name. The model
# picks a name, not a character: emoji have look-alike encodings.
REACTION_EMOJI = {
    "thumbs_up": "\U0001F44D",   # 👍
    "heart": "\u2764\ufe0f",     # ❤️
    "check": "\u2705",           # ✅
    "eyes": "\U0001F440",        # 👀
    "laugh": "\U0001F602",       # 😂
}


class ReactToMessageInput(BaseModel):
    """React to the user's latest message with one emoji."""

    reaction: ReactionName = Field(
        ...,
        description=(
            "thumbs_up / heart: answers a thank-you or a compliment. "
            "check: something the user asked you to do is done (only after it succeeded). "
            "eyes: you are starting on something that takes real work. laugh: the user made a joke."
        ),
    )
    is_full_reply: bool = Field(
        ...,
        description=(
            "true: the reaction is your whole reply; the turn ends and no text is sent. "
            "false: you still have work to do or an answer to write."
        ),
    )


class ReactToMessageOutput(BaseModel):
    success: bool
    reaction: ReactionName
    emoji: str
    is_full_reply: bool = False
    error: Optional[str] = None
