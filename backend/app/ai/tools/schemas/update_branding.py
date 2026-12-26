"""Schemas for ``update_branding``: an admin changes the organization's
branding (Settings → Branding) from a conversation, after confirming on a card.

Only the fields a call names change. A field left out is kept as it is —
never reset — so a model that sends ``null`` for everything it did not mean
to touch changes nothing. Clearing is explicit: ``"default"``.
"""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

# Clears a colour, a font or the tagline back to the stock value.
CLEAR = "default"

UpdateBrandingStatus = Literal[
    "updated", "reset", "unchanged", "rejected", "timed_out",
    "invalid", "permission_denied", "needs_person", "failed",
]

_LOCALIZED = (
    "Per language code (e.g. {\"en\": \"…\", \"he\": \"…\"}). Only the languages named change; "
    "an empty string removes that language's text."
)


class UpdateBrandingInput(BaseModel):
    """Name only what should change."""

    mode: Optional[Literal["system", "light", "dark"]] = Field(
        None, description="Appearance for every member: light, dark, or system (each member's own choice).")
    accent: Optional[str] = Field(
        None, description="Accent colour as #rrggbb; replaces the app's blue. \"default\" restores the stock blue.")
    background: Optional[str] = Field(
        None, description="Page colour of the DARK appearance as #rrggbb; it must be dark enough for white text "
                          "and needs mode \"dark\". \"default\" restores the stock dark page.")
    font: Optional[str] = Field(
        None, description="Text font: heebo, assistant, rubik, noto-sans-hebrew, open-sans or frank-ruhl-libre. "
                          "\"default\" restores the stock font.")
    heading_font: Optional[str] = Field(
        None, description="Heading font, from the same list. \"default\" makes headings use the text font.")
    radius: Optional[Literal["sharp", "default", "round"]] = Field(None, description="Corner style.")
    tagline: Optional[str] = Field(
        None, description="Short line under the logo in the sidebar (48 characters at most). \"default\" removes it.",
        max_length=200)
    show_org_name: Optional[bool] = Field(
        None, description="Whether the organization's name is printed beside its logo in the sidebar.")
    apply_to_dashboards: Optional[bool] = Field(
        None, description="Whether NEW dashboards start in this branding. Existing dashboards never change.")
    greeting: Optional[Dict[str, str]] = Field(
        None, description="Home page greeting; {name} stands for the reader's first name. " + _LOCALIZED)
    subtitle: Optional[Dict[str, str]] = Field(None, description="Line under the home page greeting. " + _LOCALIZED)
    footer: Optional[Dict[str, str]] = Field(None, description="Home page footer line. " + _LOCALIZED)
    reset: bool = Field(
        False, description="Remove ALL branding (colours, fonts, texts and the home page picture) and go back to "
                           "the stock look. Only when the user asked to remove or reset the branding; pass nothing else.")
    reason: Optional[str] = Field(
        None, max_length=300,
        description="ONE short sentence shown on the confirmation card: what the user asked for.")


class BrandingChange(BaseModel):
    field: str = Field(..., description="Theme field, e.g. accent, mode, greeting.he")
    before: Any = None
    after: Any = None


class UpdateBrandingOutput(BaseModel):
    success: bool
    status: UpdateBrandingStatus
    message: Optional[str] = None
    errors: List[str] = Field(default_factory=list)
    feedback: Optional[str] = Field(None, description="The user's note when they declined.")
    changes: List[BrandingChange] = Field(default_factory=list)
    # The branding in force after the call (or the proposal, when declined). UI only.
    theme: Optional[Dict[str, Any]] = None
