"""A non-Latin filename must not 500 the file routes.

HTTP headers are latin-1. Interpolating a Hebrew / Cyrillic / CJK filename
straight into `Content-Disposition: inline; filename="…"` raises
UnicodeEncodeError inside the ASGI server, and the client gets a 500 instead
of the file. Hit for real by an <iframe> preview of a PDF named
"סקירת אלבומים ומכירות.pdf": the error pointed at position 18, which is exactly
where the filename starts in `inline; filename="`.
"""
from __future__ import annotations

import pytest

from app.routes.file import _content_disposition

# Names that broke, or that the transliteration fallback has to survive.
NON_LATIN = [
    "סקירת אלבומים ומכירות.pdf",   # the file from the bug report
    "отчёт.xlsx",
    "データ.csv",
    "报告.pdf",
    "café.txt",
    "no-extension-שלום",
    "סיכום",          # no extension, nothing ASCII: the whole name was taken as the "extension"
    "דוח.טקסט",       # a non-ASCII extension
]

ASCII = ["report.pdf", "Book 7.xlsx", "a.b.c.txt"]


@pytest.mark.parametrize("name", NON_LATIN + ASCII + ["", ".pdf", 'a"b.txt'])
@pytest.mark.parametrize("kind", ["inline", "attachment"])
def test_header_is_always_latin_1_encodable(kind, name):
    """The invariant the ASGI server enforces — violating it is a 500."""
    _content_disposition(kind, name).encode("latin-1")
