"""Read one uploaded Markdown file as an instruction draft.

Nothing is stored: the UI opens the draft in the instruction editor and the
user saves it through the normal create routes, which own the permission check
on the target agent or folder.

Understands the frontmatter "Export agent" writes, Cursor's ``alwaysApply``,
``name`` as an alias of ``title`` (SKILL.md files), and the ``# Title`` heading
the instruction pane's own Markdown download puts on top.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Dict, Optional, Tuple

from app.errors import AppError, ErrorCode
from app.schemas.instruction_schema import InstructionCategory, InstructionLoadMode, InstructionMarkdownDraft
from app.services.agent_bundle_import_service import split_frontmatter

MAX_MARKDOWN_BYTES = 1024 * 1024
MARKDOWN_EXTENSIONS = (".md", ".markdown")
_MAX_TITLE = 255  # Instruction.title column

_H1 = re.compile(r"^ {0,3}#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _heading_title(body: str) -> Tuple[Optional[str], str]:
    """The first H1 outside a code block, and the body to keep. A heading that
    opens the document becomes the title field, so it leaves the body; one
    further down stays where it is."""
    lines = body.split("\n")
    fence: Optional[str] = None
    for i, line in enumerate(lines):
        mark = _FENCE.match(line)
        if fence:
            if mark and mark[1].startswith(fence):
                fence = None
            continue
        if mark:
            fence = mark[1]
            continue
        heading = _H1.match(line)
        if heading:
            rest = "\n".join(lines[i + 1:]).strip() if i == 0 else body
            return heading[1].strip(), rest or body
    return None, body


def _text(fm: Dict[str, Any], *keys: str) -> Optional[str]:
    for key in keys:
        value = fm.get(key)
        if value is not None and not isinstance(value, (dict, list)) and str(value).strip():
            return str(value).strip()
    return None


def _load_mode(fm: Dict[str, Any]) -> str:
    # Unlike a hand-written instruction, a file that doesn't ask for it is not
    # put in every prompt: imported documents tend to be long.
    mode = fm.get("load_mode")
    if mode in [m.value for m in InstructionLoadMode]:
        return mode
    return "always" if fm.get("alwaysApply") is True else "intelligent"


def parse_instruction_markdown(data: bytes, filename: str) -> InstructionMarkdownDraft:
    name = PurePosixPath((filename or "").replace("\\", "/")).name
    if not name.lower().endswith(MARKDOWN_EXTENSIONS):
        raise AppError.bad_request(
            ErrorCode.INSTRUCTION_IMPORT_INVALID_FILE, "The file is not a Markdown (.md) text file.")
    if len(data) > MAX_MARKDOWN_BYTES:
        raise AppError.bad_request(
            ErrorCode.INSTRUCTION_IMPORT_TOO_LARGE, "The file is too large (maximum 1 MB).")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = "\0"
    if "\0" in content:
        raise AppError.bad_request(
            ErrorCode.INSTRUCTION_IMPORT_INVALID_FILE, "The file is not a Markdown (.md) text file.")

    content = content.replace("\r\n", "\n").replace("\r", "\n")
    fm, body = split_frontmatter(content)
    if not fm:
        # No usable frontmatter. A leading "---" is then a horizontal rule or
        # broken YAML; keep it, so nothing in the file is dropped unseen.
        body = content.strip()
    if not body:
        raise AppError.bad_request(ErrorCode.INSTRUCTION_IMPORT_EMPTY, "The file has no text to import.")

    title = _text(fm, "title", "name")
    if not title:
        title, body = _heading_title(body)
    title = title or PurePosixPath(name).stem

    category = fm.get("category")
    return InstructionMarkdownDraft(
        title=title[:_MAX_TITLE],
        description=_text(fm, "description"),
        text=body,
        kind="skill" if fm.get("kind") == "skill" else "instruction",
        load_mode=_load_mode(fm),
        status="draft" if fm.get("status") == "draft" else "published",
        category=category if category in [c.value for c in InstructionCategory] else "general",
    )
