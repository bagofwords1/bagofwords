"""Tool approvals in an app's own chat (``bow.conversations``).

A connector tool whose policy is "ask" pauses for an Allow / Deny. The report
page shows that card; for an app's chat the page that hosts the app shows it
(frontend ArtifactApprovalPrompt), when all of these hold:

* the hosting page says it can ask (``approvals: true`` on the message, set
  by the runtime broker, frontend/composables/useArtifactRuntime.ts, never by
  the app). The question is drawn and answered outside the app's sandboxed
  frame: the app is code its viewer did not write, so it is told that a tool
  waits but is given no way to answer. A client that does not say so keeps
  the old behaviour: nobody can answer, so the tool follows the
  organization's unattended setting (refused by default);
* for a viewer signed in through a host application (an embedded app), that
  application allows it (``HostApplication.allow_tool_approvals``, off by
  default). An app opened inside BOW needs no setting;
* the request is a connector tool's (``mcp_tool_policy``). A built-in tool's
  review has a card of its own that an app cannot draw; it is never offered
  here, so in an app's chat it still ends unanswered when its timeout passes.

The answer is always for this one call ("once"): an app's frame sits in
another system's page, so nothing a viewer clicks there becomes a standing
preference in their BOW workspace.
"""
from __future__ import annotations

import json
from typing import Optional

from app.errors import AppError, ErrorCode
from app.services.conversation_surface import is_app_conversation
from app.services.tool_confirmation_service import KIND_MCP_TOOL_POLICY, ToolConfirmationService

PLATFORM = "artifact_chat"
CONTEXT_KEY = "approvals"   # platform_context[...]: this message's chat shows approvals
MAX_DETAILS = 4000          # characters of the call's arguments an app is shown


def allowed(embed) -> bool:
    """Whether this viewer's session may be shown approvals at all. ``embed``
    is the request's embed context (core/embed_auth.py) or None for an app
    session, where the app is open inside BOW."""
    return embed is None or bool(getattr(embed.host, "allow_tool_approvals", False))


def run_shows_approvals(platform, platform_context) -> bool:
    """A run whose viewer can answer an approval: an app conversation's
    message that was sent with approvals on (set by the server, see
    routes/artifact_conversations.py)."""
    return (platform == PLATFORM and is_app_conversation(platform_context)
            and platform_context.get(CONTEXT_KEY) is True)


def _details(arguments, redaction, tool_execution_id) -> tuple[Optional[str], bool]:
    """(the call's arguments as the viewer may read them, whether they were
    cut): JSON text without internal keys, display-redacted (None when it
    cannot be), then bounded. Redacted whole before the cut: a value split by
    the cut would no longer match its rule and its head would be shown."""
    shown = {k: v for k, v in arguments.items() if not str(k).startswith("_")}
    if not shown:
        return "", False
    text = redaction.title(json.dumps(shown, ensure_ascii=False, indent=2, default=str), tool_execution_id)
    if not isinstance(text, str):
        return None, False
    return (text, False) if len(text) <= MAX_DETAILS else (text[:MAX_DETAILS] + "\n…", True)


def _target(arguments) -> Optional[str]:
    """Where a remote call runs (``user@server:port, shell``), which is part
    of what the viewer allows; None for a call with no such target."""
    target = arguments.get("_execution_target")
    if not isinstance(target, dict) or not target.get("server"):
        return None
    where = f"{target.get('username') or '?'}@{target['server']}:{target.get('port') or 22}"
    return f"{where}, {target['shell']}" if target.get("shell") else where


def public(payload, redaction, *, tool_id=None) -> Optional[dict]:
    """A confirmation (the ``tool.confirmation`` payload, live or rebuilt from
    its row) as an app's page is told about it, or None when it may not be
    answered there: a kind an app cannot answer, or a call that cannot be
    shown (the display redaction is unavailable). Nobody is asked to allow
    what they cannot read; such a call ends unanswered. ``tool_id`` is the id
    of the ``tool`` line it belongs to."""
    if not isinstance(payload, dict) or payload.get("kind") != KIND_MCP_TOOL_POLICY:
        return None
    confirmation_id = payload.get("confirmation_id")
    if not confirmation_id:
        return None
    te_id = payload.get("tool_execution_id")
    arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
    display = payload.get("display") if isinstance(payload.get("display"), dict) else {}
    name = str(payload.get("tool_name") or "Tool")
    title = name.replace("_", " ").strip().capitalize()
    if payload.get("connection_name"):
        title += f" · {payload['connection_name']}"
    title = redaction.title(title, te_id)
    details, truncated = _details(arguments, redaction, te_id)
    target = _target(arguments)
    shown_target = redaction.title(target, te_id) if target else None
    preview = display.get("preview") if isinstance(display.get("preview"), str) and display.get("preview") else None
    summary = redaction.title(preview, te_id) if preview else None
    if not title or details is None or (target and not shown_target) or (preview and not summary):
        return None
    return {
        "id": str(confirmation_id), "tool": str(tool_id) if tool_id else None, "name": name,
        "title": title, "summary": summary, "details": details or None, "details_truncated": truncated,
        "target": shown_target,
        "effect": display.get("effect") if isinstance(display.get("effect"), str) else None,
    }


def pending(blocks, redaction) -> list[dict]:
    """The approvals a message is waiting on, from its serialized blocks
    (a running tool's pending confirmation rides on its ``tool_execution``)."""
    out = []
    for b in sorted(blocks or [], key=lambda b: b.get("block_index") or 0):
        te = b.get("tool_execution") or {}
        if te.get("review_state") != "pending":
            continue
        shown = public(te.get("confirmation"), redaction, tool_id=b.get("id"))
        if shown is not None:
            out.append(shown)
    return out


def _not_found() -> AppError:
    return AppError.not_found(ErrorCode.CONVERSATION_NOT_FOUND, "Approval not found")


async def respond(db, thread, organization, user, confirmation_id: str, *, approved: bool) -> dict:
    """The viewer's Allow / Deny on an approval of their own conversation.

    Anything that is not exactly that reads as not found: another thread's or
    another user's request, another organization's, or a kind an app may not
    answer. The decision itself is the shared one (tool_confirmation_response)."""
    from app.services import tool_confirmation_response

    row = await ToolConfirmationService().get(db, confirmation_id)
    if (row is None or row.kind != KIND_MCP_TOOL_POLICY
            or str(row.report_id or "") != str(thread.id)
            or str(row.user_id or "") != str(user.id)
            or str(row.organization_id or "") != str(organization.id)):
        raise _not_found()
    completion_id = row.system_completion_id or row.head_completion_id
    if not completion_id:
        raise _not_found()
    done = await tool_confirmation_response.respond(
        db, completion_id=str(completion_id), confirmation_id=str(row.id),
        body={"approved": bool(approved), "permission_scope": "once"}, user=user, organization=organization)
    return {"id": str(row.id), "approved": bool(done.get("approved"))}
