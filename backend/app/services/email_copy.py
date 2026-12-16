"""Plain-text copy for transactional emails.

Kept as small pure functions returning (subject, body) so the wording lives in
one place, reads like a person wrote it, and is trivial to test/preview. BOW's
own bodies are plain text on purpose -- no HTML, no buttons; links go inline on
their own line so they stay clickable in any client. The one exception is an
organization's own welcome-email design (``welcome_email_html``), which an
admin may write in HTML.
"""

import re
from typing import Dict, List, Optional, Tuple

SIGNATURE = "BOW"


def invite_email(sign_up_url: str) -> Tuple[str, str]:
    subject = "Your team invited you to BOW"
    body = (
        "Hi,\n\n"
        "Your team is using BOW to work with their data -- asking questions, "
        "running analyses and building dashboards or automations, all just by "
        "typing what they want in plain language. They've invited you to join them.\n\n"
        "Set up your account here:\n"
        f"{sign_up_url}\n\n"
        "Hope to see you there,\n"
        f"{SIGNATURE}"
    )
    return subject, body


# Placeholders an organization's custom welcome email may use. Anything else in
# braces -- an unknown name, a stray "{" -- is left exactly as typed.
WELCOME_PLACEHOLDERS = ("name", "organization", "agents", "app_url")
WELCOME_SUBJECT_MAX = 200
WELCOME_BODY_MAX = 5000
WELCOME_HTML_MAX = 100_000
WELCOME_FORMATS = ("text", "html")

# The default copy written with placeholders: what the settings editor offers
# as a starting point. Sending with no customization still goes through
# ``welcome_email``'s own wording below, so untouched orgs see no change.
DEFAULT_WELCOME_SUBJECT = "Welcome to BOW, {name}!"
DEFAULT_WELCOME_BODY = (
    "Hi {name},\n\n"
    "Welcome to BOW! It's where you can ask questions about your data, run "
    "analyses and build dashboards or automations -- just by typing what you "
    "want in plain language.\n\n"
    "{agents}\n\n"
    "Whenever you're ready, jump in here:\n"
    "{app_url}\n\n"
    "Glad to have you on board,\n"
    f"{SIGNATURE}"
)

# The starting point an admin gets on switching the welcome email to HTML.
# Email-client-safe on purpose: one table layout, inline styles, no images and
# no web fonts, so it renders the same in Gmail, Outlook and Apple Mail.
DEFAULT_WELCOME_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Welcome to BOW</title>
</head>
<body style="margin:0;padding:0;background:#f4f5f7;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f7;padding:32px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:12px;font-family:Arial,Helvetica,sans-serif;color:#1f2937;">
          <tr>
            <td style="padding:28px 32px 8px;font-size:20px;font-weight:bold;">BOW</td>
          </tr>
          <tr>
            <td style="padding:8px 32px 0;font-size:15px;line-height:1.6;">
              <p style="margin:0 0 16px;">Hi {name},</p>
              <p style="margin:0 0 16px;">Welcome to BOW! It's where you can ask questions about your data, run analyses and build dashboards or automations -- just by typing what you want in plain language.</p>
              {agents}
            </td>
          </tr>
          <tr>
            <td style="padding:16px 32px 8px;">
              <a href="{app_url}" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-size:15px;font-weight:bold;padding:12px 22px;border-radius:8px;">Open BOW</a>
            </td>
          </tr>
          <tr>
            <td style="padding:16px 32px 28px;font-size:15px;line-height:1.6;">Glad to have you on board,<br>BOW</td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""

_PLACEHOLDER_RE = re.compile(r"\{(" + "|".join(WELCOME_PLACEHOLDERS) + r")\}")


def render_placeholders(text: str, values: Dict[str, str]) -> str:
    """Substitute the known ``{placeholders}`` in admin-written text.

    One regex pass over a fixed allow-list -- never ``str.format`` on user
    input, which would raise on a stray brace and expose attribute access.
    Substituted values are not scanned again, so an agent named "{app_url}"
    stays literal.
    """
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _agents_block(agent_names: List[str]) -> str:
    """The paragraph about the member's agents -- what ``{agents}`` renders to.

    It carries its own lead-in, so a member with no agents yet gets a sentence
    saying so instead of "you've got access to a few agents:" over nothing.
    """
    if not agent_names:
        return (
            "Your team hasn't connected any agents yet. As soon as they do, "
            "you'll be able to start chatting with them."
        )
    shown = agent_names[:5]
    lines = "\n".join(f"  - {n}" for n in shown)
    if len(agent_names) > len(shown):
        lines += f"\n  - …and {len(agent_names) - len(shown)} more"
    return f"You've already got access to a few agents to get you started:\n{lines}"


def _agents_html(agent_names: List[str]) -> str:
    """``{agents}`` in an HTML welcome email: the same paragraph as
    ``_agents_block``, as a lead-in paragraph and a bulleted list."""
    from app.services.email_html import html_escape

    if not agent_names:
        return (
            '<p style="margin:0 0 16px;">Your team hasn\'t connected any agents yet. '
            "As soon as they do, you'll be able to start chatting with them.</p>"
        )
    shown = agent_names[:5]
    items = "".join(f"<li>{html_escape(n)}</li>" for n in shown)
    if len(agent_names) > len(shown):
        items += f"<li>…and {len(agent_names) - len(shown)} more</li>"
    return (
        '<p style="margin:0 0 8px;">You\'ve already got access to a few agents to get you started:</p>'
        f'<ul style="margin:0 0 16px;padding-inline-start:22px;">{items}</ul>'
    )


def welcome_email_html(
    name: Optional[str],
    agent_names: List[str],
    app_url: str,
    *,
    html: str,
    organization_name: Optional[str] = None,
    fallback_name: Optional[str] = None,
    custom_subject: Optional[str] = None,
) -> Tuple[str, str, str]:
    """An organization's HTML welcome email: ``(subject, text, html)``.

    ``html`` is the admin's design with placeholders. Substituted values are
    HTML-escaped (a member named "<b>" stays text), then the whole result is
    cleaned by ``sanitize_email_html`` -- what the settings page previews is
    exactly what is sent. ``text`` is the plain-text part derived from it.
    """
    from app.services.email_html import html_escape, html_to_text, sanitize_email_html

    subject, _ = welcome_email(
        name, agent_names, app_url,
        organization_name=organization_name, fallback_name=fallback_name,
        custom_subject=custom_subject,
    )
    values = {
        "name": html_escape(name or fallback_name or ""),
        "organization": html_escape(organization_name or ""),
        "agents": _agents_html(agent_names),
        "app_url": html_escape(app_url),
    }
    rendered = sanitize_email_html(render_placeholders(html, values))
    return subject, html_to_text(rendered), rendered


def welcome_email(
    name: Optional[str],
    agent_names: List[str],
    app_url: str,
    *,
    organization_name: Optional[str] = None,
    fallback_name: Optional[str] = None,
    custom_subject: Optional[str] = None,
    custom_body: Optional[str] = None,
) -> Tuple[str, str]:
    """The welcome email. ``custom_subject`` / ``custom_body`` are an
    organization's own wording (with placeholders); each one left empty keeps
    the default for that part."""
    if custom_subject or custom_body:
        values = {
            # A custom greeting like "Hi {name}," must never read "Hi ,".
            "name": name or fallback_name or "",
            "organization": organization_name or "",
            "agents": _agents_block(agent_names),
            "app_url": app_url,
        }
        default_subject, default_body = welcome_email(name, agent_names, app_url)
        subject = default_subject
        if custom_subject:
            # A header: one line, whatever an agent or user name contains.
            subject = " ".join(render_placeholders(custom_subject, values).split()) or default_subject
        body = default_body
        if custom_body:
            body = render_placeholders(custom_body, values)
            # Collapse runs of blank lines the admin's own spacing may leave.
            body = re.sub(r"\n{3,}", "\n\n", body).strip("\n")
        return subject, body

    subject = f"Welcome to BOW, {name}!" if name else "Welcome to BOW"
    greeting = f"Hi {name}," if name else "Hi,"

    agents_block = _agents_block(agent_names)

    body = (
        f"{greeting}\n\n"
        "Welcome to BOW! It's where you can ask questions about your data, run "
        "analyses and build dashboards or automations -- just by typing what you "
        "want in plain language.\n\n"
        f"{agents_block}\n\n"
        "Whenever you're ready, jump in here:\n"
        f"{app_url}\n\n"
        "Glad to have you on board,\n"
        f"{SIGNATURE}"
    )
    return subject, body
