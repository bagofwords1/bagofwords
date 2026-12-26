"""Organization branding: the look an organization gives its own workspace.

Stored as ``OrganizationSettings.config["theme"]``. Every field is optional
and the defaults mean "no branding": an organization that has never opened
the branding page stores nothing and renders exactly the stock app.

The theme is data, never CSS. The client derives the palettes it needs from a
few seed colours (``frontend/utils/brandTheme.ts``), so an organization cannot
write a selector, reach outside the documented variables, or produce a page
whose text is unreadable. See ``docs/design/org-branding.md``.
"""
import re
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

# Fonts bundled with the frontend build (frontend/utils/brandFonts.ts). Each
# one covers Hebrew and Latin, so a Hebrew workspace never falls back to a
# second face halfway through a sentence. Keep the two lists identical.
THEME_FONTS = (
    "heebo",
    "assistant",
    "rubik",
    "noto-sans-hebrew",
    "open-sans",
    "frank-ruhl-libre",
)

TAGLINE_MAX = 48
GREETING_MAX = 120
SUBTITLE_MAX = 160
FOOTER_MAX = 120

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
# C0/C1 controls and the bidi overrides/isolates: a tagline must not be able
# to reorder the text around it.
_CONTROL = re.compile(r"[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]")


def clean_text(value: Optional[str]) -> str:
    """One line of plain text: controls removed, whitespace collapsed."""
    if not isinstance(value, str):
        return ""
    return " ".join(_CONTROL.sub(" ", value).split())


def is_hex_color(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX.match(value))


class OrgThemeHome(BaseModel):
    """What the home page shows in place of the stock greeting and starters."""

    # Written only by the background upload endpoints.
    background_key: Optional[str] = None
    background_url: Optional[str] = None
    # Which part of the picture stays in view on a narrow window, as the
    # picture itself is drawn: its left edge, its middle or its right edge.
    background_focus: Literal["left", "center", "right"] = "center"
    # Flip the picture (and with it the side kept in view) in right-to-left
    # locales, for one whose subject sits on one side and would otherwise end
    # up against the sidebar.
    background_mirror_rtl: bool = False
    # Per locale. ``{name}`` in a greeting is replaced by the reader's first name.
    greeting: Dict[str, str] = Field(default_factory=dict)
    subtitle: Dict[str, str] = Field(default_factory=dict)
    footer: Dict[str, str] = Field(default_factory=dict)

    model_config = {"extra": "ignore"}


class OrgTheme(BaseModel):
    # "system" follows each reader's own choice (Profile → Appearance).
    mode: Literal["system", "light", "dark"] = "system"
    # Seed colours, "#rrggbb". The accent replaces the app's blue; the
    # background replaces the dark page colour and so needs ``mode: "dark"``.
    accent: Optional[str] = None
    background: Optional[str] = None
    font: Optional[str] = None
    heading_font: Optional[str] = None
    radius: Literal["sharp", "default", "round"] = "default"
    # A short line under the logo in the sidebar.
    tagline: Optional[str] = None
    # The organization's name next to its logo in the sidebar. Off is for a
    # logo that already spells the name; the client then gives the logo the
    # room. It only takes effect when the organization has a logo: without
    # one the name is the only thing identifying the workspace.
    show_org_name: bool = True
    # Start NEW dashboards in this look (accent, appearance, page colour,
    # corners, fonts, logo). Off by default: an organization that branded its
    # workspace did not thereby ask for its dashboards to change. See
    # app/services/artifact_brand.py.
    apply_to_artifacts: bool = False
    home: OrgThemeHome = Field(default_factory=OrgThemeHome)

    # A field a newer version stored must not make the whole theme unreadable.
    model_config = {"extra": "ignore"}

    @field_validator("accent", "background", mode="before")
    @classmethod
    def _blank_color_is_none(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("font", "heading_font", "tagline", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            v = clean_text(v)
            return v or None
        return v


class OrgThemeHomeUpdate(BaseModel):
    background_focus: Literal["left", "center", "right"] = "center"
    background_mirror_rtl: bool = False
    greeting: Dict[str, str] = Field(default_factory=dict)
    subtitle: Dict[str, str] = Field(default_factory=dict)
    footer: Dict[str, str] = Field(default_factory=dict)

    model_config = {"extra": "ignore"}


class OrgThemeUpdate(BaseModel):
    """The whole theme, as the branding page saves it. A field left out goes
    back to its default; the background picture is kept (it has its own
    endpoints)."""

    mode: Literal["system", "light", "dark"] = "system"
    accent: Optional[str] = None
    background: Optional[str] = None
    font: Optional[str] = None
    heading_font: Optional[str] = None
    radius: Literal["sharp", "default", "round"] = "default"
    tagline: Optional[str] = None
    show_org_name: bool = True
    apply_to_artifacts: bool = False
    home: OrgThemeHomeUpdate = Field(default_factory=OrgThemeHomeUpdate)

    model_config = {"extra": "ignore"}


class OrgThemeResponse(BaseModel):
    theme: OrgTheme
    # False when nothing is set: the client then applies no branding at all.
    customized: bool
    fonts: List[str]
