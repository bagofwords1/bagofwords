"""Who gets help about BOW itself, and what the prompt says about it.

The agent answers product questions ("how do I invite someone?") from the
shipped docs through the ``bow_help`` tool. This module decides where the tool
is offered, writes the system prompt section that goes with it (only when the
tool is in the run's catalog, so the prompt never names a tool the model does
not have), and describes the asker's permissions for the tool's result.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from app.ai import bow_docs
from app.core.permission_resolver import FULL_ADMIN, ResolvedPermissions, resolve_permissions

logger = logging.getLogger(__name__)

TOOL_NAME = "bow_help"
ORG_SETTING = "enable_bow_help"
MODES = ("chat", "training")


@dataclass(frozen=True)
class Action:
    """Something people do in BOW that needs a permission."""

    label: str
    permission: str
    # The same thing allowed on single agents or connections: (type, permission).
    scoped: Optional[Tuple[str, str]] = None


# Everything a person who can chat may do with their own work. An explicit
# choice, so the model never has to pick the nearest permission instead and
# refuse someone who is allowed.
EVERYDAY = "everyday_work"
EVERYDAY_LABEL = (
    "ask questions, create, share, export and schedule reports and dashboards, upload files, use Excel or MCP")

ACTIONS: Dict[str, Action] = {
    "create_agents": Action("create agents", "create_data_source", ("connection", "create_data_sources")),
    "manage_agents": Action("change an agent's settings, tables and members", FULL_ADMIN, ("data_source", "manage")),
    "edit_instructions": Action(
        "publish instructions and skills", "manage_instructions", ("data_source", "manage_instructions")),
    "manage_evals": Action("create and run evals", "manage_evals", ("data_source", "manage_evals")),
    "add_connections": Action("add connections (databases, files, tools)", "create_connections"),
    "manage_connections": Action(
        "change existing connections", "manage_connections", ("connection", "manage_connection")),
    "create_broadcasts": Action("create broadcasts", "create_broadcasts"),
    "manage_members": Action("invite new people to the organization, change roles and groups", "manage_members"),
    "change_settings": Action(
        "change organization settings, AI settings and integrations (Slack, Teams, email…)", "manage_settings"),
    "manage_models": Action("manage LLM providers and models", "manage_llm"),
    "manage_sign_in": Action("manage sign-in providers (SSO)", "manage_identity_providers"),
    "manage_service_accounts": Action("manage service accounts", "manage_service_accounts"),
    "manage_sandboxes": Action("manage sandboxes", "manage_sandboxes"),
    "view_audit_logs": Action("view audit logs", "view_audit_logs"),
}


def enabled_for_org(organization_settings) -> bool:
    if organization_settings is None:
        return False
    try:
        config = organization_settings.get_config(ORG_SETTING)
    except Exception:
        return False
    return bool(getattr(config, "value", config))


def offered(*, organization_settings, mode, platform, platform_context=None, report=None,
            head_completion=None, is_sub_agent: bool = False) -> bool:
    """Whether this run may use BOW help: a person in the BOW web app, in chat
    or training. Every other surface names itself (``platform`` is None only
    for the web app), so a new channel is left out until someone adds it.

    An API key or an OAuth application calls the same routes as the web app
    and sends no platform; its request is marked programmatic instead. Eval
    runs keep the tool: they replay a person's prompt and must see what a
    person's chat sees.
    """
    from app.ai.tools.deferred_tools import is_automated_turn
    from app.core.request_origin import programmatic_request

    return bool(
        mode in MODES
        and not platform
        and not (isinstance(platform_context, dict) and platform_context.get("surface"))
        and getattr(report, "report_type", None) != "artifact_chat"
        and not is_sub_agent
        and not is_automated_turn(head_completion)
        and not programmatic_request()
        and enabled_for_org(organization_settings)
        and bow_docs.available()
    )


def in_catalog(planner_input) -> bool:
    return any(t.name == TOOL_NAME and t.is_active is not False
               for t in (getattr(planner_input, "tool_catalog", None) or []))


def system_text(planner_input) -> str:
    """The part of the system prompt about the product. The same for everyone
    in an organization, so it stays in the cached prefix."""
    if not in_catalog(planner_input):
        return ""
    from app.settings.config import settings
    return (
        f"ABOUT BOW (the product you run in, version {settings.PROJECT_VERSION})\n"
        "- BOW (Bag of words) is a platform for governed data agents: people connect data, build agents on it, "
        "ask questions in reports (chats), and share charts, dashboards and docs. You are its agent, under the name "
        "this organization gave you.\n"
        f"- A question about BOW itself — how to do something in it, what a feature, mode, setting, role or limit is, "
        f"whether it can do something — → call `{TOOL_NAME}` FIRST, even when you think you know, and answer from what "
        "it returns with a markdown link to the page. Write nothing before the call "
        "(no \"this is a question about BOW\"). Never state a menu, button, setting, default or limit the docs you "
        "read do not; no \"probably under…\". If they do not cover it, "
        "say so and stop there.\n"
        f"- Do not call it for questions about the organization's data (\"how many users signed up\", \"which agent sold "
        "most\"), or when the user asks you to DO something you have a tool for (build a dashboard, schedule this "
        "report): just do it.\n"
        f"- `{TOOL_NAME}` also returns whether this person is allowed to do it. If they are not, that is the answer: "
        "no steps.\n\n"
    )


async def describe_access(db, user, organization, action: Optional[str] = None) -> Dict[str, str]:
    """What to tell the model about the asker's permissions: ``verdict`` on
    ``action`` (a key of ACTIONS), and ``access``, everything they may and may
    not do. Empty when it cannot be told.

    For wording answers only. Nothing is granted by it: every route and tool
    checks permissions itself.
    """
    if db is None or user is None or organization is None:
        return {}
    try:
        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    except Exception:
        logger.warning("could not describe the user's access for bow_help", exc_info=True)
        return {}
    if not resolved.org_permissions:
        return {}  # resolution failed: say nothing rather than "can do nothing"

    if resolved.has_org_permission(FULL_ADMIN):
        out = {"access": "The user is an admin and may do everything in this organization."}
        if action in ACTIONS:
            out["verdict"] = f"The user is ALLOWED to {ACTIONS[action].label}."
        return out

    may, partly, not_allowed = [], [], []
    for item in ACTIONS.values():
        {"yes": may, "some": partly, "no": not_allowed}[_allowed(resolved, item)].append(item.label)
    access = f"Exact, from this user's account. They may: {'; '.join([EVERYDAY_LABEL, *may])}."
    if partly:
        access += f" Only on the agents or connections they were given that right on: {'; '.join(partly)}."
    if not_allowed:
        access += f" Not allowed to: {'; '.join(not_allowed)}."
    out = {"access": f"{access} Bring this up only if it answers the question."}
    if action == EVERYDAY:
        out["verdict"] = "Everyday work needs no special permission."
    elif action in ACTIONS:
        item = ACTIONS[action]
        out["verdict"] = {
            "yes": f"The user is ALLOWED to {item.label}.",
            "some": f"The user is allowed to {item.label}, but ONLY on the agents or connections they were given that "
                    "right on. Say so, then answer.",
            "no": f"The user is NOT ALLOWED to {item.label}, so they cannot follow these steps. Answer in one to three "
                  "sentences: they don't have permission for it, and an admin can do it for them or give them the "
                  "permission. Do NOT list the steps.",
        }[_allowed(resolved, item)]
    return out


def _allowed(resolved: ResolvedPermissions, action: Action) -> str:
    if resolved.has_org_permission(action.permission):
        return "yes"
    if action.scoped and any(
        kind == action.scoped[0] and resolved.has_resource_permission(kind, rid, action.scoped[1])
        for kind, rid in resolved.resource_permissions
    ):
        return "some"
    return "no"
