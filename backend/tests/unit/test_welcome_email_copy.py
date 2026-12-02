"""The welcome email's wording: default copy and organization overrides."""

from app.services.email_copy import (
    DEFAULT_WELCOME_BODY, DEFAULT_WELCOME_SUBJECT, render_placeholders, welcome_email,
)

URL = "https://bow.example.com"


def test_no_override_keeps_todays_email():
    assert welcome_email("Dana", ["Sales"], URL) == welcome_email(
        "Dana", ["Sales"], URL, organization_name="Acme", custom_subject=None, custom_body="")


def test_every_placeholder_renders():
    subject, body = welcome_email(
        "Dana", ["Sales", "Finance"], URL, organization_name="Acme",
        custom_subject="{name} @ {organization}",
        custom_body="{name}|{organization}|{app_url}\n{agents}",
    )
    assert subject == "Dana @ Acme"
    assert body.splitlines() == [
        "Dana|Acme|" + URL,
        "You've already got access to a few agents to get you started:",
        "  - Sales",
        "  - Finance",
    ]


def test_unknown_placeholders_and_stray_braces_are_kept_as_typed():
    for text in ("{nme} hi", "a { b", "}{", "{0}", "{name.__class__}", "{{name}}", "{}", "{agents"):
        out = render_placeholders(text, {"name": "Dana", "agents": "X"})
        known = text.replace("{name}", "Dana")
        assert out == known


def test_substituted_values_are_not_expanded_again():
    _, body = welcome_email("{app_url}", ["{organization}"], URL,
                            organization_name="Acme", custom_body="{name} {agents}")
    assert "{app_url}" in body and "{organization}" in body


def test_only_the_parts_that_are_customized_change():
    default_subject, default_body = welcome_email("Dana", ["Sales"], URL)
    subject, body = welcome_email("Dana", ["Sales"], URL, custom_subject="Hey {name}")
    assert (subject, body) == ("Hey Dana", default_body)
    subject, body = welcome_email("Dana", ["Sales"], URL, custom_body="Hi {name}")
    assert (subject, body) == (default_subject, "Hi Dana")


def test_subject_is_one_line_and_missing_name_falls_back():
    subject, body = welcome_email(None, [], URL, fallback_name="dana",
                                  custom_subject="Hi\r\n{name}\nthere", custom_body="Hi {name},\n\n{agents}\n\nBye")
    assert subject == "Hi dana there"
    assert body == (
        "Hi dana,\n\n"
        "Your team hasn't connected any agents yet. As soon as they do, "
        "you'll be able to start chatting with them.\n\nBye"
    )


def test_the_editor_starting_text_sends_todays_email():
    """The editor opens on DEFAULT_WELCOME_*. Sent as custom wording, unchanged,
    it must produce exactly the email an untouched organization sends -- with
    agents and without -- so a small edit never breaks the rest of the copy."""
    for agents in ([], ["Sales"], [f"agent {i}" for i in range(7)]):
        assert welcome_email(
            "Dana", agents, URL,
            custom_subject=DEFAULT_WELCOME_SUBJECT, custom_body=DEFAULT_WELCOME_BODY,
        ) == welcome_email("Dana", agents, URL), agents
