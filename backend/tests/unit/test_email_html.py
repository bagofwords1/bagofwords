"""Admin-written email HTML: what is removed, what stays, and its text part."""

from email import message_from_bytes

import pytest

from app.services.email_copy import DEFAULT_WELCOME_HTML, welcome_email_html
from app.services.email_html import html_to_text, sanitize_email_html

URL = "https://bow.example.com"


@pytest.mark.parametrize("dangerous, gone", [
    ("<script>alert(1)</script>", "alert"),
    ('<img src="x" onerror="alert(1)">', "onerror"),
    ('<a href="javascript:alert(1)">x</a>', "javascript"),
    ('<a href=" java\tscript:alert(1)">x</a>', "script:"),
    ('<a href="vbscript:x">x</a>', "vbscript"),
    ('<img src="data:text/html;base64,PHNjcmlwdD4=">', "data:text"),
    ('<iframe src="https://evil.example"></iframe>', "evil"),
    ('<object data="x.swf"></object>', "x.swf"),
    ('<form action="https://evil.example"><input name="p"></form>', "evil"),
    ('<meta http-equiv="refresh" content="0;url=https://evil.example">', "evil"),
    ('<base href="https://evil.example/">', "evil"),
    ('<link rel="stylesheet" href="https://evil.example/x.css">', "evil"),
    ('<svg><script>alert(1)</script></svg>', "alert"),
    ('<div style="width:expression(alert(1))">x</div>', "expression"),
    ('<style>@import url(https://evil.example/x.css); p{color:red}</style>', "@import"),
    # Parsed as markup by lxml, as raw text by a scripting browser.
    ("<noscript><!--</noscript><img src=x onerror=alert(1)>--></noscript>", "onerror"),
    ("<noscript><style></noscript><img src=x onerror=alert(1)></style></noscript>", "onerror"),
    ("<xmp><img src=x onerror=alert(1)></xmp>", "onerror"),
    # CSS escapes and comments must not hide a pattern.
    ('<div style="background:url(java\\73 cript:alert(1))">x</div>', "cript:"),
    ('<div style="width:expr/**/ession(alert(1))">x</div>', "ession("),
    ('<style>p{background:url(java\\73 cript:x)}</style>', "cript:"),
])
def test_code_and_embedded_pages_are_removed(dangerous, gone):
    assert gone not in sanitize_email_html(f"<p>keep</p>{dangerous}")
    assert "keep" in sanitize_email_html(f"<p>keep</p>{dangerous}")


def test_a_design_keeps_its_layout_styles_images_and_links():
    design = (
        "<html><head><style>.btn{color:#fff}</style></head><body>"
        '<!--[if mso]><p>outlook</p><![endif]-->'
        '<table role="presentation" width="100%"><tr><td style="padding:8px">cell</td></tr></table>'
        '<img src="https://cdn.example.com/logo.png" alt="Logo" width="120">'
        '<img src="data:image/png;base64,iVBORw0KGgo=">'
        '<a class="btn" href="https://bow.example.com/x?a=1&amp;b=2">Go</a>'
        '<a href="mailto:help@example.com">Help</a>'
        "</body></html>"
    )
    out = sanitize_email_html(design)
    for kept in (".btn{color:#fff}", "[if mso]", 'role="presentation"', 'style="padding:8px"',
                 "https://cdn.example.com/logo.png", "data:image/png;base64",
                 "https://bow.example.com/x?a=1&amp;b=2", "mailto:help@example.com"):
        assert kept in out, kept
    assert out.startswith("<!DOCTYPE html>")


def test_text_part_reads_like_an_email():
    text = html_to_text(
        "<html><head><title>T</title><style>p{}</style></head><body>"
        "<h1>Hello</h1><p>Line one<br>Line two</p>"
        "<ul><li>Sales</li><li>Finance</li></ul>"
        '<p><a href="https://bow.example.com">Open BOW</a> or '
        '<a href="https://bow.example.com">https://bow.example.com</a></p>'
        "</body></html>"
    )
    assert text == (
        "Hello\n\nLine one\nLine two\n\n  - Sales\n  - Finance\n\n"
        "Open BOW (https://bow.example.com) or https://bow.example.com"
    )


def test_a_link_with_no_text_is_not_glued_to_the_word_before_it():
    text = html_to_text('<p>Click<a href="https://x.example"><img src="a.png"></a>here</p>')
    assert text == "Click https://x.example here"


def test_placeholders_are_escaped_into_html():
    subject, text, html = welcome_email_html(
        '<img src=x onerror=alert(1)>', ["<b>Sales</b>"], URL,
        organization_name="A&B", html="<p>{name} @ {organization}</p>{agents}",
    )
    assert "<img" not in html and "&lt;img" in html
    assert "<li>&lt;b&gt;Sales&lt;/b&gt;</li>" in html
    assert "A&amp;B" in html
    assert text.startswith("<img src=x onerror=alert(1)> @ A&B"), "the text part is plain text"
    assert subject.startswith("Welcome to BOW")


def test_starting_design_renders_every_placeholder():
    _, text, html = welcome_email_html("Dana", [], URL, html=DEFAULT_WELCOME_HTML)
    assert "{" not in html
    assert f'href="{URL}"' in html
    assert "hasn't connected any agents yet" in text


def test_message_builder_sends_text_then_html():
    from app.services.email.message_builder import build_email

    msg = build_email(from_address="bow@example.com", from_name=None, to_address="a@example.com",
                      subject="S", body="plain", html_alternative="<p>rich</p>")
    parsed = message_from_bytes(msg.as_bytes())
    assert parsed.get_content_type() == "multipart/alternative"
    parts = [p.get_content_type() for p in parsed.get_payload()]
    assert parts == ["text/plain", "text/html"], "HTML last: the part clients prefer"
