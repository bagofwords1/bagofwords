"""Locale-aware email rendering.

`render_notification_email` returns `(subject, html)` for a share/schedule
dispatch, and `render_scheduled_prompt_email` returns `(subject, html)` for
the scheduled-prompt result email. Both resolve strings via
`email_strings.strings_for(locale, type)` and render a shared Jinja2
template whose layout is RTL-aware.

Template lookup: `backend/app/templates/emails/*.jinja2`. We construct the
environment lazily so tests/imports don't pay the filesystem cost unless
an email is actually rendered.
"""
from __future__ import annotations

from html import escape as _html_escape
from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.schemas.notification_schema import NotificationType
from app.services.email_strings import (
    AUTOMATION_FAILED,
    CONNECTION_DOWN,
    CONNECTION_INDEXING_FAILED,
    CONNECTION_INDEXING_RECOVERED,
    CONNECTION_RESTORED,
    DASHBOARD_SCHEMA,
    SCHEDULED_PROMPT,
    direction_for,
    strings_for,
)

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "emails"
_env: Optional[Environment] = None


def _get_env() -> Environment:
    global _env
    if _env is None:
        _env = Environment(
            loader=FileSystemLoader(str(_TEMPLATES_DIR)),
            autoescape=select_autoescape(["html", "jinja2"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
    return _env


def _escape_user_text(text: str) -> str:
    """Escape user-provided plain text for safe inclusion in HTML.

    Used for the optional `message` field on share emails — this is
    end-user input and must never be rendered as HTML, so we escape it
    ourselves before handing a `| safe` value to the template. Newlines
    become <br> so line breaks survive the email client."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br>")
    )


def _format(template: str, **params) -> str:
    """str.format with missing-key tolerance: leaves {placeholders} intact
    rather than raising, so a misnamed key shows up in staging and not
    as a 500."""
    try:
        return template.format(**params)
    except (KeyError, IndexError):
        return template


def _stats_sentence(t: dict, exec_summary: Optional[dict]) -> str:
    if not exec_summary:
        return ""
    iters = int(exec_summary.get("iterations") or 0)
    queries = int(exec_summary.get("queries") or 0)
    if iters and queries:
        key = (
            "stats_iters_and_queries_"
            + ("one" if iters == 1 else "many")
            + "_"
            + ("one" if queries == 1 else "many")
        )
    elif iters:
        key = "stats_one_iter" if iters == 1 else "stats_many_iters"
    elif queries:
        key = "stats_one_query" if queries == 1 else "stats_many_queries"
    else:
        return ""
    template = t.get(key, "")
    return _format(template, iterations=iters, queries=queries)


def render_notification_email(
    notification_type: NotificationType,
    locale: str,
    *,
    share_url: str,
    report_title: str,
    sender_name: str,
    message: Optional[str] = None,
) -> tuple[str, str]:
    """Render (subject, html) for a share/schedule dispatch email.

    Subject, heading, and description strings accept `{report_title}` and
    `{sender_name}` placeholders. Both values can contain arbitrary HTML
    (report titles and user display names are free-text), and description
    is rendered with `| safe` in the template to let the string itself
    carry trusted `<strong>` markup. We therefore HTML-escape the
    untrusted substitutions before `_format` so an injected `<script>` or
    quote-break can't land inside the rendered HTML.

    The subject line is a plain string in a header — no HTML context —
    but we escape it anyway for consistency; unused HTML entities in a
    subject are harmless (most clients decode them, the rest show a few
    extra `&amp;` characters).
    """
    t = strings_for(locale, notification_type)
    dir_ = direction_for(locale)
    safe_title = _html_escape(report_title or "", quote=True)
    safe_sender = _html_escape(sender_name or "", quote=True)
    # Heading and subject templates render without `| safe`, so Jinja
    # auto-escapes — pass raw values to avoid double-escaping.
    # Description renders with `| safe` (so the intentional `<strong>`
    # survives) — so its substitutions must be pre-escaped.
    subject = _format(t.get("subject", ""), report_title=report_title, sender_name=sender_name)
    heading = _format(t.get("heading", ""), report_title=report_title, sender_name=sender_name)
    description = _format(t.get("description", ""), report_title=safe_title, sender_name=safe_sender)
    message_html = _escape_user_text(message) if message else ""

    env = _get_env()
    template = env.get_template("share.html.jinja2")
    html = template.render(
        locale=locale,
        dir=dir_,
        t=t,
        subject=subject,
        heading=heading,
        description=description,
        share_url=share_url,
        message_html=message_html,
    )
    return subject, html


def render_scheduled_prompt_email(
    locale: str,
    *,
    report_title: str,
    report_url: str,
    exec_summary: Optional[dict] = None,
    summary_html: str = "",
) -> tuple[str, str]:
    """Render (subject, html) for a scheduled-prompt result email.

    `summary_html` is pre-rendered HTML (from the caller's markdown->HTML
    conversion). It's trusted to be safe; do not pass user-controlled
    content without sanitization."""
    t = strings_for(locale, SCHEDULED_PROMPT)
    dir_ = direction_for(locale)
    # scheduled_prompt.html.jinja2 renders {{ intro_sentence }} without
    # `| safe`, so Jinja auto-escapes. Pass raw report_title; double-escaping
    # here would produce `&amp;amp;` in the final email.
    subject = _format(t.get("subject", ""), report_title=report_title)
    intro = _format(t.get("intro", ""), report_title=report_title)
    stats = _stats_sentence(t, exec_summary)
    intro_sentence = f"{intro} {stats}".strip() if stats else intro

    env = _get_env()
    template = env.get_template("scheduled_prompt.html.jinja2")
    html = template.render(
        locale=locale,
        dir=dir_,
        t=t,
        subject=subject,
        intro_sentence=intro_sentence,
        report_url=report_url,
        summary_html=summary_html,
    )
    return subject, html


def render_connection_status_email(
    locale: str,
    *,
    status: str,
    connection_name: str,
    link: str,
    error: str | None = None,
) -> tuple[str, str]:
    """Render (subject, html) for a shared-connection status email.

    ``status`` selects the string block: ``"down"``, ``"up"``,
    ``"indexing_failed"`` or ``"indexing_recovered"``. ``connection_name`` and
    ``error`` are passed raw and auto-escaped by the template (both are
    free-text), so an injected ``<script>`` or quote can't land in the HTML.
    """
    block = {
        "down": CONNECTION_DOWN,
        "indexing_failed": CONNECTION_INDEXING_FAILED,
        "indexing_recovered": CONNECTION_INDEXING_RECOVERED,
    }.get(status, CONNECTION_RESTORED)
    t = strings_for(locale, block)
    dir_ = direction_for(locale)
    subject = _format(t.get("subject", ""), name=connection_name)
    intro_sentence = _format(t.get("intro", ""), name=connection_name)

    env = _get_env()
    template = env.get_template("connection_status.html.jinja2")
    html = template.render(
        locale=locale,
        dir=dir_,
        t=t,
        subject=subject,
        intro_sentence=intro_sentence,
        link=link,
        error=error if status == "indexing_failed" else None,
    )
    return subject, html


def render_dashboard_schema_email(
    locale: str,
    *,
    agent_name: str,
    dashboards: list[dict],
    base_url: str,
) -> tuple[str, str]:
    """Render (subject, html) for "a schema change affects these dashboards".

    ``dashboards`` are the entries the recipient may see
    (dashboard_dependencies): title, link, status and problems. Names are
    free text, auto-escaped by the template."""
    t = strings_for(locale, DASHBOARD_SCHEMA)
    dir_ = direction_for(locale)
    base = base_url.rstrip("/")
    items = []
    for d in dashboards:
        lines = []
        for p in d.get("problems") or []:
            # One line per removed table or column, however many queries read it.
            if p.get("kind") == "table_removed":
                line = _format(t.get("table_removed", ""), table=p.get("table") or "")
                if line not in lines:
                    lines.append(line)
            elif p.get("kind") == "column_removed":
                line = _format(t.get("column_removed", ""), table=p.get("table") or "",
                               column=p.get("column") or "")
                if line not in lines:
                    lines.append(line)
            else:
                for r in p.get("retyped") or []:
                    line = _format(t.get("result_changed", ""), table=r.get("table") or "",
                                   column=r.get("column") or "", **{"from": r.get("from") or "?",
                                                                     "to": r.get("to") or "?"})
                    if line not in lines:
                        lines.append(line)
        will_fail = d.get("status") != "changed"
        items.append({"title": d.get("title") or "", "link": f"{base}{d.get('link') or ''}", "lines": lines,
                      "will_fail": will_fail, "status": t.get("will_fail" if will_fail else "changed", "")})
    subject = _format(t.get("subject", ""), agent=agent_name)
    intro_sentence = _format(t.get("intro", ""), agent=agent_name)
    template = _get_env().get_template("dashboard_schema.html.jinja2")
    html = template.render(locale=locale, dir=dir_, t=t, subject=subject, intro_sentence=intro_sentence,
                           dashboards=items, link=f"{base}/" if len(items) > 1 else None)
    return subject, html


def render_automation_failure_email(
    locale: str,
    *,
    automation_name: str,
    link: str,
    error_message: str = "",
    hint: Optional[str] = None,
    next_run_at: Optional[str] = None,
) -> tuple[str, str]:
    """Render (subject, html) for the owner's automation-failure email.

    Every value is passed raw: the template renders them without `| safe`, so
    Jinja escapes them. That matters most for `error_message`, which carries
    text straight from a model provider.

    `next_run_at` is a bare timestamp already rendered in the org's timezone;
    the sentence around it comes from this locale's catalog, so a German org
    does not get an English clause appended to an otherwise German email.
    """
    t = strings_for(locale, AUTOMATION_FAILED)
    dir_ = direction_for(locale)
    subject = _format(t.get("subject", ""), name=automation_name)
    intro_sentence = _format(t.get("intro", ""), name=automation_name)
    next_run_sentence = _format(t.get("next_run", ""), time=next_run_at) if next_run_at else ""

    env = _get_env()
    template = env.get_template("automation_failure.html.jinja2")
    html = template.render(
        locale=locale,
        dir=dir_,
        t=t,
        subject=subject,
        intro_sentence=intro_sentence,
        error_message=error_message or "",
        hint=hint or "",
        next_run_sentence=next_run_sentence,
        link=link,
    )
    return subject, html


def render_watch_email(locale: str, *, title: str, body: str, links: list) -> tuple[str, str]:
    """(subject, html) for a watch's message. The texts come localized from
    app/services/watch_text.py; the template escapes them. `links` = (label, url)."""
    html = _get_env().get_template("watch.html.jinja2").render(
        locale=locale, dir=direction_for(locale), title=title, body=body, links=links)
    return title, html
