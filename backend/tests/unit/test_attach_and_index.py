"""Unit tests for attach_file and the index-first search path."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


from app.ai.tools.implementations.attach_file import AttachFileTool
from app.ai.tools.implementations.search_files import _index_search


def _run(agen_factory):
    async def _collect():
        return [ev async for ev in agen_factory()]
    return asyncio.run(_collect())


def _end(events):
    return events[-1].payload["output"]


def _ctx():
    return {
        "db": AsyncMock(),
        "organization": MagicMock(id="org-1"),
        "report": MagicMock(data_sources=[]),
        "user": MagicMock(id="user-1"),
    }


def _row(name, keywords=None, file_id=None):
    """A fake catalog Table row."""
    meta = {"network_dir": {"file_id": file_id or name}}
    if keywords is not None:
        meta["network_dir"]["keywords"] = keywords
    return SimpleNamespace(name=name, metadata_json=meta)


# ------------------------------------------------------ index search


class TestIndexSearch:

    def test_ranks_filename_over_keyword(self):
        rows = [
            _row("notes/acme.md", ["misc"]),               # name match (strong)
            _row("contracts/x.csv", ["acme", "clause"]),   # keyword match
        ]
        hits = _index_search(rows, "acme", 10)
        assert hits[0]["path"] == "notes/acme.md"


    def test_empty_when_not_indexed(self):
        # rows carry NO keywords -> not indexed -> [] (caller falls back to live)
        rows = [_row("a.csv"), _row("b.csv")]
        assert _index_search(rows, "anything", 10) == []


# ------------------------------------------------------ attach_file


class TestAttachFileRegistration:

    def test_metadata(self):
        m = AttachFileTool().metadata
        assert m.name == "attach_file"
        assert m.category == "action"
        assert m.requires_capability == "read_file"
        assert "attach" in m.tags


class TestAttachFileRun:

    def test_partial_failure_reported(self):
        client = MagicMock()
        # first file ok, second raises
        client.read_raw_bytes = MagicMock(side_effect=[
            (b"data", "ok.pdf", "application/pdf"),
            ValueError("File not found: bad.pdf"),
        ])
        tool = AttachFileTool()
        with patch(
            "app.ai.tools.implementations.attach_file.resolve_file_client",
            new=AsyncMock(return_value=(client, None)),
        ), patch.object(
            AttachFileTool, "_persist_durable", new=AsyncMock(return_value="FILE-1")
        ):
            events = _run(lambda: tool.run_stream(
                {"connection_id": "C1", "file_ids": ["ok.pdf", "bad.pdf"]}, _ctx()))
        out = _end(events)
        assert out["attached_count"] == 1
        errs = [f for f in out["files"] if f.get("error")]
        assert len(errs) == 1 and "bad.pdf" in errs[0]["file_id"]

    def test_readonly_capability_error(self):
        with patch(
            "app.ai.tools.implementations.attach_file.resolve_file_client",
            new=AsyncMock(return_value=(None, "Connection does not support read_file.")),
        ):
            events = _run(lambda: AttachFileTool().run_stream(
                {"connection_id": "C1", "file_ids": ["a.pdf"]}, _ctx()))
        out = _end(events)
        assert out["success"] is False
        assert "read_file" in out["error"]
