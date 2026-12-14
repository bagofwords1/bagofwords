"""Admin-written HTML for outgoing email: clean it, and derive its text part.

An organization admin may design an email (today: the welcome email) in HTML.
That HTML is sent to every new member, so before it leaves -- and before the
settings page previews it -- anything that runs code or pulls in another page
is removed: scripts, frames, forms, plugins, ``on*`` handlers, ``javascript:``
links and script-like CSS. Layout, inline styles, ``<style>`` blocks, tables,
images and links stay, since that is what an email design is made of.

``html_to_text`` builds the plain-text part sent beside the HTML
(``multipart/alternative``), so text-only clients and spam filters get a
readable message.
"""

from __future__ import annotations

import re
from typing import List, Optional

import lxml.html

# Removed together with everything inside them. The raw-text elements
# (noscript, xmp, plaintext, listing, noembed, noframes) are parsed as markup
# by lxml but as text by a browser, so a comment or <style> inside them that
# lxml keeps whole could end early in a mail client and expose live markup.
_DROP_TAGS = {
    "script", "iframe", "frame", "frameset", "object", "embed", "applet",
    "form", "input", "button", "textarea", "select", "option", "base", "link",
    "svg", "math", "template", "portal", "noembed", "noframes",
    "noscript", "xmp", "plaintext", "listing",
}

# Attributes holding a URL a mail client may follow or fetch.
_URL_ATTRS = {
    "href", "src", "action", "formaction", "background", "poster", "lowsrc",
    "dynsrc", "cite", "longdesc", "srcset", "xlink:href", "ping",
}
_SAFE_SCHEMES = {"http", "https", "mailto", "tel", "cid"}
_DATA_IMAGE_RE = re.compile(r"^data:image/(png|jpe?g|gif|webp);base64,", re.I)
# Control characters and whitespace browsers ignore inside a scheme
# ("java\tscript:" is still javascript:).
_URL_NOISE_RE = re.compile(r"[\x00-\x20\x7f]+")
_SCHEME_RE = re.compile(r"^([a-z][a-z0-9+.\-]*):", re.I)
_BAD_CSS_RE = re.compile(
    r"expression\s*\(|javascript\s*:|vbscript\s*:|@import|behavior\s*:|-moz-binding",
    re.I,
)


# CSS escapes and comments ("java\\73 cript:", "expr/**/ession(") are
# undone before matching, so they cannot hide a pattern from _BAD_CSS_RE.
_CSS_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)", re.S)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def _css_is_bad(css: str) -> bool:
    def unescape(m):
        if m.group(1):
            try:
                return chr(int(m.group(1), 16))
            except (ValueError, OverflowError):
                return ""
        return m.group(2)
    plain = _CSS_ESCAPE_RE.sub(unescape, _CSS_COMMENT_RE.sub("", css))
    return bool(_BAD_CSS_RE.search(plain))


def _safe_url(value: str, *, image: bool) -> bool:
    compact = _URL_NOISE_RE.sub("", value or "")
    if not compact or compact.startswith(("#", "/", "?", ".")):
        return True
    if image and _DATA_IMAGE_RE.match(compact):
        return True
    match = _SCHEME_RE.match(compact)
    if not match:
        return True  # relative ("images/logo.png")
    return match.group(1).lower() in _SAFE_SCHEMES


def _parse(html: str):
    return lxml.html.document_fromstring(html or "<html><body></body></html>")


def sanitize_email_html(html: str) -> str:
    """``html`` with everything that can run code or embed a page removed.

    Always returns a whole document (``<!DOCTYPE html><html>...``), whether
    the admin wrote a full page or a fragment.
    """
    doc = _parse(html)

    for el in list(doc.iter()):
        tag = el.tag if isinstance(el.tag, str) else None
        if tag is None:
            continue  # comments (Outlook's <!--[if mso]> blocks) stay
        if tag.lower() in _DROP_TAGS:
            el.drop_tree()

    for el in list(doc.iter()):  # a list: <meta> elements are removed on the way
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        if tag == "meta" and el.get("http-equiv"):
            # <meta http-equiv="refresh"> redirects the reader.
            el.drop_tree()
            continue
        if tag == "style" and el.text and _css_is_bad(el.text):
            el.text = _BAD_CSS_RE.sub("", el.text)
            if _css_is_bad(el.text):
                # Hidden behind escapes or comments: the block can't be
                # repaired by removing the plain match, so it goes.
                el.drop_tree()
                continue
        for name in list(el.attrib):
            lname = name.lower()
            value = el.get(name) or ""
            if lname.startswith("on") or lname in {"formaction", "srcdoc"}:
                del el.attrib[name]
            elif lname in _URL_ATTRS:
                if lname == "srcset":
                    if not all(_safe_url(part.strip().split(" ")[0], image=True)
                               for part in value.split(",") if part.strip()):
                        del el.attrib[name]
                elif not _safe_url(value, image=lname in {"src", "background", "poster"}):
                    del el.attrib[name]
            elif lname == "style" and _css_is_bad(value):
                del el.attrib[name]

    return "<!DOCTYPE html>\n" + lxml.html.tostring(doc, encoding="unicode", method="html")


# -- plain-text part ----------------------------------------------------------

_BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "main", "aside",
    "table", "tr", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "pre", "hr", "center", "address",
}
_SKIP_TAGS = {"head", "style", "script", "title", "meta"}


def html_to_text(html: str) -> str:
    """A readable plain-text version of an HTML email.

    Paragraph-level elements become blank-line breaks, ``<br>`` a line break,
    list items "  - item", and a link whose text is not its address is written
    "text (address)".
    """
    doc = _parse(html)
    out: List[str] = []

    def emit(text: Optional[str]):
        if text:
            out.append(re.sub(r"\s+", " ", text))

    def walk(el):
        tag = el.tag.lower() if isinstance(el.tag, str) else None
        if tag is None:  # comment / processing instruction
            emit(el.tail)
            return
        if tag in _SKIP_TAGS:
            emit(el.tail)
            return
        if tag in _BLOCK_TAGS:
            out.append("\n\n")
        elif tag == "li":
            out.append("\n  - ")
        elif tag == "br":
            out.append("\n")
        elif tag in {"td", "th"}:
            out.append(" ")
        emit(el.text)
        for child in el:
            walk(child)
        if tag == "a":
            href = (el.get("href") or "").strip()
            label = re.sub(r"\s+", " ", el.text_content() or "").strip()
            if href and not href.startswith("#") and href != label:
                out.append(f" ({href.removeprefix('mailto:')})" if label else f" {href} ")
        if tag in _BLOCK_TAGS:
            out.append("\n\n")
        emit(el.tail)

    body = doc.find("body")
    walk(body if body is not None else doc)

    text = "".join(out)
    lines = [line.strip() for line in text.split("\n")]
    # "  - item" keeps its indent after the strip above.
    lines = [("  " + line) if line.startswith("- ") else line for line in lines]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def html_escape(value: Optional[str]) -> str:
    from markupsafe import escape
    return str(escape(value or ""))


__all__ = ["sanitize_email_html", "html_to_text", "html_escape"]
