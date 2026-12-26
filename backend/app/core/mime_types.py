"""Office file types Python's ``mimetypes`` does not know by itself.

``mimetypes`` reads ``/etc/mime.types``; without that file (our production
image has none) it only has its built-in table, which on Python 3.12/3.13 lacks
.xlsx, .docx and .pptx. Those files then count as ``application/octet-stream``,
which e.g. WhatsApp does not take. Importing this module registers them for the
whole process, so every ``mimetypes.guess_type`` call gives the same answer on
every machine. ``main.py`` imports it at startup; a module that depends on it
imports it too, so scripts and tests see the same types.
"""
import mimetypes

_OOXML = "application/vnd.openxmlformats-officedocument."

OFFICE_TYPES = {
    ".xlsx": _OOXML + "spreadsheetml.sheet",
    ".docx": _OOXML + "wordprocessingml.document",
    ".pptx": _OOXML + "presentationml.presentation",
}


def register() -> None:
    for ext, mime in OFFICE_TYPES.items():
        mimetypes.add_type(mime, ext)


register()
