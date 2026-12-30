"""Right-to-left layout for channels that take plain text only.

A chat app lays out each line by its first strong character and leaves the
rest to the Unicode bidi algorithm. There is no direction setting to send, so
the direction is carried by invisible marks in the text.
"""
from __future__ import annotations

import re
from typing import Optional

_RLM = "\u200f"  # right-to-left mark: invisible, a strong RTL character
_LRM = "\u200e"  # left-to-right mark: invisible, a strong LTR character
_RTL_LETTER = re.compile(r"[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
_URL = re.compile(r"https?://\S+")
_BULLET = re.compile(r"^[-*•]\s+(?=\S)")
_NUMBERED = re.compile(r"^\d+[.)]\s+(?=\S)")
_QUOTE = re.compile(r"^>\s+(?=\S)")
_FENCE = "```"


def is_rtl(text: str) -> bool:
    """Mostly Hebrew/Arabic letters (more than Latin ones). A link's letters
    don't count: one URL outweighs a short Hebrew message."""
    text = _URL.sub("", text)
    rtl = len(_RTL_LETTER.findall(text))
    return rtl > 0 and rtl >= len(_LATIN_LETTER.findall(text))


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


def rtl_lines(text: str) -> str:
    """Make a right-to-left message read right to left in WhatsApp.

    In a Hebrew message, without this:
    - a line opening with Latin or a symbol ("*[Test] ...", "— Test of ...")
      runs left to right;
    - a number after a Latin word ("Model AB12 · 53,925") joins that word's
      left-to-right run and the two swap places;
    - "- item" becomes WhatsApp's own list, laid out left to right with the
      bullet on the wrong side.
    Every Hebrew/Arabic line starts with a right-to-left mark, list items
    become "• " lines, and the " · " separator is fenced with marks so each
    value keeps its place. A line that is mostly Latin (an English footer)
    is left as it is, unless it is a list item: a list keeps one layout even
    when some of its names are Latin. ``` code is never changed. Applying it
    twice changes nothing.
    """
    out = []
    in_code = False
    for line in text.split("\n"):
        if _FENCE in line:
            in_code ^= line.count(_FENCE) % 2 == 1
            out.append(line)
            continue
        content = line.lstrip(f" \t{_RLM}")
        if in_code or not content:
            out.append(line)
            continue
        bullet = _BULLET.match(content)
        is_item = bullet or _NUMBERED.match(content)
        if not is_item and _LATIN_LETTER.search(content) and not is_rtl(content):
            out.append(line)
            continue
        if bullet:
            content = "• " + content[bullet.end():]
        content = content.replace(" · ", f" {_RLM}·{_RLM} ")
        # WhatsApp only sees a quote when ">" opens the line.
        quote = _QUOTE.match(content)
        if quote:
            out.append("> " + _RLM + content[quote.end():].lstrip(_RLM))
        else:
            out.append(_RLM + content)
    return "\n".join(out)
