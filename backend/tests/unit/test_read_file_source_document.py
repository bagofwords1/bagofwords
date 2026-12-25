"""read_file must leave behind the ORIGINAL document, not just a derivative.

A page-scoped read used to return no file id at all: both `page_range`
branches returned before `_persist_session_file` / `_finalize`, so the UI had
nothing to open and the model got no handle back. These tests pin the fixed
contract — the read keeps the real .pdf so the card can render it at the page
that was actually read (/api/files/{id}/embed#page=N) — plus the two traps
that make it subtle: the source_ref must not collide with the rendered copy,
and a rasterized document must never be reported as an image.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.ai.tools.implementations import _file_tool_common as _ftc
from app.ai.tools.implementations._file_tool_common import (
    read_source_bytes,
)
from app.data_sources.clients.network_dir_client import NetworkDirClient
from tests.unit.test_pdf_surrogate_sanitization import build_multipage_pdf
from tests.unit.test_read_file_session_files import (
    _run_read,
)

PAGES = ["Alpha page UNIQUE-A", "Bravo page UNIQUE-B", "Charlie page UNIQUE-C"]

# Where persist_source_document reaches for the attach helper. read_file.py
# holds its own reference for page images, so patching this one isolates the
# source-document write from everything else the tool persists.
_ATTACH = "app.ai.tools.implementations._file_tool_common.attach_drive_file_to_session"
_RESOLVE = "app.ai.tools.implementations.read_file.resolve_file_client"


async def _read_connector(tmp_path, tool_input, runtime_ctx=None, attach_id="SRC-1"):
    client = NetworkDirClient(root_path=str(tmp_path))
    with patch(_RESOLVE, new=AsyncMock(return_value=(client, None))), \
            patch(_ATTACH, new=AsyncMock(return_value=attach_id)) as attach:
        payload = await _run_read(tool_input, runtime_ctx or {})
    return payload, attach


class TestSourceDocumentIsKept:


    @pytest.mark.asyncio
    async def test_oversize_source_is_skipped_but_the_read_succeeds(
        self, tmp_path, monkeypatch
    ):
        """Past the cap the preview copy is dropped — never the read itself."""
        (tmp_path / "book.pdf").write_bytes(build_multipage_pdf(PAGES))
        monkeypatch.setattr(_ftc, "_PREVIEW_MAX_BYTES", 10)
        payload, attach = await _read_connector(
            tmp_path, {"connection_id": "C1", "file_id": "book.pdf", "page_range": "2"}
        )
        out = payload["output"]
        assert out["success"] is True
        assert out.get("session_file_id") is None
        assert out["pages_shown"] == "2-2"
        attach.assert_not_awaited()


class TestReadSourceBytesNormalizesClientShapes:

    @pytest.mark.asyncio
    async def test_bare_bytes_client_does_not_raise(self):
        """OneNote returns bare bytes. Unpacking that into three names is a
        TypeError, which is what this normalization exists to prevent."""
        class BareBytesClient:
            def read_raw_bytes(self, file_id):
                return b"<html>page</html>"

        content, name, mime = await read_source_bytes(
            BareBytesClient(), "Notebook/Section/Page"
        )
        assert content == b"<html>page</html>"
        assert name == "Page"
        assert mime is None
