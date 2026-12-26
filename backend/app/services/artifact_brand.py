"""The organization's branding, carried into the dashboards it creates.

Settings → Branding has a switch, "Use this branding in dashboards". With it
on, a NEW dashboard starts in the organization's look: its accent (which also
leads the chart palette), its light or dark appearance, its dark page colour,
its corners, its fonts and its logo.

How it gets there: one line of code. When a page is created, the tool puts

    setBrand({"accent":"#c9a46b","mode":"dark",...})

at the top of the page's script. The sandbox runtime
(frontend/public/libs/artifact-globals.js) applies it underneath whatever the
page passes to ``setTheme``. Because the brand is part of the page's code:

* every host draws it the same way — the app, a shared link, a thumbnail, a
  PDF, the HTML export — with no host needing to know about branding;
* a dashboard that existed before has no such line and is never touched;
* an edit keeps it, since an edit keeps the code it does not change; and a
  rebuild of a dashboard carries over the line it had (or the lack of one);
* it is a default, not a rule: overrides the page passes to ``setTheme`` win,
  and the model removes or changes the line when the user asks for another
  look.

A rebrand therefore does not restyle dashboards made before it. That is the
intended reading of "only new dashboards".
"""
import base64
import json
import logging
import os
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization_settings import OrganizationSettings
from app.services.org_theme_service import read_theme

logger = logging.getLogger(__name__)

# The call as this module writes it: one line, JSON argument. Read back with
# the same pattern, so a hand-edited or multi-line call is simply left alone.
_CALL = re.compile(r"^[ \t]*setBrand\((\{.*\}|null)\);?[ \t]*$", re.MULTILINE)
_ANY_CALL = re.compile(r"\bsetBrand\s*\(")
_BABEL_OPEN = re.compile(r"<script\b[^>]*type=[\"']text/babel[\"'][^>]*>", re.IGNORECASE)
_ORG_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def brand_for_artifacts(config: Optional[dict], organization_id: Optional[str], *, has_logo: bool = False) -> Optional[dict]:
    """What ``setBrand`` should be given for this organization, or None.

    None when the switch is off or when the theme sets nothing a dashboard
    could wear — a line that changes nothing would only be noise in the code.
    """
    theme = read_theme(config)
    if not theme.apply_to_artifacts:
        return None
    brand: dict = {}
    if theme.accent:
        brand["accent"] = theme.accent
    if theme.mode in ("light", "dark"):
        brand["mode"] = theme.mode
    if theme.background and theme.mode == "dark":
        brand["background"] = theme.background
    if theme.radius in ("sharp", "round"):
        brand["radius"] = theme.radius
    if theme.font:
        brand["font"] = theme.font
    if theme.heading_font:
        brand["headingFont"] = theme.heading_font
    if has_logo and organization_id and _ORG_ID.match(str(organization_id)):
        # The organization, not a file: the logo is looked up when the page is
        # drawn, so replacing the logo updates every dashboard that shows it.
        brand["org"] = str(organization_id)
    return brand or None


def brand_call(brand: dict) -> str:
    # `</` cannot appear in these values (colours, enums, font keys, an id),
    # but the line lands inside a <script>, so make that true by construction.
    return "setBrand(" + json.dumps(brand, separators=(",", ":"), sort_keys=True).replace("</", "<\\/") + ")"


def existing_brand_call(code: Optional[str]) -> Optional[str]:
    """The ``setBrand(...)`` line a page already has, as written, or None."""
    match = _CALL.search(code or "")
    return match.group(0).strip() if match else None


def with_brand(code: str, call: Optional[str]) -> str:
    """``code`` with ``call`` as the first statement of its script.

    Left alone when there is nothing to add or the page already calls
    ``setBrand`` itself — the model wrote that on purpose (``setBrand(null)``
    is how a page declines the organization's look).
    """
    if not call or not code or _ANY_CALL.search(code):
        return code
    # A page's code lives in a `<script type="text/babel">`; anything else is
    # markup the runtime does not execute, where the line would be shown as
    # text instead of run.
    opening = _BABEL_OPEN.search(code)
    if not opening:
        return code
    return code[:opening.end()] + "\n" + call + "\n" + code[opening.end():].lstrip("\n")


def stamp(code: str, *, prior_code: Optional[str], brand: Optional[dict]) -> str:
    """``code`` as it is stored: a NEW page gets the organization's current
    brand; a rebuild keeps the line the page it replaces had, or the lack of
    one — an existing dashboard is never restyled behind its author, whatever
    the organization's branding has become since."""
    if prior_code:
        return with_brand(code, existing_brand_call(prior_code))
    return with_brand(code, brand_call(brand) if brand else None)


def brand_prompt(brand: dict) -> str:
    """What the author is told, so it designs with the brand and not against it."""
    parts = []
    if brand.get("accent"):
        parts.append(f"accent {brand['accent']} (also the lead chart colour)")
    if brand.get("mode"):
        parts.append(f"{brand['mode']} appearance")
    if brand.get("background"):
        parts.append(f"page colour {brand['background']}")
    if brand.get("radius"):
        parts.append(f"{brand['radius']} corners")
    if brand.get("font"):
        parts.append("its own text font")
    if brand.get("headingFont"):
        parts.append("its own heading font")
    lines = [
        "",
        "Organization brand. This organization's branding is applied to new dashboards: " + ", ".join(parts or ["its logo"]) + ".",
        "A `setBrand(...)` line is added at the top of the script for you; do not write or remove it. The one "
        "exception: when the user asks for this dashboard NOT to carry the organization's branding, write "
        "`setBrand(null)` as the first line of the script yourself, and nothing is added.",
        "Choose the theme for its structure and type scale, and leave out the setTheme overrides the brand already "
        "decides (accent, chart, mode, fontDisplay, fontBody, radius) — an override you pass wins over the brand, "
        "so pass one only when the user asked for a different look. Do not hard-code other accent colours.",
    ]
    if brand.get("org"):
        lines.append(
            "The organization's logo is shown in the page header automatically; do not draw a logo or a wordmark "
            "yourself. Place <OrgLogo /> only if it belongs somewhere else too."
        )
    return "\n".join(lines) + "\n"


def workspace_branding_note(dashboards_branded: bool) -> str:
    """For a user who holds ``update_branding``: the workspace's own look is
    that tool's business, not a dashboard's.

    Without it, a model that has just been told about dashboard branding reads
    "make everything light mode for everyone" as a question about dashboards
    (found live), and offers to build one.
    """
    lead = (
        "The above is about dashboards. " if dashboards_branded else
        ""
    )
    return (
        "\n" + lead + "Changing the ORGANIZATION'S branding itself — the look of the workspace for every member "
        "(colours, light/dark, fonts, corners, tagline, home page greeting/subtitle/footer) — is not a dashboard "
        "task: it is the `update_branding` tool, which this user, an organization admin, may use (if it is not in "
        "your tool list, find it with search_tools). Do not build or restyle a dashboard for such a request.\n"
    )


# --- the logo, for hosts with no network -----------------------------------

def brand_org_id(code: Optional[str]) -> Optional[str]:
    """The organization a page's ``setBrand`` line names for its logo."""
    call = existing_brand_call(code)
    if not call:
        return None
    try:
        payload = json.loads(call[call.index("(") + 1:call.rindex(")")])
    except (ValueError, TypeError):
        return None
    org = payload.get("org") if isinstance(payload, dict) else None
    return org if isinstance(org, str) and _ORG_ID.match(org) else None


async def organization_logo_path(db: AsyncSession, organization_id: str) -> Optional[str]:
    """Where the organization's current logo is on disk, or None."""
    if not organization_id or not _ORG_ID.match(str(organization_id)):
        return None
    settings = (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization_id))
    )).scalar_one_or_none()
    config = settings.config if settings is not None and isinstance(settings.config, dict) else {}
    key = (config.get("general") or {}).get("icon_key")
    if not key or key != os.path.basename(key):
        return None
    base_dir = os.path.realpath(os.path.join(os.getcwd(), "uploads", "branding"))
    path = os.path.realpath(os.path.join(base_dir, key))
    if not path.startswith(base_dir + os.sep):
        return None
    from app.services import storage
    if not await storage.aensure_local(path):
        return None
    return path


async def logo_data_uri(db: Optional[AsyncSession], code: Optional[str]) -> Optional[str]:
    """The logo a page shows, as a data URI.

    For the hosts that draw a page with no network — validation, thumbnails,
    PDF — where the page cannot fetch it. Best effort: a missing logo is a
    dashboard without one, never a failed render.
    """
    org = brand_org_id(code)
    if not org or db is None:
        return None
    try:
        path = await organization_logo_path(db, org)
        if not path:
            return None
        with open(path, "rb") as fh:
            return "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")
    except Exception:
        logger.debug("could not inline the organization logo", exc_info=True)
        return None
