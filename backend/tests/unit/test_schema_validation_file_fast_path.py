"""Connection-test schema validation must not content-index file sources.

The pre-save connection tests (test_new_data_source_connection /
test_connection_params) validate "schema access" via _avalidate_schema_access.
For file sources that used to mean get_schemas(), which with the default
'content' index mode extracts text from every PDF/Office document in the
directory — minutes of sequential pypdf work whose output the test discards
after len(). These tests pin the fast path: a metadata-only listing counts the
files, and no document extraction runs at all.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.data_sources.clients.network_dir_client import NetworkDirClient
from app.services.data_source_service import DataSourceService


@pytest.fixture()
def pdf_dir(tmp_path: Path) -> Path:
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4 not a real pdf")
    (tmp_path / "notes.txt").write_text("misc notes\n")
    sub = tmp_path / "decks"
    sub.mkdir()
    (sub / "q3.pdf").write_bytes(b"%PDF-1.4 also fake")
    return tmp_path


@pytest.fixture()
def forbid_extraction(monkeypatch):
    """Any document-text extraction during the connection test is the bug."""
    def _boom(*_a, **_k):
        raise AssertionError("connection test must not extract document content")

    monkeypatch.setattr(
        "app.data_sources.clients.network_dir_client.extract_document_text", _boom
    )


def _client(pdf_dir: Path) -> NetworkDirClient:
    # 'content' is the default index mode — the exact config that made the
    # old path parse every PDF.
    return NetworkDirClient(root_path=str(pdf_dir), index_mode="content")


@pytest.mark.asyncio
async def test_data_source_service_validates_via_listing(pdf_dir, forbid_extraction):
    status = await DataSourceService()._avalidate_schema_access(_client(pdf_dir))
    # `table_count_approximate` is False here: the listing finished well inside
    # the validation cap, so the count is exact (a capped count reads "N+").
    assert status == {
        "success": True, "table_count": 3, "table_count_approximate": False,
    }
