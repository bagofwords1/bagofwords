"""Organization branding (Settings → Branding): read, validate, store.

The theme lives at ``OrganizationSettings.config["theme"]`` and is written
only here: the generic settings writer refuses the key (see
``PROTECTED_CONFIG_KEYS``), so nothing reaches storage without passing
``normalize_theme``.
"""
import hashlib
import logging
import os
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Optional

from fastapi import UploadFile
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.ee.audit.service import audit_service
from app.errors import AppError, ErrorCode
from app.models.organization import Organization
from app.models.organization_settings import OrganizationSettings
from app.models.user import User
from app.schemas.org_theme_schema import (
    FOOTER_MAX,
    GREETING_MAX,
    SUBTITLE_MAX,
    TAGLINE_MAX,
    THEME_FONTS,
    OrgTheme,
    OrgThemeHome,
    OrgThemeResponse,
    OrgThemeUpdate,
    clean_text,
    is_hex_color,
)

logger = logging.getLogger(__name__)

THEME_KEY = "theme"

# A custom page colour must leave room for readable text. The client lays
# near-white text over it and derives every other neutral between the two, so
# the rule is one number: at least this contrast against white. The stock dark
# page (#111827) is 17.7:1; 12:1 keeps muted labels above WCAG AA (4.5:1).
BACKGROUND_MIN_CONTRAST = 12.0

BACKGROUND_MAX_BYTES = 5 * 1024 * 1024
BACKGROUND_MAX_PIXELS = 40_000_000
BACKGROUND_MAX_SIZE = (2560, 1600)
BACKGROUND_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
_BACKGROUND_FORMATS = {"PNG", "JPEG", "WEBP"}


# --- colour ----------------------------------------------------------------

def _channel(v: int) -> float:
    c = v / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_with_white(hex_color: str) -> float:
    return 1.05 / (relative_luminance(hex_color) + 0.05)


# --- normalization ---------------------------------------------------------

def _enabled_locales() -> List[str]:
    from app.settings.config import settings as app_settings
    return list(app_settings.bow_config.i18n.enabled_locales)


def _invalid(message: str, **params: Any) -> AppError:
    return AppError.bad_request(ErrorCode.VALIDATION, message, **params)


def _color(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None
    if not is_hex_color(value):
        raise AppError.bad_request(
            ErrorCode.THEME_COLOR_INVALID,
            f"'{field}' must be a colour like #1a2b3c",
            field=field,
        )
    return value.lower()


def _font(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None
    if value not in THEME_FONTS:
        raise _invalid(f"'{field}' is not an available font", field=field)
    return value


def _localized(values: Dict[str, str], field: str, limit: int, locales: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for locale, text in (values or {}).items():
        if locale not in locales:
            raise _invalid(f"'{field}' has a language that is not enabled: {locale}", field=field)
        text = clean_text(text)
        if not text:
            continue
        if len(text) > limit:
            raise _invalid(f"'{field}' can be at most {limit} characters", field=field, max=limit)
        out[locale] = text
    return out


def normalize_theme(update: OrgThemeUpdate, stored: OrgTheme) -> OrgTheme:
    """The theme to store for ``update``, or an ``AppError`` saying what to fix.

    ``stored`` supplies the background picture, which the update cannot set.
    """
    locales = _enabled_locales()
    accent = _color(update.accent, "accent")
    background = _color(update.background, "background")

    if background is not None:
        if update.mode != "dark":
            raise AppError.bad_request(
                ErrorCode.THEME_BACKGROUND_NEEDS_DARK,
                "A custom background colour needs the dark appearance",
            )
        if contrast_with_white(background) < BACKGROUND_MIN_CONTRAST:
            raise AppError.bad_request(
                ErrorCode.THEME_BACKGROUND_TOO_LIGHT,
                "The background colour is too light for readable text",
            )

    tagline = update.tagline
    if tagline is not None and len(tagline) > TAGLINE_MAX:
        raise _invalid(f"'tagline' can be at most {TAGLINE_MAX} characters", field="tagline", max=TAGLINE_MAX)

    return OrgTheme(
        mode=update.mode,
        accent=accent,
        background=background,
        font=_font(update.font, "font"),
        heading_font=_font(update.heading_font, "heading_font"),
        radius=update.radius,
        tagline=tagline,
        show_org_name=update.show_org_name,
        apply_to_artifacts=update.apply_to_artifacts,
        home=OrgThemeHome(
            background_key=stored.home.background_key,
            background_url=stored.home.background_url,
            background_focus=update.home.background_focus,
            background_mirror_rtl=update.home.background_mirror_rtl,
            greeting=_localized(update.home.greeting, "greeting", GREETING_MAX, locales),
            subtitle=_localized(update.home.subtitle, "subtitle", SUBTITLE_MAX, locales),
            footer=_localized(update.home.footer, "footer", FOOTER_MAX, locales),
        ),
    )


def read_theme(config: Optional[dict]) -> OrgTheme:
    """The stored theme, or the default one when nothing usable is stored.

    A row edited by hand, or written by a newer version, must not break every
    page of the workspace: anything that no longer validates reads as "no
    branding".
    """
    raw = (config or {}).get(THEME_KEY)
    if not isinstance(raw, dict):
        return OrgTheme()
    try:
        theme = OrgTheme(**raw)
    except Exception:
        logger.warning("Stored organization theme is not valid; rendering the stock theme")
        return OrgTheme()
    if theme.accent is not None and not is_hex_color(theme.accent):
        theme.accent = None
    if theme.background is not None and (
        not is_hex_color(theme.background)
        or theme.mode != "dark"
        or contrast_with_white(theme.background) < BACKGROUND_MIN_CONTRAST
    ):
        theme.background = None
    if theme.font not in THEME_FONTS:
        theme.font = None
    if theme.heading_font not in THEME_FONTS:
        theme.heading_font = None
    return theme


def _response(theme: OrgTheme) -> OrgThemeResponse:
    return OrgThemeResponse(
        theme=theme,
        customized=theme.model_dump() != OrgTheme().model_dump(),
        fonts=list(THEME_FONTS),
    )


# --- storage ---------------------------------------------------------------

async def _settings(db: AsyncSession, organization: Organization, current_user: User) -> OrganizationSettings:
    from app.services.organization_settings_service import OrganizationSettingsService
    return await OrganizationSettingsService().get_settings(db, organization, current_user)


async def _store(db: AsyncSession, settings: OrganizationSettings, theme: Optional[OrgTheme]) -> None:
    config = dict(settings.config or {})
    if theme is None:
        config.pop(THEME_KEY, None)
    else:
        config[THEME_KEY] = theme.model_dump()
    settings.config = config
    settings.updated_at = datetime.utcnow()
    flag_modified(settings, "config")
    db.add(settings)
    await db.commit()
    await db.refresh(settings)


async def _audit(db: AsyncSession, organization: Organization, user: User, settings: OrganizationSettings,
                 action: str, details: dict) -> None:
    try:
        await audit_service.log(
            db=db,
            organization_id=str(organization.id),
            action=action,
            user_id=str(user.id),
            resource_type="organization_settings",
            resource_id=str(settings.id),
            details=details,
        )
    except Exception:
        pass


async def get_theme(db: AsyncSession, organization: Organization, current_user: User) -> OrgThemeResponse:
    settings = await _settings(db, organization, current_user)
    return _response(read_theme(settings.config))


async def update_theme(db: AsyncSession, organization: Organization, current_user: User,
                       update: OrgThemeUpdate) -> OrgThemeResponse:
    settings = await _settings(db, organization, current_user)
    stored = read_theme(settings.config)
    theme = normalize_theme(update, stored)
    if theme.model_dump() != stored.model_dump():
        await _store(db, settings, theme)
        await _audit(db, organization, current_user, settings, "settings.theme_updated", {
            "mode": theme.mode,
            "accent": theme.accent,
            "background": theme.background,
            "font": theme.font,
            "heading_font": theme.heading_font,
            "radius": theme.radius,
            "show_org_name": theme.show_org_name,
            "apply_to_artifacts": theme.apply_to_artifacts,
        })
    return _response(theme)


async def reset_theme(db: AsyncSession, organization: Organization, current_user: User) -> OrgThemeResponse:
    """Back to the stock look: the theme and its background picture both go."""
    settings = await _settings(db, organization, current_user)
    stored = read_theme(settings.config)
    had_theme = isinstance((settings.config or {}).get(THEME_KEY), dict)
    await _discard_background(stored.home.background_key)
    if had_theme:
        await _store(db, settings, None)
        await _audit(db, organization, current_user, settings, "settings.theme_reset", {})
    return _response(OrgTheme())


# --- background picture ----------------------------------------------------

def _branding_dir() -> str:
    return os.path.abspath(os.path.join(os.getcwd(), "uploads", "branding"))


async def _discard_background(key: Optional[str]) -> None:
    if not key:
        return
    path = os.path.join(_branding_dir(), os.path.basename(key))
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
    from app.services import storage
    await storage.adiscard(path)


def _encode_background(raw: bytes) -> bytes:
    """Decode an upload and return the JPEG to serve.

    Re-encoding is the point, not a nicety: what we serve is pixels we wrote,
    never the bytes that were uploaded, so a file that only pretends to be an
    image cannot reach a browser.
    """
    try:
        image = Image.open(BytesIO(raw))
        if image.format not in _BACKGROUND_FORMATS:
            raise AppError.bad_request(ErrorCode.THEME_IMAGE_UNSUPPORTED, "Use a PNG, JPEG or WebP image")
        width, height = image.size
        if width * height > BACKGROUND_MAX_PIXELS:
            raise AppError.bad_request(ErrorCode.THEME_IMAGE_TOO_LARGE, "The image has too many pixels")
        image.load()
    except AppError:
        raise
    except Exception:
        raise AppError.bad_request(ErrorCode.THEME_IMAGE_INVALID, "The file is not a valid image")

    if image.mode in ("RGBA", "LA", "P"):
        # Flatten transparency onto black: the picture sits on a dark page.
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (0, 0, 0))
        flat.paste(rgba, mask=rgba.split()[-1])
        image = flat
    else:
        image = image.convert("RGB")
    image.thumbnail(BACKGROUND_MAX_SIZE, Image.Resampling.LANCZOS)
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=84, optimize=True, progressive=True)
    return buf.getvalue()


async def set_background(db: AsyncSession, organization: Organization, current_user: User,
                         file: UploadFile) -> OrgThemeResponse:
    content_type = (file.content_type or "").lower()
    if content_type not in BACKGROUND_TYPES:
        raise AppError.bad_request(ErrorCode.THEME_IMAGE_UNSUPPORTED, "Use a PNG, JPEG or WebP image")
    raw = await file.read(BACKGROUND_MAX_BYTES + 1)
    if len(raw) > BACKGROUND_MAX_BYTES:
        raise AppError.bad_request(
            ErrorCode.THEME_IMAGE_TOO_LARGE,
            "The image is too large",
            max_mb=BACKGROUND_MAX_BYTES // (1024 * 1024),
        )
    encoded = _encode_background(raw)

    settings = await _settings(db, organization, current_user)
    theme = read_theme(settings.config)

    base_dir = _branding_dir()
    os.makedirs(base_dir, exist_ok=True)
    digest = hashlib.sha256(encoded).hexdigest()[:20]
    filename = f"{organization.id}-bg-{digest}.jpg"
    path = os.path.join(base_dir, filename)
    with open(path, "wb") as fh:
        fh.write(encoded)
    from app.services import storage
    await storage.apersist(path, "image/jpeg")

    previous = theme.home.background_key
    theme.home.background_key = filename
    theme.home.background_url = f"/api/general/background/{filename}"
    await _store(db, settings, theme)
    if previous and previous != filename:
        await _discard_background(previous)
    await _audit(db, organization, current_user, settings, "settings.theme_background_uploaded", {"filename": filename})
    return _response(theme)


async def remove_background(db: AsyncSession, organization: Organization, current_user: User) -> OrgThemeResponse:
    settings = await _settings(db, organization, current_user)
    theme = read_theme(settings.config)
    key = theme.home.background_key
    if key:
        theme.home.background_key = None
        theme.home.background_url = None
        await _store(db, settings, theme)
        await _discard_background(key)
        await _audit(db, organization, current_user, settings, "settings.theme_background_removed", {})
    return _response(theme)
