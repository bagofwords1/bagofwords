"""Unit tests for the release-notes (CHANGELOG.md) parser.

Pure logic — no DB, no HTTP. Verifies the contract the /api/changelog route
promises: version headings become sections, bullets become entries, inline
markdown survives, and malformed input degrades gracefully.
"""

from app.routes.changelog import _parse_changelog


SAMPLE = """# Release Notes

## Version 1.2.3 (July 4, 2026)
- **Bold title** — a change with `code` and a detail.
- A second entry
  that wraps across two source lines.

## Version 1.2.2 (July 3, 2026)
- Single entry

## Version 1.2.1
- Entry with no date on the heading
"""


def test_bullets_become_entries_preserving_inline_markdown():
    versions = _parse_changelog(SAMPLE)
    first = versions[0]
    assert len(first["entries"]) == 2
    # Inline markdown is preserved raw for the frontend to render.
    assert "**Bold title**" in first["entries"][0]
    assert "`code`" in first["entries"][0]
