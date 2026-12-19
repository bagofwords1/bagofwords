"""update_branding — the chat tool an admin uses to change the organization's
branding (Settings → Branding) from a conversation.

Contracts:
- Offered in chat and training, behind search when the organization defers
  built-in tools, never to sub-agents.
- Same gate as the Branding page: only ``manage_settings`` may change it;
  anyone else is refused before any card is shown.
- Never on a turn no person started (scheduled run, webhook, wake, eval).
- Same validation as the page; a refused value shows no card.
- Nothing is saved until the user confirms on the card, which lists exactly
  what would change. A decline or no answer saves nothing.
- Only the fields the call names change; they are laid over the theme as it
  is when the user confirms, not as it was when the card was drawn.
"""
import types
import uuid

import pytest

from tests.e2e.rbac.test_list_schema_tools import _h, run_async, world  # noqa: F401

pytestmark = pytest.mark.e2e

TOOL = "update_branding"
GOLD = {"mode": "dark", "accent": "#C9A46B", "background": "#0b0b0d", "font": "heebo",
        "heading_font": "frank-ruhl-libre", "radius": "round"}


def theme_of(test_client, world, actor="admin"):
    r = test_client.get("/api/organization/theme", headers=_h(world[actor]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()["theme"]


def save(test_client, world, **theme):
    r = test_client.put("/api/organization/theme", json=theme, headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()["theme"]


def drive(world, tool_input, *, actor="admin", decision=None, on_card=None, ctx_extra=None):
    """Run the tool as AgentV2 does. When the card shows, ``on_card`` runs
    (something else happening meanwhile) and the card is answered with
    ``decision``; ``None`` asserts no card is shown. Returns (output, events)."""
    from app.ai.registry import ToolRegistry
    from app.ai.tools.confirmation import resolve_confirmation
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User
    from app.services.tool_confirmation_service import ToolConfirmationService

    async def _fn(db, maker):
        report = await db.get(Report, world["report"]["id"])
        user = await db.get(User, world[actor]["user_id"])
        org = await db.get(Organization, world["org_id"])
        ctx = {"db": db, "session_maker": maker, "report": report, "user": user, "organization": org,
               "mode": "chat", "tool_call_id": str(uuid.uuid4()), **(ctx_extra or {})}
        events = []
        async for ev in ToolRegistry().get(TOOL).run_stream(tool_input, ctx):
            events.append(ev)
            if ev.type == "tool.confirmation":
                assert decision is not None, "unexpected confirmation card"
                if on_card:
                    on_card()
                cid = ev.payload["confirmation_id"]
                async with maker() as s2:
                    await ToolConfirmationService().resolve(
                        s2, confirmation_id=cid, approved=decision["approved"], remember=False,
                        user_id=str(user.id), response=decision.get("response"))
                resolve_confirmation(cid, {"approved": decision["approved"], "remember": False,
                                           "response": decision.get("response")})
        return [e for e in events if e.type == "tool.end"][-1].payload["output"], events
    return run_async(_fn)


def cards(events):
    return [e.payload for e in events if e.type == "tool.confirmation"]


def fields(changes):
    return {c["field"]: (c["before"], c["after"]) for c in changes}


# ── catalog ────────────────────────────────────────────────────────────────

def test_offered_in_chat_and_training_behind_search_and_never_to_sub_agents():
    from app.ai.context_profiles import EXTENDED_TOOLS
    from app.ai.registry import ToolRegistry
    from app.ai.sub_agent_profiles import BLOCKED_IN_SUB_AGENTS
    from app.ai.tools.deferred_tools import deferred_tool_names
    r = ToolRegistry()
    for mode in ("chat", "training", "knowledge"):
        names = set()
        for pt in ("action", "research"):
            names |= {t["name"] for t in r.get_catalog_for_plan_type(pt, mode=mode)}
        assert (TOOL in names) == (mode != "knowledge"), mode
    assert r.get_metadata(TOOL).required_permissions == ["manage_settings"]
    assert TOOL in BLOCKED_IN_SUB_AGENTS and TOOL in EXTENDED_TOOLS
    for mode in ("chat", "training"):
        assert TOOL in deferred_tool_names(mode, enabled=True)
    # One line is all the model sees while the tool is deferred. It has to say
    # that THIS user may use it (a line reading "admins only" made the model
    # send an admin away to find an admin) and that a card confirms it.
    summary = r.get_metadata(TOOL).summary
    assert "this admin user" in summary and "confirm on a card" in summary and len(summary) <= 160
    assert "only" not in summary.lower()


# ── gates ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("actor", ["viewer", "manager"])
def test_a_member_without_manage_settings_is_refused_before_any_card(test_client, world, actor):
    # `manager` manages an agent; that is not the organization's settings.
    out, events = drive(world, {"accent": "#0f766e"}, actor=actor)
    assert out["success"] is False and out["status"] == "permission_denied"
    assert not cards(events)
    assert theme_of(test_client, world)["accent"] is None


@pytest.mark.parametrize("extra", [
    {"head_completion": types.SimpleNamespace(trigger_source="wait", scheduled_prompt_id=None, webhook_id=None)},
    {"head_completion": types.SimpleNamespace(trigger_source=None, scheduled_prompt_id="sp-1", webhook_id=None)},
    {"head_completion": types.SimpleNamespace(trigger_source=None, scheduled_prompt_id=None, webhook_id="wh-1")},
    {"is_eval_run": True},
])
def test_a_turn_nobody_started_cannot_change_branding(test_client, world, extra):
    out, events = drive(world, {"accent": "#0f766e"}, ctx_extra=extra)
    assert out["success"] is False and out["status"] == "needs_person"
    assert not cards(events)
    assert theme_of(test_client, world)["accent"] is None


@pytest.mark.parametrize("bad,hint", [
    ({"accent": "teal"}, "colour"),
    ({"mode": "dark", "background": "#f5f5f5"}, "too light"),
    ({"mode": "light", "background": "#0b0b0d"}, "dark appearance"),
    ({"font": "comic-sans"}, "font"),
    ({"heading_font": "papyrus"}, "font"),
    ({"tagline": "x" * 60}, "tagline"),
    ({"greeting": {"xx": "hello"}}, "language"),
    ({}, "no field"),
    ({"reason": "just because"}, "no field"),
    ({"radius": "pill"}, "radius"),
])
def test_what_the_branding_page_would_refuse_shows_no_card(test_client, world, bad, hint):
    before = theme_of(test_client, world)
    out, events = drive(world, bad)
    assert out["success"] is False and out["status"] == "invalid", out
    assert out["errors"] and hint in " ".join(out["errors"]).lower(), out["errors"]
    assert not cards(events)
    assert theme_of(test_client, world) == before


# ── confirm ────────────────────────────────────────────────────────────────

def test_the_card_lists_exactly_what_changes_and_approval_saves_it(test_client, world):
    out, events = drive(world, {**GOLD, "reason": "Make it gold."}, decision={"approved": True})
    assert out["success"] is True and out["status"] == "updated", out
    card = cards(events)[0]
    assert card["tool_name"] == TOOL and card["action"] == "update" and card["reason"] == "Make it gold."
    assert fields(card["changes"]) == {
        "mode": ("system", "dark"), "accent": (None, "#c9a46b"), "background": (None, "#0b0b0d"),
        "font": (None, "heebo"), "heading_font": (None, "frank-ruhl-libre"), "radius": ("default", "round"),
    }
    assert card["current"]["mode"] == "system" and card["proposed"]["accent"] == "#c9a46b"
    saved = theme_of(test_client, world)
    assert (saved["mode"], saved["accent"], saved["background"]) == ("dark", "#c9a46b", "#0b0b0d")
    assert (saved["font"], saved["heading_font"], saved["radius"]) == ("heebo", "frank-ruhl-libre", "round")
    # Every member reads it, as when it is saved on the page.
    assert theme_of(test_client, world, "viewer")["accent"] == "#c9a46b"


def test_a_decline_saves_nothing_and_returns_the_note(test_client, world):
    out, events = drive(world, {"accent": "#0f766e"},
                        decision={"approved": False, "response": {"feedback": "darker please"}})
    assert out["success"] is False and out["status"] == "rejected" and out["feedback"] == "darker please"
    assert len(cards(events)) == 1
    assert theme_of(test_client, world)["accent"] is None


def test_only_the_named_fields_change(test_client, world):
    save(test_client, world, **{**GOLD, "tagline": "Goji · AI", "show_org_name": False, "apply_to_artifacts": True,
                                "home": {"greeting": {"en": "Hello {name}"}}})
    out, events = drive(world, {"accent": "#0f766e"}, decision={"approved": True})
    assert out["status"] == "updated"
    assert fields(cards(events)[0]["changes"]) == {"accent": ("#c9a46b", "#0f766e")}
    saved = theme_of(test_client, world)
    assert saved["accent"] == "#0f766e"
    assert (saved["mode"], saved["background"], saved["font"], saved["radius"]) == ("dark", "#0b0b0d", "heebo", "round")
    assert saved["tagline"] == "Goji · AI" and saved["show_org_name"] is False and saved["apply_to_artifacts"] is True
    assert saved["home"]["greeting"] == {"en": "Hello {name}"}


def test_a_field_sent_as_null_is_not_a_request_to_clear_it(test_client, world):
    save(test_client, world, **{**GOLD, "tagline": "Goji"})
    # A model that fills every optional argument with null means "leave it".
    out, events = drive(world, {"mode": None, "accent": None, "background": None, "font": None, "heading_font": None,
                                "radius": None, "tagline": None, "show_org_name": None, "apply_to_dashboards": True,
                                "greeting": None, "subtitle": None, "footer": None}, decision={"approved": True})
    assert out["status"] == "updated"
    assert fields(cards(events)[0]["changes"]) == {"apply_to_artifacts": (False, True)}
    saved = theme_of(test_client, world)
    assert saved["accent"] == "#c9a46b" and saved["tagline"] == "Goji" and saved["font"] == "heebo"


def test_default_clears_a_value(test_client, world):
    save(test_client, world, **{**GOLD, "tagline": "Goji"})
    out, events = drive(world, {"accent": "default", "heading_font": "DEFAULT", "tagline": "default"},
                        decision={"approved": True})
    assert out["status"] == "updated"
    assert fields(cards(events)[0]["changes"]) == {
        "accent": ("#c9a46b", None), "heading_font": ("frank-ruhl-libre", None), "tagline": ("Goji", None)}
    saved = theme_of(test_client, world)
    assert saved["accent"] is None and saved["heading_font"] is None and saved["tagline"] is None
    assert saved["font"] == "heebo" and saved["background"] == "#0b0b0d"


def test_leaving_the_dark_appearance_takes_its_page_colour_along(test_client, world):
    save(test_client, world, **GOLD)
    out, events = drive(world, {"mode": "light"}, decision={"approved": True})
    assert out["status"] == "updated"
    assert fields(cards(events)[0]["changes"]) == {"mode": ("dark", "light"), "background": ("#0b0b0d", None)}
    assert theme_of(test_client, world)["background"] is None


def test_home_page_texts_merge_by_language(test_client, world):
    out, _ = drive(world, {"greeting": {"he": "שלום {name}"}, "footer": {"en": "Goji Holdings"}}, decision={"approved": True})
    assert out["status"] == "updated"
    out, events = drive(world, {"greeting": {"en": "Welcome, {name}"}}, decision={"approved": True})
    assert fields(cards(events)[0]["changes"]) == {"greeting.en": (None, "Welcome, {name}")}
    home = theme_of(test_client, world)["home"]
    assert home["greeting"] == {"he": "שלום {name}", "en": "Welcome, {name}"} and home["footer"] == {"en": "Goji Holdings"}
    out, events = drive(world, {"greeting": {"he": ""}}, decision={"approved": True})
    assert fields(cards(events)[0]["changes"]) == {"greeting.he": ("שלום {name}", None)}
    assert theme_of(test_client, world)["home"]["greeting"] == {"en": "Welcome, {name}"}


def test_asking_for_what_is_already_there_shows_no_card(test_client, world):
    save(test_client, world, **GOLD)
    out, events = drive(world, {"accent": "#C9A46B", "mode": "dark"})
    assert out["success"] is True and out["status"] == "unchanged"
    assert not cards(events)


def test_an_edit_made_while_the_card_was_open_is_not_undone(test_client, world):
    save(test_client, world, **GOLD)
    # The admin (or another one) saves a tagline on the Branding page while the card waits.
    meanwhile = lambda: save(test_client, world, **{**GOLD, "tagline": "Saved on the page"})  # noqa: E731
    out, _ = drive(world, {"accent": "#0f766e"}, decision={"approved": True}, on_card=meanwhile)
    assert out["status"] == "updated"
    saved = theme_of(test_client, world)
    assert saved["accent"] == "#0f766e" and saved["tagline"] == "Saved on the page"


def test_reset_goes_back_to_the_stock_look_after_confirmation(test_client, world):
    save(test_client, world, **{**GOLD, "tagline": "Goji", "home": {"greeting": {"en": "Hi"}}})
    declined, events = drive(world, {"reset": True}, decision={"approved": False})
    assert declined["status"] == "rejected" and cards(events)[0]["action"] == "reset"
    assert theme_of(test_client, world)["accent"] == "#c9a46b"
    out, events = drive(world, {"reset": True}, decision={"approved": True})
    assert out["success"] is True and out["status"] == "reset"
    changed = fields(cards(events)[0]["changes"])
    assert changed["accent"] == ("#c9a46b", None) and changed["tagline"] == ("Goji", None) and "greeting.en" in changed
    r = test_client.get("/api/organization/theme", headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.json()["customized"] is False


def test_the_change_is_in_the_audit_log(test_client, world):
    drive(world, {"accent": "#0f766e"}, decision={"approved": True})

    async def _fn(db, _maker):
        from sqlalchemy import text
        rows = (await db.execute(text(
            "select action, user_id from audit_logs where organization_id = :o and action like 'settings.theme%'"
        ), {"o": world["org_id"]})).all()
        return [(r[0], r[1]) for r in rows]
    assert ("settings.theme_updated", world["admin"]["user_id"]) in run_async(_fn)
