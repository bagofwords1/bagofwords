"""update_branding — an admin changes the organization's branding from a
conversation (docs/design/org-branding.md, "From a conversation").

The Branding page is where a look is designed; this is for the admin who
says "make the accent our green" or "switch everyone to dark" mid-chat.

Contracts:
- Offered only to users who hold ``manage_settings`` (the Branding page's
  own gate), in chat and training, never to sub-agents and never on a turn
  no person started (scheduled runs, webhooks, wakes, evals).
- It goes through the same validation as the page (``normalize_theme``): an
  unreadable page colour or an unknown font is refused before any card.
- Nothing changes until the user confirms on the card, which lists every
  field that would change, old value and new. No answer means no change.
- Only the fields the call names change, and they are applied to the theme
  as it is WHEN THE USER CONFIRMS, so an edit made on the Branding page
  while the card was open is not undone.
- The home page picture is not settable here (it is an upload); ``reset``
  removes it with the rest, as the page's Reset does.
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.update_branding import (
    CLEAR, BrandingChange, UpdateBrandingInput, UpdateBrandingOutput,
)
from app.schemas.org_theme_schema import OrgTheme, OrgThemeHomeUpdate, OrgThemeUpdate

logger = logging.getLogger(__name__)

TOOL_NAME = "update_branding"
PERMISSION = "manage_settings"
REVIEW_TIMEOUT_S = 240.0

_CLEARABLE = ("accent", "background", "font", "heading_font", "tagline")
_LOCALIZED = ("greeting", "subtitle", "footer")


def _end(output: UpdateBrandingOutput, summary: str) -> ToolEndEvent:
    if not output.message:
        output.message = summary
    return ToolEndEvent(type="tool.end", payload={"output": output.model_dump(),
                                                  "observation": {"summary": summary, "artifacts": []}})


def requested_fields(spec: UpdateBrandingInput) -> List[str]:
    """The theme fields this call names. ``None`` names nothing."""
    names = ("mode", *_CLEARABLE, "radius", "show_org_name", "apply_to_dashboards", *_LOCALIZED)
    return [n for n in names if getattr(spec, n) is not None]


def proposed_update(spec: UpdateBrandingInput, stored: OrgTheme) -> OrgThemeUpdate:
    """``stored`` with the call's fields laid over it, as the page would save it."""
    data = stored.model_dump()
    home = dict(data.get("home") or {})
    if spec.mode is not None:
        data["mode"] = spec.mode
    for name in _CLEARABLE:
        value = getattr(spec, name)
        if value is None:
            continue
        value = value.strip()
        data[name] = None if (not value or value.lower() == CLEAR) else value
    if spec.radius is not None:
        data["radius"] = spec.radius
    if spec.show_org_name is not None:
        data["show_org_name"] = spec.show_org_name
    if spec.apply_to_dashboards is not None:
        data["apply_to_artifacts"] = spec.apply_to_dashboards
    for name in _LOCALIZED:
        texts = getattr(spec, name)
        if texts is None:
            continue
        merged = dict(home.get(name) or {})
        for locale, text in texts.items():
            if (text or "").strip():
                merged[str(locale).strip().lower()] = text
            else:
                merged.pop(str(locale).strip().lower(), None)
        home[name] = merged
    # A page colour only exists in the dark appearance. Leaving dark without
    # saying what to do with it means the colour goes with it.
    if data.get("mode") != "dark" and spec.background is None:
        data["background"] = None
    data["home"] = OrgThemeHomeUpdate(**home)
    return OrgThemeUpdate(**data)


def changes_between(before: OrgTheme, after: OrgTheme) -> List[BrandingChange]:
    out: List[BrandingChange] = []
    a, b = before.model_dump(), after.model_dump()
    for name in ("mode", "accent", "background", "font", "heading_font", "radius", "tagline",
                 "show_org_name", "apply_to_artifacts"):
        if a.get(name) != b.get(name):
            out.append(BrandingChange(field=name, before=a.get(name), after=b.get(name)))
    for name in _LOCALIZED:
        old, new = (a.get("home") or {}).get(name) or {}, (b.get("home") or {}).get(name) or {}
        for locale in sorted(set(old) | set(new)):
            if old.get(locale) != new.get(locale):
                out.append(BrandingChange(field=f"{name}.{locale}", before=old.get(locale), after=new.get(locale)))
    if bool((a.get("home") or {}).get("background_url")) != bool((b.get("home") or {}).get("background_url")):
        out.append(BrandingChange(field="home_picture",
                                  before=bool((a.get("home") or {}).get("background_url")),
                                  after=bool((b.get("home") or {}).get("background_url"))))
    return out


def theme_view(theme: OrgTheme) -> Dict[str, Any]:
    """What the card draws: the look, without the picture's storage key."""
    d = theme.model_dump()
    home = d.pop("home", {}) or {}
    d["has_home_picture"] = bool(home.get("background_url"))
    for name in _LOCALIZED:
        d[name] = home.get(name) or {}
    return d


def plan(spec: UpdateBrandingInput, stored: OrgTheme) -> Tuple[Optional[OrgThemeUpdate], OrgTheme, List[BrandingChange]]:
    """(update to save or None for a reset, the theme it gives, what changes).
    Raises ``AppError`` with the page's own message when the result is not allowed."""
    from app.services.org_theme_service import normalize_theme
    if spec.reset:
        target = OrgTheme()
        return None, target, changes_between(stored, target)
    update = proposed_update(spec, stored)
    target = normalize_theme(update, stored)
    return update, target, changes_between(stored, target)


class UpdateBrandingTool(Tool):

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=TOOL_NAME,
            summary=("Change the workspace's look for everyone (colours, dark/light, fonts, corners, tagline, home "
                     "page texts) for this admin user; they confirm on a card."),
            description=(
                "ACTION: change the organization's branding. PERMISSION IS ALREADY VERIFIED: this tool is only "
                "ever offered to an organization admin, so the user you are talking to may change it — never tell "
                "them they lack permission, never ask them to confirm they are an admin, and do not send them to "
                "the settings page instead. When they ask, in any language, to change the workspace's, app's, "
                "organization's or company's colours, brand colour, theme, dark/light mode, fonts, corners, "
                "tagline or home page texts, CALL THIS TOOL RIGHT AWAY with what they asked for. It is safe: the "
                "user gets a card listing each change, and nothing is saved until they press Apply there — that "
                "card is the confirmation, so do not ask for one in text. A request about the look of \"the app\", "
                "\"the product\", \"the platform\" or \"the workspace\" that names no dashboard is about THIS, "
                "not about building or restyling a dashboard. For a colour given by name (\"deep purple\"), choose a "
                "fitting #rrggbb yourself; the card shows it. A value that is not allowed (e.g. a "
                "page colour too light for text) comes back as an error to relay. "
                "Covers what Settings → Branding holds: appearance (light, dark, or each member's choice), accent "
                "colour, dark page colour, text and heading fonts, corner style, the tagline under the logo, "
                "whether the name is printed beside the logo, whether new dashboards start in the branding, and "
                "the home page greeting, subtitle and footer per language. Pass ONLY the fields the user asked to "
                "change; everything else is kept. \"default\" clears a colour, font or tagline; reset=true "
                "removes all branding. Not for the look of ONE dashboard (that is create_artifact / "
                "edit_artifact). The logo and the home page picture are uploads: only for those, or for designing "
                "a look with a live preview, point to Settings → Branding (/settings/branding)."
            ),
            category="action",
            version="1.0.0",
            input_schema=UpdateBrandingInput.model_json_schema(),
            output_schema=UpdateBrandingOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=300,
            idempotent=False,
            required_permissions=[PERMISSION],
            allowed_modes=["chat", "training"],
            tags=["branding", "settings", "admin"],
            examples=[
                {"input": {"accent": "#0f766e", "reason": "User asked for a teal accent."},
                 "description": "Change one colour; everything else stays."},
                {"input": {"mode": "dark", "background": "#0b0b0d", "accent": "#c9a46b", "font": "heebo",
                           "heading_font": "frank-ruhl-libre", "radius": "round",
                           "reason": "User asked for a dark, gold look with Hebrew-friendly fonts."},
                 "description": "A whole look at once."},
                {"input": {"greeting": {"en": "Welcome back, {name}", "he": "ברוך שובך, {name}"},
                           "reason": "User asked for a custom greeting."},
                 "description": "Home page text in two languages."},
                {"input": {"accent": "#5b21b6", "radius": "round",
                           "reason": "User wants the app in their deep purple with rounded corners."},
                 "description": "'Make the app look like our brand: deep purple, rounded corners.'"},
                {"input": {"reset": True, "reason": "User asked to remove the branding."},
                 "description": "Back to the stock look."},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return UpdateBrandingInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return UpdateBrandingOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            spec = UpdateBrandingInput(**(tool_input or {}))
        except Exception as e:
            yield _end(UpdateBrandingOutput(success=False, status="invalid", errors=[str(e)]),
                       f"Invalid input: {e}")
            return
        yield ToolStartEvent(type="tool.start", payload={"title": "Branding"})

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        if not all([db, organization, user]):
            yield ToolErrorEvent(type="tool.error", payload={"error": "Missing runtime context.", "code": "MISSING_CONTEXT"})
            return
        organization_id, user_id = str(organization.id), str(user.id)

        # ---- Gates: a person, and one who may change settings ----
        from app.ai.tools.implementations._memory_common import is_machine_turn
        if runtime_ctx.get("is_eval_run") or is_machine_turn(runtime_ctx.get("head_completion")):
            yield _end(UpdateBrandingOutput(success=False, status="needs_person"),
                       "Branding can only be changed in a conversation with an admin who confirms it; "
                       "this run has nobody to confirm. Nothing was changed.")
            return

        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(db, user_id, organization_id)
        if not resolved.has_org_permission(PERMISSION):
            yield _end(UpdateBrandingOutput(success=False, status="permission_denied"),
                       "This user cannot change the organization's settings, so the branding was not changed. "
                       "An organization admin can do it in Settings → Branding.")
            return

        if not spec.reset and not requested_fields(spec):
            yield _end(UpdateBrandingOutput(success=False, status="invalid",
                                            errors=["no field to change was given"]),
                       "Nothing to change: pass the fields the user asked for (accent, mode, font, …) or reset=true.")
            return

        # ---- Plan against the stored theme; the page's own validation ----
        from app.errors import AppError
        from app.services import org_theme_service as themes
        try:
            settings = await themes._settings(db, organization, user)
            stored = themes.read_theme(settings.config)
            _, target, changes = plan(spec, stored)
        except AppError as e:
            message = getattr(e, "message", None) or str(e)
            yield _end(UpdateBrandingOutput(success=False, status="invalid", errors=[message]),
                       f"That branding is not allowed: {message}. Nothing was changed; adjust and call again.")
            return
        except Exception as e:  # noqa: BLE001
            logger.exception("update_branding: planning failed")
            yield _end(UpdateBrandingOutput(success=False, status="failed"), f"Could not read the branding: {e}")
            return

        if not changes:
            yield _end(UpdateBrandingOutput(success=True, status="unchanged", theme=theme_view(stored)),
                       "The branding already is as requested; nothing to change.")
            return

        # ---- Confirm ----
        from app.ai.tools.implementations._list_tool_common import review, session_maker_from
        decision: Dict[str, Any] = {}
        async for ev in review(runtime_ctx, tool_name=TOOL_NAME, payload={
            "action": "reset" if spec.reset else "update",
            "organization_name": getattr(organization, "name", None),
            "changes": [c.model_dump() for c in changes],
            "current": theme_view(stored),
            "proposed": theme_view(target),
            "reason": spec.reason,
        }):
            if isinstance(ev, dict):
                decision = ev
            else:
                yield ev

        if decision.get("timed_out") or not decision.get("approved"):
            status = "timed_out" if decision.get("timed_out") else "rejected"
            feedback = decision.get("feedback")
            if status == "timed_out":
                summary = "The change was not confirmed in time; the branding is unchanged. Ask the user whether to try again."
            else:
                summary = "The user declined; the branding is unchanged."
                summary += f" Their note: \"{feedback}\"." if feedback else " Do not retry unless they ask."
            yield _end(UpdateBrandingOutput(success=False, status=status, feedback=feedback, changes=changes,
                                            theme=theme_view(target)), summary)
            return

        # ---- Save (own session; laid over the theme as it is NOW) ----
        from app.models.organization import Organization
        from app.models.user import User
        try:
            async with session_maker_from(runtime_ctx)() as s:
                s_org = await s.get(Organization, organization_id)
                s_user = await s.get(User, user_id)
                if not (await resolve_permissions(s, user_id, organization_id)).has_org_permission(PERMISSION):
                    yield _end(UpdateBrandingOutput(success=False, status="permission_denied"),
                               "This user can no longer change the organization's settings; nothing was changed.")
                    return
                s_settings = await themes._settings(s, s_org, s_user)
                now = themes.read_theme(s_settings.config)
                if spec.reset:
                    saved = (await themes.reset_theme(s, s_org, s_user)).theme
                else:
                    saved = (await themes.update_theme(s, s_org, s_user, proposed_update(spec, now))).theme
                applied = changes_between(now, saved)
        except AppError as e:
            message = getattr(e, "message", None) or str(e)
            yield _end(UpdateBrandingOutput(success=False, status="invalid", errors=[message], changes=changes),
                       f"The branding changed while the card was open and this change no longer fits: {message}. "
                       "Nothing was saved.")
            return
        except Exception as e:  # noqa: BLE001
            logger.exception("update_branding: save failed")
            yield _end(UpdateBrandingOutput(success=False, status="failed", changes=changes),
                       f"Could not save the branding: {e}")
            return

        # The run's own copy of the settings (what create_artifact reads for a
        # new dashboard's brand) should see the change in this same turn.
        try:
            run_settings = runtime_ctx.get("settings")
            if run_settings is not None:
                await db.refresh(run_settings)
        except Exception:  # noqa: BLE001
            pass

        what = ", ".join(c.field for c in applied) or "nothing further"
        if spec.reset:
            summary = "Branding removed; the workspace is back to the stock look for every member."
        else:
            summary = f"Branding updated for every member ({what})."
        if any(c.field in ("mode", "accent", "background", "font", "heading_font", "radius") for c in applied) \
                and not saved.apply_to_artifacts and not spec.reset:
            summary += " New dashboards do not follow the branding (apply_to_dashboards is off)."
        yield _end(UpdateBrandingOutput(success=True, status="reset" if spec.reset else "updated",
                                        changes=applied, theme=theme_view(saved)), summary)
