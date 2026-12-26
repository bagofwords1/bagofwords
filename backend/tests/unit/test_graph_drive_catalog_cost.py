"""What a Microsoft Graph drive costs to test and to index.

The reported symptom was "testing a SharePoint connection takes forever", and
signing in to OneDrive with it. Neither was the connection check itself: both
paths ended up enumerating the whole drive, one serial HTTPS round-trip per
folder, on a connection that was rebuilt (TCP + TLS) for every request.

These tests pin the cost properties that fix, rather than the exact request
shapes:

  - a connection test never walks (see also test_drive_clients.py),
  - a walk reuses ONE pooled HTTP client and lists sibling folders concurrently,
  - `limit` stops a walk early,
  - the catalog honors `index_mode` and `max_catalog_objects`,
  - discovery reports progress, so a background run is observable,
  - the pre-save validation count is bounded and says so.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from app.data_sources.clients import graph_drive_client as gdc
from app.data_sources.clients.graph_drive_client import (
    OnedriveClient,
    SharepointClient,
)


@pytest.fixture(autouse=True)
def _folder_walk_only(monkeypatch):
    """These tests pin the folder-by-folder walk (concurrency, per-folder cost,
    progress). Recursive enumeration of the scoped root normally goes through
    `/delta` first (tests/unit/test_graph_throttling.py); force the walk here."""
    monkeypatch.setattr(gdc, "GRAPH_USE_DELTA", False)


def _fake_tree(fanout: int, depth: int) -> dict:
    """A drive shaped like a personal OneDrive: folders all the way down.

    Returns {folder_id: [child entries]} where every level has `fanout`
    subfolders and one file.
    """
    tree: dict = {}

    def build(folder_id: str, level: int) -> None:
        children = [{
            "id": f"{folder_id}-file",
            "name": f"{folder_id}.csv",
            "file": {"mimeType": "text/csv"},
            "size": 10,
            "lastModifiedDateTime": "2026-01-01T00:00:00Z",
            "webUrl": f"https://x/{folder_id}",
        }]
        if level < depth:
            for i in range(fanout):
                sub = f"{folder_id}.{i}"
                children.append({"id": sub, "name": f"dir{i}", "folder": {"childCount": 2}})
                build(sub, level + 1)
        tree[folder_id] = children

    build("root", 0)
    return tree


def _client(**kwargs) -> OnedriveClient:
    c = OnedriveClient(access_token="user-token", **kwargs)
    c._drive_id = "drive-1"
    c._root_item_id = "root"
    return c


class TestWalkCost:


    def test_walk_concurrency_one_still_works(self):
        """Concurrency is a knob, not a requirement — 1 falls back to the
        original depth-first walk."""
        tree = _fake_tree(fanout=2, depth=2)
        c = _client(walk_concurrency=1)
        with patch.object(c, "_list_children", side_effect=lambda d, i, **_: tree[i]):
            files = c.list_files()
        assert len(files) == len(tree)


class TestAllLibrariesCost:
    """`drive_name='*'` (every library on the site) multiplies the walk by the
    library count, so the bounds have to survive the fan-out."""

    def _site(self, libraries: int, **kwargs) -> SharepointClient:
        c = SharepointClient(
            site_url="https://x.sharepoint.com/sites/A",
            drive_name="*",
            access_token="t",
            recursive=True,
            **kwargs,
        )
        c._drives = [(f"drive-{i}", f"Library{i}") for i in range(libraries)]
        c._root_item_ids = {f"drive-{i}": "root" for i in range(libraries)}
        return c

    def test_limit_stops_the_fan_out_across_libraries(self):
        tree = _fake_tree(fanout=3, depth=3)  # 40 files per library
        c = self._site(5, walk_concurrency=2)
        touched: set = set()

        def fake_children(drive_id, item_id, **_):
            touched.add(drive_id)
            return tree[item_id]

        with patch.object(c, "_list_children", side_effect=fake_children):
            files = c.list_files(limit=10)

        assert len(files) == 10
        assert len(touched) < 5, "a bounded listing must stop before every library"
        # Library-prefixed paths and drive-qualified ids still hold.
        assert all(f["path"].startswith("Library") for f in files)
        assert all("|" in f["id"] for f in files)

    def test_connection_test_probes_only_the_primary_library(self):
        """The test must not scale with the library count — reaching one library
        already proves the token, the site and the folder scope."""
        c = self._site(6)
        with patch.object(c, "_token", return_value="t"), \
             patch.object(c, "_resolve_root_item_id", return_value="root") as root, \
             patch.object(c, "_list_children", return_value=[]) as children:
            result = c.test_connection()

        assert result["success"] is True
        assert children.call_count == 1
        assert root.call_count == 1
        assert result["details"]["library_count"] == 6
        assert "6 document libraries" in result["message"]


class TestCatalogTiers:
    def test_index_mode_none_caches_nothing(self):
        c = _client(index_mode="none")
        with patch.object(c, "_list_children") as children:
            assert c.get_schemas() == []
        assert not children.called, "index_mode=none must not enumerate at all"

    def test_catalog_is_capped(self):
        tree = _fake_tree(fanout=5, depth=3)  # 156 folders → 156 files
        c = _client(max_catalog_objects=10)
        with patch.object(c, "_list_children", side_effect=lambda d, i, **_: tree[i]):
            tables = c.get_schemas()
        assert len(tables) == 10


    def test_cancellation_propagates_out_of_the_walk(self):
        """The indexing runner cancels by raising from the progress callback;
        that has to unwind the walk instead of being swallowed."""
        from app.data_sources.clients.progress import IndexingCancelled

        tree = _fake_tree(fanout=3, depth=3)

        def cb(phase, item, done, total):
            if done and done > 1:
                raise IndexingCancelled()

        c = _client(walk_concurrency=2)
        with patch.object(c, "_list_children", side_effect=lambda d, i, **_: tree[i]), \
             pytest.raises(IndexingCancelled):
            c.get_schemas(progress_callback=cb)


class TestBoundedValidationCount:


    def test_capped_count_is_reported_as_a_floor(self):
        from app.services.connection_service import _connected_message

        exact = _connected_message("sharepoint", 12)
        capped = _connected_message("sharepoint", 200, approximate=True)
        assert "12 files" in exact and "+" not in exact
        assert "200+ files" in capped
        assert "background" in capped, "say where the real count comes from"
