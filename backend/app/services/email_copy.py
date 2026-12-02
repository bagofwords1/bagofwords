"""Plain-text copy for transactional emails.

Kept as small pure functions returning (subject, body) so the wording lives in
one place, reads like a person wrote it, and is trivial to test/preview. Bodies
are plain text on purpose -- no HTML, no buttons; links go inline on their own
line so they stay clickable in any client.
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
