"""Pure helpers for broadcasts: merge fields, sample picking, prompt building
and the code checks run on every draft (docs/design/broadcasts-plan.md §6).

Nothing here touches the database or the network, so every rule is unit
testable on plain dicts.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Columns of the recipients table with a meaning of their own.
COL_SEND = "send"
COL_REASON = "reason"
COL_ANGLE = "angle"
COL_SUBJECT = "subject"
COL_BODY = "body"
CONTROL_COLUMNS = {COL_SEND, COL_REASON, COL_ANGLE, COL_SUBJECT, COL_BODY}

MAX_FILE_ROWS = 1000
MAX_INLINE_ROWS = 10
SAMPLE_COUNT = 4

# Any letter, not only ASCII: column names are often Hebrew or Arabic
# ({{סוכן}}, {{top1_לקוח}}), and an ASCII-only pattern left them unfilled
# without unknown_fields noticing.
_MERGE = re.compile(r"\{\{\s*([^\W\d][\w .\-]*)\s*\}\}")
AI_SLOT = "ai"


# ── values ────────────────────────────────────────────────────────────────

def plain(value: Any) -> Any:
    """A JSON-safe scalar for prompts and storage."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def plain_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k): plain(v) for k, v in (row or {}).items()}


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "n", "off", "none", "null")
    return bool(value)


def key_of(value: Any) -> str:
    """Normalised recipient key: matching is on strings, case-insensitive for
    emails, and 12 == 12.0 for numeric ids."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip().lower()


def first_name(name: Optional[str], email: Optional[str] = None) -> str:
    if name and name.strip():
        return name.strip().split()[0]
    if email and "@" in email:
        local = email.split("@", 1)[0]
        return re.split(r"[._\-+]", local)[0].capitalize()
    return ""


def preview_line(body: Optional[str], limit: int = 200) -> str:
    """First meaningful line of a message, for notification and chip previews:
    skips blank lines and a short salutation ("Hi Dana," / "Team:")."""
    lines = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]
    if len(lines) > 1 and len(lines[0]) <= 40 and lines[0][-1] in ",:":
        lines = lines[1:]
    return (lines[0] if lines else "")[:limit]


# ── merge fields ──────────────────────────────────────────────────────────

def merge_fields(facts: Dict[str, Any], *, name: Optional[str], email: Optional[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in (facts or {}).items():
        out[str(k).lower()] = fmt_value(v)
    out.setdefault("name", name or "")
    out.setdefault("email", email or "")
    out["first_name"] = first_name(name, email)
    return out


def fmt_value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        if v.is_integer():
            return f"{int(v):,}"
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def render(template: Optional[str], fields: Dict[str, str], ai_text: Optional[str] = None) -> str:
    """Fill ``{{field}}`` holes; ``{{ai}}`` takes the model's text. Unknown
    fields are left visible so the author sees the mistake in the sample."""
    if not template:
        return ai_text or ""

    def sub(m: re.Match) -> str:
        key = m.group(1).strip().lower()
        if key == AI_SLOT:
            return ai_text or ""
        if key in fields:
            return fields[key]
        return m.group(0)

    return _MERGE.sub(sub, template)


def template_fields(template: Optional[str]) -> List[str]:
    return [m.group(1).strip().lower() for m in _MERGE.finditer(template or "")]


def uses_ai_text(template: Optional[str]) -> bool:
    """Whether the model's text ends up in the message: it does with no
    template, or one with an ``{{ai}}`` slot (see ``render``)."""
    return not template or AI_SLOT in template_fields(template)


def unknown_fields(template: Optional[str], columns: Iterable[str]) -> List[str]:
    known = {c.lower() for c in columns} | {"name", "email", "first_name", AI_SLOT}
    return sorted({f for f in template_fields(template) if f not in known})


# ── samples ───────────────────────────────────────────────────────────────

def _numeric(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        f = float(v)
        return None if math.isnan(f) else f
    return None


def pick_samples(rows: Sequence[Dict[str, Any]], key_column: Optional[str], n: int = SAMPLE_COUNT) -> List[Tuple[int, str]]:
    """Indexes of up to ``n`` rows covering the range: top, median, bottom and
    an edge case (an empty/zero value, else the second row). Ranked on the
    first numeric column that is not the key. Returns [(index, label)]."""
    if not rows:
        return []
    cols = [c for c in rows[0].keys() if c != key_column and c.lower() not in CONTROL_COLUMNS]
    metric = next((c for c in cols if any(_numeric(r.get(c)) is not None for r in rows)), None)
    picked: List[Tuple[int, str]] = []

    def add(i: int, label: str):
        if i not in [p[0] for p in picked] and len(picked) < n:
            picked.append((i, label))

    if metric is None:
        for i in range(min(n, len(rows))):
            add(i, "row")
        return picked
    ranked = sorted(
        [i for i in range(len(rows)) if _numeric(rows[i].get(metric)) is not None],
        key=lambda i: _numeric(rows[i].get(metric)), reverse=True,
    )
    if ranked:
        add(ranked[0], "top")
        add(ranked[len(ranked) // 2], "median")
        add(ranked[-1], "bottom")
    edge = next((i for i, r in enumerate(rows)
                 if any(r.get(c) in (None, "", 0) for c in cols)), None)
    if edge is not None:
        add(edge, "edge")
    for i in range(len(rows)):
        add(i, "row")
    return picked


# ── prompt ────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = (
    "You write one short internal message from a data team to ONE person, based only on the data given. "
    "Rules: use only numbers that appear in DATA (you may round, but do not compute new figures unless the "
    "instructions ask for a difference or percentage of two given values); never mention any other person "
    "by name unless they appear in SHARED; do not invent facts; be specific, friendly and brief "
    "(under 120 words unless told otherwise); plain text, no markdown headings. "
    'Reply with JSON only: {"subject": str, "body": str, "short_body": str} where short_body is one line '
    "under 160 characters for chat previews."
)


def build_prompt(
    *,
    instructions: str,
    template: Optional[str],
    subject_template: Optional[str],
    person: Dict[str, Any],
    facts: Dict[str, Any],
    inline_rows: Dict[str, List[Dict[str, Any]]],
    shared: Dict[str, List[Dict[str, Any]]],
    angle: Optional[str] = None,
    locale: Optional[str] = None,
) -> str:
    parts = [f"INSTRUCTIONS:\n{instructions.strip()}"]
    if angle:
        parts.append(f"ANGLE FOR THIS PERSON:\n{angle}")
    if template:
        if AI_SLOT in template_fields(template):
            parts.append("The text you write replaces {{ai}} in this template (write only that part, as body):\n" + template)
        else:
            parts.append("Follow this template's structure:\n" + template)
    if subject_template:
        parts.append(f"SUBJECT (keep it, fill fields): {subject_template}")
    parts.append("RECIPIENT:\n" + json.dumps(plain_row(person), ensure_ascii=False))
    parts.append("DATA (this person's row):\n" + json.dumps(plain_row(facts), ensure_ascii=False))
    for step, rows in (inline_rows or {}).items():
        parts.append(f"DATA (this person's {step} rows):\n" + json.dumps([plain_row(r) for r in rows], ensure_ascii=False))
    for step, rows in (shared or {}).items():
        parts.append(f"SHARED (same for everyone, {step}):\n" + json.dumps([plain_row(r) for r in rows[:50]], ensure_ascii=False))
    if locale and locale != "en":
        parts.append(f"Write in the language with locale code '{locale}'.")
    return "\n\n".join(parts)


def parse_reply(raw: Any) -> Optional[Dict[str, str]]:
    from app.ai.agents.checkins._llm import extract_json
    obj = extract_json(raw)
    if not obj or not isinstance(obj.get("body"), str) or not obj["body"].strip():
        return None
    return {
        "subject": str(obj.get("subject") or "").strip(),
        "body": obj["body"].strip(),
        "short_body": str(obj.get("short_body") or "").strip(),
    }


# ── checks ────────────────────────────────────────────────────────────────
# A message either can go out as it is or it failed: there is no "flagged"
# middle ground. Whether the run as a whole looks right is judged per run
# (run_warnings), not per message.

def run_checks(*, subject: str, body: str, reachable: bool, files_ok: bool = True) -> List[Dict[str, Any]]:
    has_text = bool((body or "").strip())
    return [
        {"name": "content", "ok": has_text, "detail": None if has_text else "The message is empty"},
        {"name": "file", "ok": files_ok, "detail": None if files_ok else "The attachment could not be made"},
        {"name": "reachable", "ok": reachable, "detail": None if reachable else "No channel reaches this person"},
    ]


def first_failure(checks: Optional[List[Dict[str, Any]]]) -> Optional[str]:
    for c in checks or []:
        if not c.get("ok"):
            return c.get("detail") or c.get("name")
    return None


def run_warnings(current: Dict[str, Any], previous: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What looks different from the last send, as [{code, text, params}]. A scheduled
    run with any of these waits for a person; a manual run shows them.

    ``current`` / ``previous``: {to_send, total, not_sent, columns}; current
    also {empty_shared: [titles], unmatched_details: [titles]}."""
    out: List[Dict[str, str]] = []
    for t in current.get("empty_shared") or []:
        out.append({"code": "shared_empty", "text": f"The shared data “{t}” is empty", "params": {"title": t}})
    for t in current.get("unmatched_details") or []:
        out.append({"code": "detail_unmatched", "text": f"The details “{t}” matched no one", "params": {"title": t}})
    if not previous:
        return out
    now, before = int(current.get("to_send") or 0), int(previous.get("to_send") or 0)
    if before and abs(now - before) / before > RECIPIENT_CHANGE:
        out.append({"code": "recipients_changed", "text": f"Recipients changed from {before:,} to {now:,}",
                    "params": {"before": before, "now": now}})
    gone = [c for c in previous.get("columns") or [] if c not in (current.get("columns") or [])]
    if gone:
        out.append({"code": "columns_changed", "text": "Columns missing since the last send: " + ", ".join(gone[:5]),
                    "params": {"columns": ", ".join(gone[:5])}})
    def share(x):
        return (int(x.get("not_sent") or 0) / int(x["total"])) if x.get("total") else 0.0
    if share(current) - share(previous) > NOT_SENT_JUMP:
        out.append({"code": "not_sent_jump",
                    "text": f"People not reached went from {share(previous):.0%} to {share(current):.0%}",
                    "params": {"before": round(share(previous) * 100), "now": round(share(current) * 100)}})
    return out


RECIPIENT_CHANGE = 0.10   # more than ±10% recipients than the last send
NOT_SENT_JUMP = 0.10      # 10 more points of the audience not reached


def llm_failure_reason(error: BaseException) -> str:
    """A short reason an approver can act on; the full error goes to the log."""
    text = str(error or "").lower()
    if "not_found" in text or "404" in text or "does not exist" in text:
        return "The model is not available (it may have been retired). Pick another model."
    if "401" in text or "403" in text or "authentication" in text or "api key" in text or "permission" in text:
        return "The model's provider refused the request (check its API key)."
    if "429" in text or "rate limit" in text or "rate_limit" in text or "overloaded" in text or "529" in text:
        return "The model is busy right now (rate limited). Try again in a minute."
    if "timeout" in text or "timed out" in text:
        return "The model took too long to answer. Try again."
    if "context" in text and ("length" in text or "too long" in text or "window" in text):
        return "The data is too large for this model. Pick a model with a larger context."
    return "The model call failed. Try again or pick another model."


def checks_ok(checks: Optional[List[Dict[str, Any]]]) -> bool:
    """True only when there are checks and every one passed: a draft that was
    never checked (the model wrote nothing) has not passed."""
    return bool(checks) and all(c.get("ok") for c in checks)


def sample_usable(status: Optional[str], subject: Optional[str], body: Optional[str],
                  checks: Optional[List[Dict[str, Any]]]) -> bool:
    """A message that can go out: written (not failed or still pending) and
    not empty."""
    return status not in ("failed", "pending") and bool((body or "").strip())


# ── tables ────────────────────────────────────────────────────────────────

def rows_of(data: Any) -> Tuple[List[str], List[Dict[str, Any]]]:
    """(columns, rows) from a step payload {"rows": [...], "columns": [{field}]}."""
    if not isinstance(data, dict):
        return [], []
    rows = data.get("rows") or []
    cols = [c.get("field") for c in (data.get("columns") or []) if isinstance(c, dict) and c.get("field")]
    if not cols and rows and isinstance(rows[0], dict):
        cols = list(rows[0].keys())
    return cols, [r for r in rows if isinstance(r, dict)]


def find_column(columns: Sequence[str], name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    for c in columns:
        if c == name:
            return c
    low = name.strip().lower()
    for c in columns:
        if c.lower() == low:
            return c
    return None


_PERSON_PREFIXES = ("rep", "user", "employee", "person", "owner", "member", "recipient", "agent", "seller", "manager", "contact")


def name_column(columns: Sequence[str]) -> Optional[str]:
    """The column holding the person's display name, if any."""
    for exact in ("name", "full_name", "display_name", "person_name"):
        c = find_column(columns, exact)
        if c:
            return c
    for c in columns:
        low = c.lower()
        if low.endswith("_name") and low[:-5] in _PERSON_PREFIXES:
            return c
    return None


def markdown_table(rows: List[Dict[str, Any]], limit: int = MAX_INLINE_ROWS) -> str:
    rows = rows[:limit]
    if not rows:
        return ""
    cols = list(rows[0].keys())
    lines = [" | ".join(cols), " | ".join("---" for _ in cols)]
    for r in rows:
        lines.append(" | ".join(fmt_value(r.get(c)) for c in cols))
    return "\n".join(lines)


# ── WhatsApp ──────────────────────────────────────────────────────────────

# A business may send free text only within 24 hours of the person's last
# message to it; outside that window the copy waits, at most this long.
WHATSAPP_WINDOW = timedelta(hours=24)
WHATSAPP_WAIT_DAYS = 7        # org setting broadcast_whatsapp_wait_days, 1..30
WHATSAPP_WAIT_BOUNDS = (1, 30)


def whatsapp_wait(days) -> timedelta:
    """How long a WhatsApp copy waits for the person to write: the org's
    setting, kept within bounds; the default when unset or not a number."""
    try:
        n = int(days)
    except (TypeError, ValueError):
        n = WHATSAPP_WAIT_DAYS
    if isinstance(days, bool):
        n = WHATSAPP_WAIT_DAYS
    lo, hi = WHATSAPP_WAIT_BOUNDS
    return timedelta(days=min(max(n, lo), hi))
WHATSAPP_MAX_CHARS = 4096
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def in_whatsapp_window(last_inbound_at: Optional[datetime], now: datetime) -> bool:
    return bool(last_inbound_at and now - last_inbound_at < WHATSAPP_WINDOW)


_RLM = "\u200f"  # right-to-left mark: invisible, a strong RTL character
_RTL_LETTER = re.compile(r"[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_LIST_ITEM = re.compile(r"^\s*[-*•]\s+(?=\S)")


def _is_rtl(text: str) -> bool:
    """Mostly Hebrew/Arabic letters (more than Latin ones)."""
    rtl = len(_RTL_LETTER.findall(text))
    return rtl > 0 and rtl >= len(_LATIN_LETTER.findall(text))


_LRM = "\u200e"  # left-to-right mark: invisible, a strong LTR character
# A negative number: "-36", "-1,250.5%", "-₪36", "₪-36". Not the hyphen of
# "10-20", "2026-12-28" or "ב-36", and not one already marked.
_NEGATIVE = re.compile(r"(?<![\w.,/₪$€£+\-\u2212\u200e])((?:[₪$€£]?[-\u2212]|[-\u2212][₪$€£])\d(?:[\d.,]*\d)?[%₪$€£]?)(?![\d\-/])")


def keep_minus_left(text: Optional[str]) -> str:
    """Keep the minus on the left of negative numbers in Hebrew/Arabic text.

    The bidi algorithm treats the minus as punctuation of the right-to-left
    text around it, so "-36" shows as "36-" in every channel. Marks around
    the number make it one left-to-right run; the closing one keeps what
    follows (another number, a separator) in its place. Lines in a
    left-to-right language are left as they are, and so is marked text.
    """
    text = text or ""
    if not _RTL_LETTER.search(text):
        return text

    def cell(part: str) -> str:
        def mark(m: re.Match) -> str:
            # A line's direction comes from its first strong character: don't
            # let the mark turn "-5 יחידות" into a left-to-right line.
            before = part[:m.start()]
            opens = _RTL_LETTER.search(part) and not (_RTL_LETTER.search(before) or _LATIN_LETTER.search(before))
            return f"{_RLM if opens else ''}{_LRM}{m.group(1)}{_RLM}"
        return _NEGATIVE.sub(mark, part)

    return "\n".join(
        line if _LATIN_LETTER.search(line) and not _RTL_LETTER.search(line)
        else "|".join(cell(part) for part in line.split("|"))
        for line in text.split("\n"))


def _rtl_lines(text: str) -> str:
    """Make a right-to-left message read right to left on the phone.

    WhatsApp lays out each line by its first strong character and leaves the
    rest to the Unicode bidi algorithm, so in a Hebrew message:
    - a line opening with Latin or a symbol ("*[Test] ...", "— Test of ...")
      runs left to right;
    - a number after a Latin word ("Model AB12 · 53,925") joins that word's
      left-to-right run and the two swap places;
    - "- item" becomes WhatsApp's own list, laid out left to right with the
      bullet on the wrong side.
    Every Hebrew/Arabic line starts with a right-to-left mark, list items
    become "• " lines, and the " · " separator is fenced with marks so each
    value keeps its place. A line that is mostly Latin (an English footer)
    is left as it is.
    """
    out = []
    for line in text.split("\n"):
        if not line.strip():
            out.append(line)
            continue
        if _LATIN_LETTER.search(line) and not _is_rtl(line):
            out.append(line)
            continue
        if _LIST_ITEM.match(line):
            line = "• " + _LIST_ITEM.sub("", line, count=1)
        line = line.replace(" · ", f" {_RLM}·{_RLM} ")
        out.append(_RLM + line.lstrip())
    return "\n".join(out)


def whatsapp_text(subject: Optional[str], body: Optional[str]) -> str:
    """The message as WhatsApp shows it: no tables (each row becomes a line of
    values), *single-asterisk* bold, the subject in bold on top, at most
    4,096 characters. A mostly Hebrew/Arabic message is laid out right to
    left (see _rtl_lines)."""
    lines = []
    for line in (body or "").splitlines():
        if _TABLE_RULE.match(line):
            continue
        if line.count("|") >= 1 and line.strip():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            line = " · ".join(c for c in cells if c)
        lines.append(line)
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", "\n".join(lines)).strip()
    subject = re.sub(r"\*+", "", subject or "").strip()
    if subject:
        text = f"*{subject}*\n\n{text}" if text else f"*{subject}*"
    if _is_rtl(text):
        text = _rtl_lines(text)
    if len(text) > WHATSAPP_MAX_CHARS:
        text = text[: WHATSAPP_MAX_CHARS - 1].rstrip() + "…"
    return text


def in_send_window(window: Optional[str], now: datetime) -> bool:
    """``window`` is "HH-HH" in UTC (wrapping past midnight allowed)."""
    if not window or not str(window).strip():
        return True
    m = re.match(r"^\s*(\d{1,2})\s*-\s*(\d{1,2})\s*$", str(window))
    if not m:
        return True
    a, b = int(m.group(1)) % 24, int(m.group(2)) % 24
    h = now.hour
    return (a <= h < b) if a < b else (h >= a or h < b) if a != b else True


def channel_counts(rows) -> Dict[str, Dict[str, Any]]:
    """Per channel, how many messages were sent, are waiting, failed, or ran
    out of WhatsApp wait. ``rows`` are (channel_results, queued_until) of the
    run's deliveries. ``until`` is when the last waiting message stops
    waiting (UTC ISO)."""
    out: Dict[str, Dict[str, Any]] = {}
    for results, until in rows:
        for channel, r in (results or {}).items():
            status = (r or {}).get("status")
            if status not in ("sent", "queued", "failed", "expired"):
                continue
            c = out.setdefault(channel, {"sent": 0, "queued": 0, "failed": 0, "expired": 0, "until": None})
            c[status] += 1
            if status == "queued" and until is not None:
                iso = until.isoformat()
                c["until"] = max(c["until"] or iso, iso)
    return out
