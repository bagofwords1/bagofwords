"""Pydantic schemas for the request_secret tool."""
from typing import Optional

from pydantic import BaseModel, Field


class RequestSecretInput(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description=(
            "The name to save the secret under: capital letters, digits and underscores, "
            "e.g. ACME_PORTAL_PASSWORD or STRIPE_API_KEY. Name the service and what it is."
        ),
    )
    description: str = Field(
        ...,
        min_length=1,
        max_length=300,
        description=(
            "One sentence on what the secret is and where it is used, e.g. 'Password for "
            "portal.acme.com' or 'Read-only API key for api.stripe.com, sent as a Bearer token'. "
            "Saved with the secret and shown to you in later conversations."
        ),
    )
    message: str = Field(
        ...,
        min_length=1,
        max_length=600,
        description=(
            "One or two sentences to the user, in their language: what you need, why, and that "
            "they should enter it in the box below and ask again. Shown as your reply. Never ask "
            "them to type the value in the chat."
        ),
    )
    title: Optional[str] = Field(
        None,
        description="Short active-voice status label shown to the user, e.g. 'Asking for the portal password'.",
    )


class RequestSecretOutput(BaseModel):
    success: bool
    name: Optional[str] = None
    description: Optional[str] = None
    # True when a secret of this name is already available: nothing was asked.
    already_available: bool = False
    message: Optional[str] = None
