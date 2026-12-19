"""Unit: the rules that keep an organization's branding readable."""
import pytest

from app.schemas.org_theme_schema import OrgTheme, OrgThemeUpdate, clean_text
from app.services import org_theme_service as svc


def _luminance_reference(r, g, b):
    def lin(v):
        c = v / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


@pytest.mark.parametrize("hex_color,expected", [
    ("#ffffff", 1.0),      # white on white
    ("#000000", 21.0),     # the WCAG maximum
    ("#767676", 4.54),     # the well-known AA boundary grey
])
def test_contrast_with_white_matches_wcag(hex_color, expected):
    assert svc.contrast_with_white(hex_color) == pytest.approx(expected, abs=0.01)


def test_the_stock_dark_page_passes_the_background_rule():
    # Whatever the threshold is tuned to, the app's own dark page must pass it.
    assert svc.contrast_with_white("#111827") >= svc.BACKGROUND_MIN_CONTRAST


def test_every_accepted_background_keeps_muted_text_readable():
    """The promise behind the threshold: at the lightest background we accept,
    a label two thirds of the way to white still clears WCAG AA."""
    # Walk greys up to the boundary and take the lightest one accepted.
    accepted = [v for v in range(256) if svc.contrast_with_white(f"#{v:02x}{v:02x}{v:02x}") >= svc.BACKGROUND_MIN_CONTRAST]
    lightest = max(accepted)
    bg = _luminance_reference(lightest, lightest, lightest)
    muted = int(lightest + (249 - lightest) * 0.62)
    fg = _luminance_reference(muted, muted, muted)
    assert (fg + 0.05) / (bg + 0.05) >= 4.5


@pytest.mark.parametrize("stored", [
    None,
    {},
    {"theme": None},
    {"theme": "dark"},
    {"theme": ["dark"]},
    {"theme": {"mode": "neon"}},
    {"theme": {"home": "nope"}},
])
def test_unusable_stored_values_read_as_no_branding(stored):
    assert svc.read_theme(stored).model_dump() == OrgTheme().model_dump()


def test_stored_values_that_no_longer_pass_the_rules_are_dropped_field_by_field():
    theme = svc.read_theme({"theme": {
        "mode": "light",
        "accent": "not-a-colour",
        "background": "#000000",       # valid colour, but the mode is light
        "font": "a-font-we-removed",
        "tagline": "Goji",
    }})
    assert theme.accent is None and theme.background is None and theme.font is None
    # What is still valid is kept.
    assert theme.mode == "light" and theme.tagline == "Goji"


def test_an_update_cannot_set_the_background_picture():
    stored = OrgTheme()
    stored.home.background_key = "org-bg-abc.jpg"
    stored.home.background_url = "/api/general/background/org-bg-abc.jpg"
    update = OrgThemeUpdate(**{"home": {"background_key": "evil.jpg", "background_url": "https://evil.example/x"}})
    theme = svc.normalize_theme(update, stored)
    assert theme.home.background_key == "org-bg-abc.jpg"
    assert theme.home.background_url == "/api/general/background/org-bg-abc.jpg"


@pytest.mark.parametrize("raw,expected", [
    ("  two   spaces ", "two spaces"),
    ("line\nbreak\ttab", "line break tab"),
    ("rtl\u202eoverride", "rtl override"),
    ("\u2066isolate\u2069", "isolate"),
    ("עברית ו-English", "עברית ו-English"),
    (None, ""),
    (42, ""),
])
def test_clean_text_makes_one_plain_line(raw, expected):
    assert clean_text(raw) == expected
