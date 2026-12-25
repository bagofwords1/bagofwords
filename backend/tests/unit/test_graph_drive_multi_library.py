"""A SharePoint connection must be able to span EVERY document library on a site.

Before this, `_resolve_drive_id` returned exactly one drive:
`GET /sites/{id}/drive` (the site's DEFAULT library) when the Document Library
field was blank, or the single library whose `name` matched when it was set.
There was no code path that unioned libraries, so a site whose content is spread
across several libraries surfaced only one of them — reported live as "4 files
instead of thousands", while other (single-library) sites looked fine.

Opting in with `drive_name='*'`:
  - listing/search fan out across every library;
  - paths are prefixed with the library name so they stay unique and globs can
    address one library;
  - ids are qualified `drive|item` so read_file routes back to the owning
    library — a bare item id is ambiguous once several drives are in play.

Blank keeps the historical single-default-library behaviour so existing
connections do not silently change shape.

Run:
    cd backend && python -m pytest tests/unit/test_graph_drive_multi_library.py -v
"""
import asyncio

import pytest

from app.data_sources.clients.graph_drive_client import GRAPH_BASE, GraphDriveClient


SITE = "contoso.sharepoint.com,site-guid,web-guid"

# Two libraries; 'Policies' holds a nested file, mirroring the real shape.
GRAPH = {
    "/sites/contoso.sharepoint.com:/sites/hr": {"id": SITE},
    f"/sites/{SITE}/drive": {"id": "drv-docs", "name": "Documents"},
    f"/sites/{SITE}/drives": {"value": [
        {"id": "drv-docs", "name": "Documents"},
        {"id": "drv-pol", "name": "Policies"},
    ]},
    "/drives/drv-docs/root": {"id": "root-docs"},
    "/drives/drv-pol/root": {"id": "root-pol"},
    "/drives/drv-docs/items/root-docs/children?$top=200": {"value": [
        {"id": "d1", "name": "budget.xlsx", "file": {"mimeType": "x"}, "size": 1},
    ]},
    "/drives/drv-pol/items/root-pol/children?$top=200": {"value": [
        {"id": "p1", "name": "code_of_conduct.pdf", "file": {"mimeType": "y"}, "size": 2},
        {"id": "f1", "name": "2026", "folder": {}},
    ]},
    "/drives/drv-pol/items/f1/children?$top=200": {"value": [
        {"id": "p2", "name": "handbook.pdf", "file": {"mimeType": "y"}, "size": 3},
    ]},
}


def _client(drive_name, **kw):
    c = GraphDriveClient(
        site_url="https://contoso.sharepoint.com/sites/hr",
        drive_name=drive_name, mode="sharepoint", access_token="tok",
        recursive=True, **kw,
    )
    calls = []

    def _get(path, **_ignored):
        # _list_children passes an absolute URL; everything else passes a path.
        key = path[len(GRAPH_BASE):] if path.startswith(GRAPH_BASE) else path
        # The listing asks for only the fields it uses; the fixture keys on
        # the endpoint + page size, not on that projection.
        key = key.split("&$select=", 1)[0]
        calls.append(key)
        if key in GRAPH:
            return GRAPH[key]
        raise ValueError(f"Graph {key} → 404 not found")

    c._get = _get
    c._calls = calls
    return c


# --------------------------------------------------------------- listing


# Folder scopes for the tests below. Graph's error message includes the request
# URL, so a scope containing "404" or "itemNotFound" must not change how a
# failure is classified.
SCOPED_FOLDERS = ["Finance", "Errors/404", "404", "Reports/itemNotFound"]


def _scoped_over_http(monkeypatch, folder, policies_answer):
    """All libraries, scoped to `folder`: present in Documents, while the
    Policies lookup gets `policies_answer` — an HTTP status or "timeout".

    Faked at the HTTP transport, so the client's own request, error and
    classification code all run as in production.
    """
    from urllib.parse import unquote

    import httpx

    import app.data_sources.clients.graph_drive_client as gdc

    # One attempt: a timeout must not retry (and sleep) inside a unit test.
    monkeypatch.setattr(gdc, "GRAPH_MAX_ATTEMPTS", 1)

    def handler(request):
        key = unquote(str(request.url))[len(GRAPH_BASE):].split("&$select=", 1)[0]
        if key == f"/drives/drv-docs/root:/{folder}":
            return httpx.Response(200, json={"id": "root-docs"})
        if key == f"/drives/drv-pol/root:/{folder}":
            if policies_answer == "timeout":
                raise httpx.ReadTimeout("read timed out", request=request)
            return httpx.Response(policies_answer, json={"error": {"code": "x"}})
        if key in GRAPH:
            return httpx.Response(200, json=GRAPH[key])
        return httpx.Response(404, json={"error": {"code": "itemNotFound"}})

    c = GraphDriveClient(
        site_url="https://contoso.sharepoint.com/sites/hr",
        drive_name="*", mode="sharepoint", access_token="tok",
        recursive=True, folder_path=folder, index_mode="metadata",
    )
    http = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(c, "_client", lambda: http)
    return c


@pytest.mark.parametrize("answer", [403, 500, "timeout"])
@pytest.mark.parametrize("folder", SCOPED_FOLDERS)
def test_an_unreadable_library_still_blocks_publication(monkeypatch, folder, answer):
    # Anything but a confirmed miss could hide existing files, so the
    # catalog must not be published as if it were complete — whatever the
    # scoped folder is called.
    from app.data_sources.clients.discovery import IncompleteDiscoveryError

    c = _scoped_over_http(monkeypatch, folder, answer)
    with pytest.raises(IncompleteDiscoveryError):
        asyncio.run(c.aget_schemas())


# ------------------------------------------------- single-library regression


def test_unknown_library_name_still_errors():
    with pytest.raises(ValueError, match="not found on site"):
        _client("Nope").list_files()


# --------------------------------------------------------------- read routing


def test_bare_id_is_probed_across_libraries():
    """The model does not always echo back the qualified id."""
    c = _client("*")
    GRAPH["/drives/drv-pol/items/p2"] = {"id": "p2", "name": "handbook.pdf"}
    try:
        assert c._locate("p2") == ("drv-pol", "p2")
    finally:
        GRAPH.pop("/drives/drv-pol/items/p2", None)


def test_unresolvable_id_names_the_site_not_one_drive():
    c = _client("*")
    with pytest.raises(ValueError, match="not found in any document library"):
        c._locate("nope-id")


# ------------------------------------------------------------- glob scoping


_POLICY_HANDBOOK_META = {
    "id": "p2", "name": "handbook.pdf", "size": 3, "file": {"mimeType": "application/pdf"},
    "parentReference": {"path": "/drives/drv-pol/root:/2026"},
}


def test_fresh_client_reads_in_scope_file_by_qualified_id():
    """Every request builds a fresh client, so a read by the qualified id the
    listing handed out runs with no listing before it on this instance. The
    library map must be resolved on demand — otherwise the path loses its
    'Policies/' prefix and an in-scope file fails the glob."""
    c = _client("*", include_globs="Policies/**")
    GRAPH["/drives/drv-pol/items/p2"] = _POLICY_HANDBOOK_META
    c._get_bytes = lambda url, **_: b"%PDF-1.4"
    try:
        assert c.read_raw_bytes("drv-pol|p2") == (b"%PDF-1.4", "handbook.pdf", "application/pdf")
    finally:
        GRAPH.pop("/drives/drv-pol/items/p2", None)


def test_oversize_item_is_rejected_before_download():
    from app.data_sources.clients._file_source_common import FileTooLargeError

    c = _client("*")
    GRAPH["/drives/drv-pol/items/p2"] = {**_POLICY_HANDBOOK_META, "size": 30 * 1024 * 1024}

    def _no_download(url, **_):
        raise AssertionError("content must not be fetched for an oversize item")

    c._get_bytes = _no_download
    try:
        with pytest.raises(FileTooLargeError):
            c.read_raw_bytes("drv-pol|p2", max_bytes=25 * 1024 * 1024)
    finally:
        GRAPH.pop("/drives/drv-pol/items/p2", None)
