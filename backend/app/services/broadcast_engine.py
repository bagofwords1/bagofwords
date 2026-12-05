"""Pure helpers for broadcasts: merge fields, sample picking, prompt building
and the code checks run on every draft (docs/design/broadcasts-plan.md §6).

Nothing here touches the database or the network, so every rule is unit
testable on plain dicts.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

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

_MERGE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_ .\-]*)\s*\}\}")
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

_NUM = re.compile(
    r"(?<![\w.])[-−]?[$€£₪]?\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s?(%|[kKmMbB](?![a-zA-Z]))?"
)
_DATE_LIKE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b|\b\d{1,2}:\d{2}\b")


def numbers_in_text(text: str) -> List[Tuple[str, float, int, Optional[str]]]:
    """[(raw, value, decimals, suffix)] for every number in ``text``; dates and
    times are skipped (they are not facts to verify)."""
    text = _DATE_LIKE.sub(" ", text or "")
    out = []
    for m in _NUM.finditer(text):
        whole, frac, suffix = m.group(1), m.group(2), m.group(3)
        try:
            value = float(whole.replace(",", "") + ("." + frac if frac else ""))
        except ValueError:
            continue
        out.append((m.group(0).strip(), value, len(frac) if frac else 0, suffix))
    return out


def _collect_numbers(values: Iterable[Any], into: Set[float]):
    for v in values:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float, Decimal)):
            f = float(v)
            if not math.isnan(f) and not math.isinf(f):
                into.add(f)
        elif isinstance(v, str):
            for _raw, value, _d, suffix in numbers_in_text(v):
                into.add(value)


def allowed_numbers(*sources: Any) -> Set[float]:
    """Every number in the given rows / dicts / strings."""
    out: Set[float] = set()
    for src in sources:
        if src is None:
            continue
        if isinstance(src, dict):
            _collect_numbers(src.values(), out)
        elif isinstance(src, (list, tuple)):
            for item in src:
                if isinstance(item, dict):
                    _collect_numbers(item.values(), out)
                else:
                    _collect_numbers([item], out)
        else:
            _collect_numbers([src], out)
    return out


def _matches(value: float, decimals: int, suffix: Optional[str], allowed: Set[float]) -> bool:
    scale = {"k": 1e3, "m": 1e6, "b": 1e9}.get((suffix or "").lower(), 1)
    # (candidate value, half a unit of its last shown digit): the text may round.
    unit = (10 ** -decimals) * scale
    candidates = [(value * scale, unit / 2)]
    if suffix == "%":
        # "97%" may be a stored fraction 0.97: its rounding unit is a hundredth.
        candidates.append((value / 100.0, unit / 200))
    for a in allowed:
        for c, tol in candidates:
            # Plus a relative 0.5% for long numbers.
            if abs(a - c) <= tol + 1e-9 or (abs(a) >= 1000 and abs(a - c) / abs(a) <= 0.005):
                return True
    return False


def check_numbers(text: str, allowed: Set[float]) -> List[str]:
    """Numbers in ``text`` that do not come from the person's data. Small
    counting words (0-10) and calendar years are let through: "your top 3",
    "in 2026"."""
    bad = []
    for raw, value, decimals, suffix in numbers_in_text(text):
        if suffix is None and decimals == 0 and (0 <= value <= 10 or 1900 <= value <= 2100):
            continue
        if not _matches(value, decimals, suffix, allowed):
            bad.append(raw)
    return bad


def check_leakage(text: str, others: Iterable[str], allowed_names: Set[str]) -> List[str]:
    """Other recipients' names or keys that appear in this person's text."""
    low = (text or "").lower()
    hits = []
    for name in others:
        n = (name or "").strip().lower()
        if len(n) < 3 or n in allowed_names:
            continue
        if re.search(r"(?<![\w@.])" + re.escape(n) + r"(?![\w])", low):
            hits.append(name)
    return sorted(set(hits))


def run_checks(
    *,
    subject: str,
    body: str,
    facts: Dict[str, Any],
    detail_rows: Dict[str, List[Dict[str, Any]]],
    shared: Dict[str, List[Dict[str, Any]]],
    author_text: str,
    other_names: Iterable[str],
    own_names: Iterable[str],
    reachable: bool,
    files_ok: bool = True,
) -> List[Dict[str, Any]]:
    allowed = allowed_numbers(facts, *(detail_rows or {}).values(), *(shared or {}).values(), author_text)
    text = f"{subject}\n{body}"
    bad = check_numbers(text, allowed)
    shared_names: Set[str] = set()
    for rows in (shared or {}).values():
        for r in rows:
            for v in r.values():
                if isinstance(v, str):
                    shared_names.add(v.strip().lower())
    allowed_names = shared_names | {n.strip().lower() for n in own_names if n}
    leaked = check_leakage(text, other_names, allowed_names)
    has_text = bool((body or "").strip())
    return [
        {"name": "content", "ok": has_text,
         "detail": None if has_text else "The message is empty"},
        {"name": "numbers", "ok": not bad,
         "detail": ("Not in this person's data: " + ", ".join(bad[:5])) if bad else None},
        {"name": "leakage", "ok": not leaked,
         "detail": ("Mentions another recipient: " + ", ".join(leaked[:3])) if leaked else None},
        {"name": "file", "ok": files_ok, "detail": None if files_ok else "Attachment could not be generated"},
        {"name": "reachable", "ok": reachable, "detail": None if reachable else "No channel reaches this person"},
    ]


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
    """A sample an approver can judge: written (not failed or still pending)
    and not empty. Flagged samples are usable; they just did not pass."""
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
