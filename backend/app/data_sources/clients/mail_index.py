"""Full-text index of a mailbox, shared by the mail connectors.

A mail connection is live by default: every list, search and read goes to the
mail server. A connection admin can turn on an index for mail that everyone on
the connection reads the same way (a shared or team mailbox, or the mailbox of
a service account). The index then answers ``search_email`` from the words of
each message and, when asked for, of its attachments.

One message is one entry of the connection's full-text index
(``file_index_files`` / ``file_index_sections``, see ``_fulltext``):

    name section   subject, sender, recipients, folder, attachment names
    body sections  the message text, a few thousand characters each
    attachment     the text of each attached file, located by page / sheet /
    sections       offset inside that attachment

A hit therefore says where the words are: in the message itself, or in which
attachment and where in it. The attachment is then read with ``read_email``
and its ``<message id>#att:<n>:<name>`` id (``_email_text``).

Nothing here talks to a mail server. A connector lists its messages, hands
each one's RFC 822 bytes to ``message_sections`` and passes the result to the
index sink; ``crawl`` is that loop.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from app.data_sources.clients._email_text import (
    EmailAttachment,
    attachment_id,
    email_attachments,
    email_body_text,
    parse_email_bytes,
)
from app.data_sources.clients._fulltext import (
    FileSections,
    Section,
    sections_from_text,
    tokenize,
)
from app.data_sources.clients.progress import IndexingCancelled

logger = logging.getLogger(__name__)

# What the connection's "Search index" setting can be.
MAIL_INDEX_NONE = "none"                # live only (the default)
MAIL_INDEX_EMAILS = "emails"            # message headers and text
MAIL_INDEX_ATTACHMENTS = "attachments"  # messages and the text of their attachments
MAIL_INDEX_MODES = (MAIL_INDEX_NONE, MAIL_INDEX_EMAILS, MAIL_INDEX_ATTACHMENTS)

# Section kinds this module writes, next to ``name``.
KIND_BODY = "body"
KIND_ATTACHMENT = "attachment"

# How far back a mailbox is indexed when the connection does not say.
DEFAULT_LOOKBACK_DAYS = 365
MAX_LOOKBACK_DAYS = 3650
# Ceiling on messages indexed for one connection. A mailbox past it is indexed
# newest first up to the cap, and the run says so.
DEFAULT_MAX_MESSAGES = 50_000
# An attachment larger than this is indexed by name only and the message is
# recorded as partly indexed.
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
# Attachments of one message read for the index.
MAX_ATTACHMENTS_PER_MESSAGE = 50
# Message text kept for the index (a mail body past this is a pasted log).
MAX_BODY_CHARS = 2_000_000
# Characters of the message text stored with the entry, shown on a search hit.
PREVIEW_CHARS = 200
# Bumped when what is stored for a message changes, so every message is
# indexed again on the next run.
MAIL_INDEX_FORMAT = 1

# Inline pictures (signature logos, pasted screenshots) and calendar parts are
# attachments of the MIME message but not files a person attached.
_SKIPPED_ATTACHMENT_EXTS = {"ics", "vcf", "p7s", "p7m", "asc"}
_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "bmp", "webp", "svg", "tif", "tiff", "ico", "heic"}


def normalize_mail_index(value: Any) -> str:
    """The setting as one of ``MAIL_INDEX_MODES``; anything else reads as off."""
    mode = str(value or "").strip().lower()
    return mode if mode in MAIL_INDEX_MODES else MAIL_INDEX_NONE


def mail_index_mode(config: Any) -> str:
    """The index setting of a connection's config (dict or JSON string)."""
    if isinstance(config, str):
        import json
        try:
            config = json.loads(config or "{}")
        except ValueError:
            config = {}
    if not isinstance(config, dict):
        return MAIL_INDEX_NONE
    return normalize_mail_index(config.get("mail_index"))


def lookback_days(value: Any) -> int:
    try:
        days = int(value) if value not in (None, "") else DEFAULT_LOOKBACK_DAYS
    except (TypeError, ValueError):
        days = DEFAULT_LOOKBACK_DAYS
    return max(1, min(days, MAX_LOOKBACK_DAYS))


def lookback_start(days: Any, now: Optional[datetime] = None) -> datetime:
    """The oldest received time the index covers, as an aware UTC datetime."""
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    return now - timedelta(days=lookback_days(days))


# ------------------------------------------------------------------ versions


def message_version(received: Optional[str], size: Any, mode: str, folder: Optional[str] = None) -> str:
    """What makes a stored entry stale.

    A received message does not change, so its received time (and size, where
    the server reports one) identifies its content. The index setting is part
    of the version: switching between "emails" and "emails and attachments"
    indexes every message again. So is the folder, which is shown on a hit and
    filtered on: a message moved to another folder is refreshed. Read state and
    flags are left out on purpose: marking a message read must not send it back
    through text extraction.
    """
    return f"m{MAIL_INDEX_FORMAT}:{mode}:{received or ''}:{'' if size is None else size}:{folder or ''}"


# ------------------------------------------------------------------- quoting

# A reply repeats the mail it answers. Indexing that text again under every
# reply makes one sentence match a whole thread; the quoted part is dropped
# where it is unmistakably a quote. A forward is left whole: what it carries
# is usually not in the mailbox as a message of its own.
_REPLY_SUBJECT_RE = re.compile(r"^\s*(re|aw|sv|antw|odp)\s*(\[\d+\])?\s*:", re.IGNORECASE)
_QUOTE_MARKERS = (
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}\s*$", re.IGNORECASE),
    re.compile(r"^On .{4,200} wrote:\s*$", re.IGNORECASE),
    re.compile(r"^_{10,}\s*$"),
)
_HEADER_BLOCK_RE = re.compile(r"^(From|Von|De|Da|Van):\s.+$", re.IGNORECASE)
_HEADER_BLOCK_NEXT_RE = re.compile(r"^(Sent|Date|Gesendet|Envoy[ée]|Enviado|Inviato|Verzonden|Datum):\s.+$", re.IGNORECASE)


def strip_quoted_reply(text: str, subject: Optional[str] = None) -> str:
    """``text`` without the mail it quotes, when it is a reply.

    Lines starting with ``>`` are always quotes. A quoted block introduced by a
    marker ("On … wrote:", "-----Original Message-----", an Outlook
    ``From:`` / ``Sent:`` header block) is cut only when the subject says the
    message is a reply and not a forward. If cutting would leave nothing, the
    text is returned whole: an empty entry is worse than a repeated one.
    """
    if not text:
        return ""
    lines = text.splitlines()
    kept = [line for line in lines if not line.lstrip().startswith(">")]
    is_reply = bool(subject and _REPLY_SUBJECT_RE.match(subject))
    if is_reply:
        for i, line in enumerate(kept):
            stripped = line.strip()
            marker = any(p.match(stripped) for p in _QUOTE_MARKERS)
            if not marker and _HEADER_BLOCK_RE.match(stripped):
                following = [x.strip() for x in kept[i + 1:i + 4] if x.strip()]
                marker = bool(following and _HEADER_BLOCK_NEXT_RE.match(following[0]))
            if marker:
                # A bare rule of underscores only counts when a header block follows it.
                if re.match(r"^_{10,}\s*$", stripped):
                    following = [x.strip() for x in kept[i + 1:i + 3] if x.strip()]
                    if not (following and _HEADER_BLOCK_RE.match(following[0])):
                        continue
                kept = kept[:i]
                break
    out = "\n".join(kept).strip()
    return out or text.strip()


# ------------------------------------------------------------------ sections


def _ext(name: str) -> str:
    leaf = str(name or "").rsplit("/", 1)[-1]
    return leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""


def is_real_attachment(att: EmailAttachment) -> bool:
    """False for the parts of a message that are not files someone attached:
    inline pictures, calendar invitations, signatures."""
    ext = _ext(att.name)
    if ext in _SKIPPED_ATTACHMENT_EXTS:
        return False
    if att.mime in ("text/calendar", "application/pkcs7-signature", "application/pgp-signature"):
        return False
    # A picture is a real attachment when someone named it; the generated
    # "attachment-3.png" / "image001.png" of an inline logo is not.
    if (att.mime.startswith("image/") or ext in _IMAGE_EXTS) and re.match(
        r"^(attachment-\d+|image\d+|outlook-[\w-]+)\.\w+$", att.name, re.IGNORECASE
    ):
        return False
    return True


def _attachment_sections(att: EmailAttachment) -> Tuple[List[Section], str, int]:
    """(sections, status, characters) of one attachment's text.

    The bytes are written to a temporary file and split by the same code a
    file share uses, so "page 2" and "sheet 'Q1'" mean here what they mean
    there. Each section's location also names the attachment it belongs to.
    """
    from app.data_sources.clients._fulltext_extract import INDEXABLE_EXTS, file_sections_from_path

    where = {"attachment": att.name, "index": att.index}
    name_terms = tokenize(att.name)
    out: List[Section] = [Section(kind=KIND_ATTACHMENT, loc=dict(where), terms=name_terms)] if name_terms else []
    ext = _ext(att.name)
    if att.is_message:
        ext = "eml"
    if ext not in INDEXABLE_EXTS or not att.data:
        return out, "no_text", 0
    if att.size > MAX_ATTACHMENT_BYTES:
        return out, "partial", 0
    tmp = None
    try:
        handle, tmp = tempfile.mkstemp(prefix="bow-mail-att-", suffix=f".{ext}")
        with os.fdopen(handle, "wb") as fh:
            fh.write(att.data)
        from pathlib import Path
        doc, _sample = file_sections_from_path(Path(tmp), att.name, ext=ext)
    except IndexingCancelled:
        raise
    except Exception as exc:
        logger.debug("mail index: attachment %s skipped: %s", att.name, exc)
        return out, "error", 0
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    for section in doc.sections:
        if section.kind == "name":
            continue
        loc = dict(where)
        if section.kind == "page":
            loc["page"] = section.loc.get("page")
        elif section.kind == "sheet":
            loc["sheet"] = section.loc.get("sheet")
        else:
            loc["offset"] = section.loc.get("offset")
            loc["length"] = section.loc.get("length")
        out.append(Section(kind=KIND_ATTACHMENT, loc=loc, terms=section.terms))
    return out, doc.status, int(doc.chars or 0)


def _base_meta(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "subject": str(item.get("subject") or "").strip() or "(no subject)",
        "from": str(item.get("from") or "").strip(),
        "received": item.get("received"),
        "folder": str(item.get("folder") or "").strip() or None,
        "mailbox": item.get("mailbox") or None,
        "web_url": item.get("web_url") or None,
        "attachments": [],
    }


def _name_terms(item: Dict[str, Any], meta: Dict[str, Any], extra: Iterable[str]) -> List:
    words = [str(item.get("subject") or ""), meta.get("from") or "", meta.get("folder") or ""]
    words.extend(str(x) for x in extra if x)
    return tokenize("\n".join(words))


def error_sections(item: Dict[str, Any]) -> Tuple[FileSections, Dict[str, Any]]:
    """Entry of a message whose content could not be read: findable by
    subject and sender, and tried again on the next run."""
    meta = _base_meta(item)
    return FileSections(
        sections=[Section(kind="name", loc={}, terms=_name_terms(item, meta, ()))], status="error",
    ), meta


def sections_from_parts(
    item: Dict[str, Any],
    *,
    body: str,
    recipients: Iterable[str] = (),
    attachment_names: Iterable[str] = (),
) -> Tuple[FileSections, Dict[str, Any]]:
    """Index entry of a message from its already-extracted text.

    For the "emails" setting on a server that returns a message's text and its
    attachment names without the attachments themselves: nothing is downloaded
    that will not be indexed. Attachment names are searchable in this mode too
    ("the mail with contract.pdf" is a question about the message).
    """
    meta = _base_meta(item)
    names = [str(n) for n in attachment_names if n]
    meta["attachments"] = [{"name": n} for n in names[:MAX_ATTACHMENTS_PER_MESSAGE]]
    text = strip_quoted_reply(body or "", item.get("subject"))
    truncated = len(text) > MAX_BODY_CHARS
    text = text[:MAX_BODY_CHARS]
    meta["preview"] = " ".join(text.split())[:PREVIEW_CHARS] or None
    doc = FileSections(sections=[
        Section(kind="name", loc={}, terms=_name_terms(item, meta, [*recipients, *names])),
    ])
    doc.sections += sections_from_text(text, unit=KIND_BODY)
    doc.chars = len(text)
    if truncated:
        doc.status = "partial"
    return doc, meta


def message_sections(mime: bytes, item: Dict[str, Any], mode: str) -> Tuple[FileSections, Dict[str, Any]]:
    """Index entry of one message from its RFC 822 bytes.

    ``item`` is the connector's listing row (``subject``, ``from``,
    ``received``, ``folder``, ``mailbox``, ``web_url``). Recipients, the text
    and the attachments are taken from the MIME, so every connector indexes a
    message the same way. With the "attachments" setting each attached file's
    text is indexed too, located by page / sheet / offset inside it.

    Never raises for a bad message: one that cannot be parsed is recorded as
    ``error`` and stays findable by its subject and sender.
    """
    msg = parse_email_bytes(mime, "message.eml") if mime else None
    if msg is None:
        return error_sections(item)

    recipients = []
    for header in ("To", "Cc"):
        try:
            value = str(msg.get(header) or "")
        except Exception:
            value = ""
        if value:
            recipients.append(value)
    # A listing may carry the sender's display name only (Exchange); the
    # message itself has the address, which is what people search by.
    if "@" not in str(item.get("from") or ""):
        try:
            sender = " ".join(str(msg.get("From") or "").split())
        except Exception:
            sender = ""
        if "@" in sender or not str(item.get("from") or "").strip():
            item = {**item, "from": sender or item.get("from") or ""}

    attachments = [a for a in email_attachments(msg) if is_real_attachment(a)]
    doc, meta = sections_from_parts(
        item, body=email_body_text(msg), recipients=recipients,
        attachment_names=[a.name for a in attachments],
    )
    meta["attachments"] = [
        {"index": a.index, "name": a.name, "size": a.size} for a in attachments[:MAX_ATTACHMENTS_PER_MESSAGE]
    ]
    if mode == MAIL_INDEX_ATTACHMENTS:
        if len(attachments) > MAX_ATTACHMENTS_PER_MESSAGE:
            doc.status = "partial"
        for att in attachments[:MAX_ATTACHMENTS_PER_MESSAGE]:
            sections, status, chars = _attachment_sections(att)
            # The attachment's name is already in the name section.
            doc.sections += [x for x in sections if len(x.loc) > 2]
            doc.chars += chars
            if status in ("partial", "error"):
                doc.status = "partial"
    return doc, meta


# --------------------------------------------------------------------- crawl


def crawl(
    *,
    sink,
    mode: str,
    messages: Iterable[Dict[str, Any]],
    build: Callable[[Dict[str, Any]], Tuple[FileSections, Dict[str, Any]]],
    reporter=None,
    max_messages: int = DEFAULT_MAX_MESSAGES,
) -> Dict[str, int]:
    """Bring the index sink up to date with a mailbox listing.

    ``messages`` yields listing rows newest first (``id``, ``subject``,
    ``from``, ``received``, ``size``, ``folder``, ``mailbox``, ``web_url``).
    A message the sink already holds at the same version is skipped without
    being fetched, so a second run over an unchanged mailbox reads the
    listing and nothing else. ``build`` is called for the others: it fetches
    the message and returns its entry (``message_sections`` /
    ``sections_from_parts``).

    The sink commits as the crawl goes: an interrupted run keeps what it
    finished. Messages past ``max_messages`` are not seen, and the sink is told
    so nothing of theirs is removed from the index.
    """
    seen = fetched = failed = 0
    for item in messages:
        if seen >= max_messages:
            sink.walk_truncated = True
            break
        mid = str(item.get("id") or "")
        if not mid:
            continue
        seen += 1
        if reporter is not None:
            reporter.item(str(item.get("subject") or "(no subject)"), done=seen)
        version = message_version(item.get("received"), item.get("size"), mode, item.get("folder"))
        if sink.is_current(mid, version):
            continue
        try:
            doc, meta = build(item)
        except IndexingCancelled:
            raise
        except Exception as exc:
            # The message stays findable by subject and sender; the next run
            # tries its content again (an ``error`` entry is never "current").
            logger.info("mail index: a message could not be read: %s", type(exc).__name__)
            doc, meta = error_sections(item)
        if doc.status == "error":
            failed += 1
        fetched += 1
        sink.write(mid, mail_path(item), version, doc, meta=meta, doc_date=received_date(item.get("received")))
    sink.flush()
    return {"seen": seen, "fetched": fetched, "failed": failed}


def received_date(value: Any) -> Optional[datetime]:
    """A listing row's received time as naive UTC (how the index stores it)."""
    if not value:
        return None
    try:
        from app.data_sources.clients.mail_common import parse_mail_datetime
        moment = parse_mail_datetime(str(value))
    except ValueError:
        return None
    return moment.replace(tzinfo=None) if moment else None


def mail_path(item: Dict[str, Any]) -> str:
    """The entry's display path: folder and subject."""
    parts = [str(item.get("folder") or "").strip()]
    parts.append(str(item.get("subject") or "(no subject)").strip() or "(no subject)")
    return "/".join(p for p in parts if p)


# ------------------------------------------------------------------- results


def match_of(kind: str, loc: Dict[str, Any], message_id: str) -> Dict[str, Any]:
    """One place a hit was found, in the words the agent acts on."""
    if kind == KIND_ATTACHMENT:
        name = str(loc.get("attachment") or "")
        out: Dict[str, Any] = {
            "kind": KIND_ATTACHMENT,
            "attachment": name,
            "file_id": attachment_id(message_id, int(loc.get("index") or 0), name),
        }
        for key in ("page", "sheet", "offset", "length"):
            if loc.get(key) is not None:
                out[key] = loc[key]
        return out
    return {"kind": "name" if kind == "name" else KIND_BODY}


def match_label(match: Dict[str, Any]) -> str:
    """Short model-facing form of ``match_of``."""
    if match.get("kind") == "name":
        return "subject, people or an attachment's name"
    if match.get("kind") != KIND_ATTACHMENT:
        return "message text"
    where = ""
    if match.get("page") is not None:
        where = f", page {match['page']}"
    elif match.get("sheet") is not None:
        where = f", sheet '{match['sheet']}'"
    return f"attachment '{match.get('attachment')}'{where} [file_id={match.get('file_id')}]"


def entry_from_hit(file_id: str, meta: Dict[str, Any], sections: List[Tuple[str, Dict[str, Any]]],
                   status: str) -> Dict[str, Any]:
    """A search hit shaped like a live listing row, plus where it matched."""
    matches: List[Dict[str, Any]] = []
    seen = set()
    for kind, loc in sections:
        match = match_of(kind, loc, file_id)
        key = (match.get("kind"), match.get("file_id"), match.get("page"), match.get("sheet"))
        if key in seen:
            continue
        seen.add(key)
        matches.append(match)
    subject = meta.get("subject") or "(no subject)"
    return {
        "id": file_id,
        "name": subject,
        "path": subject,
        "mime_type": "message/rfc822",
        "from": meta.get("from") or "",
        "modified_at": meta.get("received"),
        "web_url": meta.get("web_url"),
        "preview": meta.get("preview"),
        "folder": meta.get("folder"),
        "mailbox": meta.get("mailbox"),
        "matches": matches,
        "index_status": status,
    }


# ------------------------------------------------------------------- queries

# `word:` that is part of ordinary text, not a search operator.
_NOT_OPERATORS = ("http", "https", "mailto")
_OPERATOR_RE = re.compile(r"(?<![\w@.])([A-Za-z]{2,16}):(?=\S)")
INDEX_QUERY_REFUSAL = (
    "the query uses search operators (`from:`, `subject:`, `is:`, AND, OR, NOT, `-word`) that the "
    "search index cannot enforce: it matches plain words and quoted phrases."
)


def index_query(query: str) -> Optional[str]:
    """A mail search query as plain words for the index, or None when it
    asks for something only the mail server can answer.

    The index matches words anywhere in a message, so it cannot keep a
    promise such as ``from:dana`` (a message from someone else that mentions
    Dana would match) or ``invoice OR receipt``. Any field operator
    (``from:``, ``subject:``, ``is:unread``, ``hasattachments:true``), any
    boolean operator (``AND``, ``OR``, ``NOT``) and any exclusion (``-word``)
    is left to the server. Plain words and quoted phrases are the index's.
    """
    text = str(query or "")
    for match in _OPERATOR_RE.finditer(text):
        # "http:" and times like "12:30" are not operators; anything else is.
        if match.group(1).lower() not in _NOT_OPERATORS:
            return None
    if re.search(r"(^|[\s(])(AND|OR|NOT)(?=[\s)]|$)", text) or re.search(r"(^|[\s(])-\w", text):
        return None
    text = " ".join(text.replace("(", " ").replace(")", " ").split())
    return text or None
