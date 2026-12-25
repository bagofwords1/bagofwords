"""Unit tests for SharePoint/OneDrive (GraphDriveClient) and GoogleDriveClient.

Focuses on the pure logic — URL building, filtering, capability declarations,
registry wiring, file-as-table mapping — without hitting the network.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.data_sources.clients.graph_drive_client import (
    OnedriveClient,
    SharepointClient,
)
from app.data_sources.clients.google_drive_client import GoogleDriveClient


# --------------------------------------------------------------- registry


class TestRegistry:


    def test_connected_message_branches(self):
        """The success message must reflect catalog ownership + data_shape."""
        from app.services.connection_service import _connected_message

        # per_user catalog → don't lie about admin-side counts
        msg = _connected_message("onedrive", 0)
        assert "their own files" in msg
        # shared file catalog with zero items → "no files visible yet"
        msg = _connected_message("sharepoint", 0)
        assert "No files visible yet" in msg
        # shared file catalog with items
        msg = _connected_message("sharepoint", 5)
        assert "Found 5 files" in msg
        # tools catalog
        msg = _connected_message("mcp", 3)
        assert "tools" in msg.lower()
        # SQL tables
        msg = _connected_message("postgresql", 12)
        assert "12 tables" in msg

    def test_catalog_nouns(self):
        """Shape-level nouns plus per-entry overrides (Power BI, mail)."""
        from app.schemas.data_source_registry import catalog_nouns_for, data_shape_for

        # Shape fallbacks
        assert catalog_nouns_for("postgresql") == ("table", "tables")
        assert catalog_nouns_for("onedrive") == ("file", "files")
        assert catalog_nouns_for("mongodb") == ("collection", "collections")
        assert catalog_nouns_for("mcp") == ("tool", "tools")
        # Per-entry overrides
        assert catalog_nouns_for("powerbi") == ("model table", "model tables")
        assert catalog_nouns_for("outlook_mail") == ("message", "messages")
        assert catalog_nouns_for("gmail_mail") == ("message", "messages")
        # Unknown types get the SQL-style default
        assert catalog_nouns_for("does_not_exist") == ("table", "tables")
        assert data_shape_for("does_not_exist") == "tables"
        assert data_shape_for("onedrive") == "files"


    def test_resolve_client_class(self):
        from app.schemas.data_source_registry import resolve_client_class

        assert resolve_client_class("sharepoint") is SharepointClient
        assert resolve_client_class("onedrive") is OnedriveClient
        assert resolve_client_class("google_drive") is GoogleDriveClient

    def test_admin_credential_fields(self):
        """Default auth variant must collect the admin OAuth-app creds."""
        from app.schemas.data_source_registry import default_credentials_schema_for

        sp_fields = default_credentials_schema_for("sharepoint").model_fields
        assert {"tenant_id", "client_id", "client_secret"} <= set(sp_fields)

        od_fields = default_credentials_schema_for("onedrive").model_fields
        assert {"tenant_id", "client_id", "client_secret"} <= set(od_fields)

        gd_fields = default_credentials_schema_for("google_drive").model_fields
        assert {"oauth_client_id", "oauth_client_secret"} <= set(gd_fields)


# ---------------------------------------------------------- capabilities


# -------------------------------------------------------- construction


class TestSharePointConstruction:
    def test_basic_init(self):
        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://contoso.sharepoint.com/sites/Finance",
            folder_path="Reports/2025", allowed_extensions="xlsx,csv",
        )
        assert c.mode == "sharepoint"
        assert c.folder_path == "Reports/2025"
        assert c.allowed_extensions == {"xlsx", "csv"}
        assert c.is_document_based is True


class TestGoogleDriveConstruction:
    def test_basic_init(self):
        c = GoogleDriveClient(
            access_token="tok",
            folder_id="abc123", allowed_extensions="csv,gsheet",
        )
        assert c.folder_id == "abc123"
        assert c.allowed_extensions == {"csv", "gsheet"}
        assert c.is_document_based is True


    def test_drive_params_with_shared_drive(self):
        c = GoogleDriveClient(access_token="t", shared_drive_id="SDID")
        p = c._drive_params()
        assert p["driveId"] == "SDID"
        assert p["corpora"] == "drive"

    def test_root_folder_resolution(self):
        c = GoogleDriveClient(access_token="t", folder_id="F", shared_drive_id="S")
        assert c._root_folder_id() == "F"
        c2 = GoogleDriveClient(access_token="t", shared_drive_id="S")
        assert c2._root_folder_id() == "S"
        c3 = GoogleDriveClient(access_token="t")
        assert c3._root_folder_id() == "root"


    def test_missing_token_raises_on_use(self):
        c = GoogleDriveClient()
        with pytest.raises(ValueError, match="no access token"):
            c._headers()


# -------------------------------------------- list_files end-to-end (mocked)


class TestGraphListFiles:
    def _client(self, **kwargs):
        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://x.sharepoint.com/sites/A",
            **kwargs,
        )
        # Skip the resolution roundtrip; pretend we already resolved.
        c._site_id = "site-id"
        c._drive_id = "drive-id"
        c._root_item_id = "root-item-id"
        c.access_token = "fake-token"
        return c


    def test_list_files_recursive(self, monkeypatch):
        # Pins the folder walk; the delta path is covered in test_graph_throttling.
        import app.data_sources.clients.graph_drive_client as gdc
        monkeypatch.setattr(gdc, "GRAPH_USE_DELTA", False)
        c = self._client(recursive=True)
        # First page: 1 file + 1 folder. Second page (folder children): 1 file.
        responses = iter([
            {"value": [
                {"id": "1", "name": "a.csv",
                 "lastModifiedDateTime": "2025-01-01T00:00:00Z",
                 "file": {"mimeType": "text/csv"}, "webUrl": "https://x/1"},
                {"id": "f1", "name": "sub", "folder": {"childCount": 1}},
            ]},
            {"value": [
                {"id": "2", "name": "b.csv",
                 "lastModifiedDateTime": "2025-01-02T00:00:00Z",
                 "file": {"mimeType": "text/csv"}, "webUrl": "https://x/2"},
            ]},
        ])
        with patch.object(c, "_get", side_effect=lambda *a, **k: next(responses)):
            files = c.list_files()
        names = sorted(f["name"] for f in files)
        assert names == ["a.csv", "b.csv"]
        # Path reflects nesting for the second file
        b = next(f for f in files if f["name"] == "b.csv")
        assert b["path"] == "sub/b.csv"


class TestTrimToData:
    """Regression: real-world Excel sheets often have leading blank rows
    before the header row (Book 7.xlsx → headers on row 7, data on rows
    8+). pd.read_excel with header=0 reads row 1 as the header → empty
    frame. _trim_to_data finds the real table by dropping all-empty
    rows / columns and promoting the first remaining row to header."""


    def test_fully_empty_returns_empty_frame(self):
        import pandas as pd
        from app.data_sources.clients.graph_drive_client import _trim_to_data
        raw = pd.DataFrame([[None, None], [None, None]])
        out = _trim_to_data(raw)
        assert out.empty


class TestGraphFilenameResolution:
    """Regression: LLM often passes filenames where Graph expects opaque
    item IDs. The client should detect filename-shaped inputs and resolve
    via path or search before hitting /items/{id}."""

    def _client(self):
        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://x.sharepoint.com/sites/A",
        )
        c._drive_id = "drive-id"
        c.access_token = "fake"
        return c


    def test_filename_resolves_via_path_lookup(self):
        c = self._client()
        with patch.object(c, "_get", return_value={"id": "RESOLVED-ID", "name": "Book 7.xlsx"}):
            assert c._resolve_item_id("drive-id", "Book 7.xlsx") == "RESOLVED-ID"

    def test_filename_falls_back_to_search(self):
        """Path lookup raises (file not at expected path) → search fallback
        finds it by name."""
        c = self._client()
        calls = {"n": 0}

        def fake_get(url):
            calls["n"] += 1
            # First call (path lookup) — simulate Graph 404 by raising
            if calls["n"] == 1:
                raise ValueError("404 not found")
            # Second call (search) — return name match
            return {"value": [
                {"id": "FOLDER-ID", "folder": {}, "name": "subfolder"},
                {"id": "REAL-ID", "name": "Book 7.xlsx"},
            ]}

        with patch.object(c, "_get", side_effect=fake_get):
            assert c._resolve_item_id("drive-id", "Book 7.xlsx") == "REAL-ID"

    def test_unresolvable_filename_returns_input(self):
        """If both path and search fail, pass through — Graph will 404 with
        a clearer error than swallowing silently."""
        c = self._client()
        with patch.object(c, "_get", side_effect=ValueError("404")):
            assert c._resolve_item_id("drive-id", "nonsense.xlsx") == "nonsense.xlsx"


# ---------------------------------------------- Google list_files (mocked)


class TestGoogleListFiles:
    def _client(self, **kwargs):
        return GoogleDriveClient(access_token="tok", **kwargs)

    def test_filters_folders_and_extensions(self):
        # recursive=False so the mock fixture (which always returns the same
        # files including a folder) doesn't loop infinitely. This test
        # exercises filter logic, not recursion semantics.
        c = self._client(allowed_extensions="csv,gsheet", recursive=False)
        files = [
            {"id": "1", "name": "data.csv", "mimeType": "text/csv",
             "modifiedTime": "2025-01-01", "size": "10", "webViewLink": "u1"},
            {"id": "2", "name": "Pipeline", "mimeType": "application/vnd.google-apps.spreadsheet",
             "modifiedTime": "2025-01-02", "webViewLink": "u2"},
            {"id": "3", "name": "doc.pdf", "mimeType": "application/pdf",
             "modifiedTime": "2025-01-03", "size": "5", "webViewLink": "u3"},
            {"id": "4", "name": "sub", "mimeType": "application/vnd.google-apps.folder"},
        ]
        with patch.object(c, "_get", return_value={"files": files}):
            results = c.list_files()
        names = sorted(f["name"] for f in results)
        assert names == ["Pipeline", "data.csv"]


# ---------------------------------------------------- test_connection


class TestTestConnection:
    def test_onedrive_admin_only_does_not_hit_me_drive(self):
        """Regression: admin-only OneDrive test_connection must not call /me/drive
        (which returns 400 'request is only valid with delegated auth')."""
        c = OnedriveClient(tenant_id="t", client_id="c", client_secret="s")
        with patch.object(c, "_token", return_value="app-only-token") as tok, \
             patch.object(c, "_resolve_drive_id") as resolve_drive:
            result = c.test_connection()
        assert result["success"] is True
        assert tok.called
        assert not resolve_drive.called
        assert "sign in" in result["message"].lower()


    def test_sharepoint_admin_only_resolves_site_not_drive(self):
        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://x.sharepoint.com/sites/A",
        )
        with patch.object(c, "_token", return_value="app-only-token"), \
             patch.object(c, "_resolve_site_id", return_value="site-id") as resolve_site, \
             patch.object(c, "_resolve_drive_id") as resolve_drive:
            result = c.test_connection()
        assert result["success"] is True
        assert resolve_site.called
        assert not resolve_drive.called

    def test_delegated_runs_full_path(self):
        """User access_token present → resolve drive + root, then probe the root.

        The probe is what proves the scoped root is actually readable; it is
        deliberately ONE bounded page (see
        `test_delegated_probe_is_bounded_and_never_walks`), not a listing.
        """
        c = OnedriveClient(access_token="user-token")
        with patch.object(c, "_token", return_value="user-token"), \
             patch.object(c, "_resolve_drives", return_value=[("drive-1", "OneDrive")]) as resolve_drives, \
             patch.object(c, "_resolve_root_item_id") as resolve_root, \
             patch.object(c, "_list_children", return_value=[{"id": "1", "name": "a.csv"}]):
            result = c.test_connection()
        assert result["success"] is True
        assert resolve_drives.called
        assert resolve_root.called
        assert "connected" in result["message"].lower()

    def test_delegated_probe_is_bounded_and_never_walks(self):
        """A connection test must not enumerate the drive.

        Testing a delegated Graph connection used to be cheap, but the pre-save
        test path then counted files via a full recursive walk — one Graph
        round-trip per folder. The test itself now reads a single small page of
        the scoped root and reports per-step timings.
        """
        c = OnedriveClient(access_token="user-token")
        with patch.object(c, "_token", return_value="user-token"), \
             patch.object(c, "_resolve_drives", return_value=[("drive-1", "OneDrive")]), \
             patch.object(c, "_resolve_root_item_id", return_value="root-1"), \
             patch.object(c, "_list_children", return_value=[]) as children, \
             patch.object(c, "_walk") as walk:
            result = c.test_connection()

        assert result["success"] is True
        assert not walk.called, "test_connection must never walk the drive"
        assert children.call_count == 1
        _, kwargs = children.call_args
        assert kwargs["max_entries"] <= 5 and kwargs["page_size"] <= 5
        # Per-step timings are the diagnostic: a slow test says WHICH step.
        assert {"token_ms", "drive_ms", "root_ms", "probe_ms", "total_ms"} <= set(
            result["timings"]
        )
        assert result["details"]["auth"] == "delegated"
        # Readable-but-empty is a pass — files can arrive later.
        assert "empty" in result["message"].lower()

    def test_failed_test_still_reports_timings_and_details(self):
        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://x.sharepoint.com/sites/A",
        )
        with patch.object(c, "_token", side_effect=ValueError("bad secret")):
            result = c.test_connection()
        assert result["success"] is False
        assert "bad secret" in result["message"]
        assert "total_ms" in result["timings"]
        assert result["details"]["auth"] == "service_principal"

    def test_google_drive_no_token_skips_calls(self):
        c = GoogleDriveClient()
        # No network call should happen
        with patch.object(c, "_get") as get:
            result = c.test_connection()
        assert result["success"] is True
        assert not get.called
        assert "sign in" in result["message"].lower()


    def test_onedrive_get_schemas_without_user_token_is_empty(self):
        c = OnedriveClient(tenant_id="t", client_id="c", client_secret="s")
        with patch.object(c, "_resolve_drive_id") as resolve_drive:
            schemas = c.get_schemas()
        assert schemas == []
        assert not resolve_drive.called


    def test_google_drive_list_files_without_token_returns_empty(self):
        c = GoogleDriveClient()
        with patch.object(c, "_get") as get:
            files = c.list_files()
        assert files == []
        assert not get.called

    def test_google_drive_with_token_calls_about(self):
        c = GoogleDriveClient(access_token="t")
        with patch.object(c, "_get", return_value={"user": {"emailAddress": "x@y"}}) as get, \
             patch.object(c, "_list_in_folder", return_value=[]):
            result = c.test_connection()
        assert result["success"] is True
        assert get.called


# -------------------------------------------- OAuth params service wiring


class TestOAuthServiceWiring:
    def _conn(self, type, creds):
        m = MagicMock()
        m.id = "x"
        m.type = type
        m.decrypt_credentials.return_value = creds
        return m


    def test_google_drive_scopes(self):
        from app.services.connection_oauth_service import get_oauth_params

        params = get_oauth_params(self._conn("google_drive", {
            "oauth_client_id": "C", "oauth_client_secret": "S",
        }))
        assert params["provider_name"] == "google"
        assert "drive.readonly" in params["scopes"]
        assert "spreadsheets.readonly" in params["scopes"]

    def test_google_drive_missing_creds_raises(self):
        from app.services.connection_oauth_service import get_oauth_params

        with pytest.raises(ValueError, match="oauth_client"):
            get_oauth_params(self._conn("google_drive", {}))

    def test_mcp_oauth_params(self):
        """MCP OAuth pre-configured: admin enters authorize/token URLs + client
        creds + scopes + optional audience. The audience is RFC 8707 resource
        indicator and audience-binds the token to the MCP server."""
        from app.services.connection_oauth_service import get_oauth_params

        params = get_oauth_params(self._conn("mcp", {
            "authorize_url": "https://idp.example.com/oauth/authorize",
            "token_url": "https://idp.example.com/oauth/token",
            "client_id": "cid",
            "client_secret": "cs",
            "scopes": "openid profile offline_access",
            "audience": "https://mcp.example.com",
        }))
        assert params["provider_name"] == "mcp"
        assert params["authorize_url"].startswith("https://idp")
        assert params["audience"] == "https://mcp.example.com"
        assert params["scopes"] == "openid profile offline_access"

    def test_mcp_oauth_missing_required_fields_raises(self):
        from app.services.connection_oauth_service import get_oauth_params

        with pytest.raises(ValueError, match="missing authorize_url"):
            get_oauth_params(self._conn("mcp", {"client_id": "x"}))

    def test_graph_search_results_carry_relative_path(self):
        """search_files entries must expose the clean root-relative path (the
        same shape list_files produces), NOT the raw Graph parentReference
        ('/drives/b!…/root:/…') — the UI shows this value on expand."""
        c = OnedriveClient(access_token="t")
        entry = {
            "id": "item-1",
            "name": "acme_2025.pdf",
            "parentReference": {"path": "/drives/b!abc123/root:/Contracts/Signed"},
            "file": {"mimeType": "application/pdf"},
            "size": 10,
            "lastModifiedDateTime": "2025-01-01",
            "webUrl": "https://sharepoint.example/x",
        }
        with patch.object(c, "_resolve_drives", return_value=[("drive-id", "OneDrive")]), \
             patch.object(c, "_get", return_value={"value": [entry]}):
            results = c.search_files("acme")
        assert len(results) == 1
        path = results[0]["path"]
        assert path == "Contracts/Signed/acme_2025.pdf"
        assert "/drives/" not in path and "root:" not in path


    def _google_search_get(self, hits, tree):
        """A fake `_get` for GDrive search: the search call returns `hits`; a
        files/{id} call returns that folder's parents from `tree`."""

        def fake_get(url, params=None, **kw):
            if url.rstrip("/").endswith("/files"):
                return {"files": hits}
            fid = url.rsplit("/", 1)[-1]
            return {"id": fid, "parents": tree.get(fid, [])}
        return fake_get


    def test_google_search_nonrecursive_keeps_only_direct_children(self):
        from app.data_sources.clients.google_drive_client import GoogleDriveClient
        c = GoogleDriveClient(access_token="t", folder_id="F", recursive=False)
        hits = [
            {"id": "direct", "name": "d.csv", "mimeType": "text/csv", "parents": ["F"]},
            {"id": "nested", "name": "n.csv", "mimeType": "text/csv", "parents": ["sub"]},
        ]
        tree = {"sub": ["F"], "F": ["root"]}
        with patch.object(c, "_get", side_effect=self._google_search_get(hits, tree)):
            got = {f["id"] for f in c.search_files("q")}
        assert got == {"direct"}

    def test_mcp_oauth_audience_propagates_to_token_request(self):
        """RFC 8707 `resource` parameter is added to token-exchange body when
        an audience is configured."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch
        from app.services.connection_oauth_service import exchange_code_for_tokens

        params = {
            "token_url": "https://idp.example.com/token",
            "client_id": "cid",
            "client_secret": "cs",
            "audience": "https://mcp.example.com",
        }
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "access_token": "tok", "refresh_token": "rt",
            "expires_in": 3600, "token_type": "Bearer",
        }
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.post.return_value = fake_response

        with patch("app.services.connection_oauth_service.httpx.AsyncClient", return_value=fake_client):
            asyncio.run(exchange_code_for_tokens(
                params, code="code", redirect_uri="https://x.com/cb",
            ))
        post_kwargs = fake_client.post.call_args
        body = post_kwargs.kwargs.get("data") or post_kwargs.args[1]
        assert body.get("resource") == "https://mcp.example.com"


# ------------------------------------------- rich document reads (docx/pptx/pdf)


def _docx_bytes(text: str) -> bytes:
    """Minimal but valid OOXML zip the shared extractor can read."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "word/document.xml",
            "<w:document><w:body><w:p><w:r>"
            f"<w:t>{text}</w:t>"
            "</w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


_DOC_TEXT = "New customer onboarding checklist for the support team"


class TestDocumentTextFromBytes:

    def test_unreadable_bytes_yield_empty(self):
        from app.data_sources.clients._document_text import extract_document_text_from_bytes

        assert extract_document_text_from_bytes(b"\x00\x01 not a zip", "a.docx") == ""


class TestGraphDocumentRead:
    def _client(self):
        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://x.sharepoint.com/sites/A",
        )
        c._drive_id = "drive-id"
        c.access_token = "fake"
        return c

    def _meta(self, name):
        return {
            "id": "OPAQUEID123456789012345678901234", "name": name,
            "parentReference": {"path": "/drives/drive-id/root:"},
            "file": {"mimeType": "application/octet-stream"},
        }

    def test_docx_returns_extracted_text(self):
        c = self._client()
        with patch.object(c, "_get", return_value=self._meta("guide.docx")), \
             patch.object(c, "_get_bytes", return_value=_docx_bytes(_DOC_TEXT)):
            out = c.read_file("OPAQUEID123456789012345678901234")
        assert isinstance(out, str)
        assert _DOC_TEXT in out

    def test_unextractable_pdf_falls_back_to_bytes(self):
        """Scanned/image-based document → raw bytes so the tool can render
        it for a vision model instead of surfacing an empty text read."""
        c = self._client()
        junk = b"%PDF-1.4 not really a pdf"
        with patch.object(c, "_get", return_value=self._meta("scan.pdf")), \
             patch.object(c, "_get_bytes", return_value=junk):
            out = c.read_file("OPAQUEID123456789012345678901234")
        assert out == junk


    def test_read_raw_bytes_enforces_glob_scope(self):
        from app.data_sources.clients._file_source_common import GlobScopeError

        c = SharepointClient(
            tenant_id="t", client_id="c", client_secret="s",
            site_url="https://x.sharepoint.com/sites/A",
            include_globs="Reports/**",
        )
        c._drive_id = "drive-id"
        c.access_token = "fake"
        with patch.object(c, "_get", return_value=self._meta("guide.docx")), \
             patch.object(c, "_get_bytes", return_value=b"x"), \
             pytest.raises(GlobScopeError):
            c.read_raw_bytes("OPAQUEID123456789012345678901234")


class TestGoogleDocumentRead:
    def test_docx_returns_extracted_text(self):
        c = GoogleDriveClient(access_token="tok")
        meta = {
            "id": "opaqueid", "name": "guide.docx",
            "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
        with patch.object(c, "_get", return_value=meta), \
             patch.object(c, "_get_bytes", return_value=_docx_bytes(_DOC_TEXT)):
            out = c.read_file("opaqueid")
        assert isinstance(out, str)
        assert _DOC_TEXT in out

    def test_read_raw_bytes_exports_google_native_as_pdf(self):
        c = GoogleDriveClient(access_token="tok")
        meta = {"id": "opaqueid", "name": "Notes", "mimeType": "application/vnd.google-apps.document"}
        with patch.object(c, "_get", return_value=meta), \
             patch.object(c, "_get_bytes", return_value=b"%PDF") as gb:
            content, name, mime = c.read_raw_bytes("opaqueid")
        assert (content, name, mime) == (b"%PDF", "Notes.pdf", "application/pdf")
        assert gb.call_args.kwargs.get("params", {}).get("mimeType") == "application/pdf" or \
            "export" in gb.call_args.args[0]


class TestGoogleReadScope:
    """A read BY ID (the picker's attach, the read_file tool) must re-check the
    connection's scope — the listing/search paths filter their results, but an
    id the OAuth token can reach is not automatically inside THIS connection's
    folder / shared drive / allowed types. Without this, a folder-scoped
    connection leaks any file the user's token can see."""

    def _fake_get(self, file_meta, tree):
        """`_get` that returns `file_meta` for the file read, and a parents-only
        doc for each folder-ancestry lookup from `tree`."""

        def fake_get(url, params=None, **kw):
            fid = url.rsplit("/", 1)[-1]
            if fid == file_meta["id"]:
                return file_meta
            return {"id": fid, "parents": tree.get(fid, [])}
        return fake_get

    def test_rejects_file_outside_the_scoped_folder(self):
        from app.data_sources.clients._file_source_common import GlobScopeError
        c = GoogleDriveClient(access_token="tok", folder_id="F")
        meta = {"id": "o", "name": "secret.csv", "mimeType": "text/csv",
                "size": "10", "parents": ["other"]}
        tree = {"other": ["root"], "root": [], "F": ["root"]}
        with patch.object(c, "_get", side_effect=self._fake_get(meta, tree)), \
             patch.object(c, "_get_bytes", return_value=b"x"), \
             pytest.raises(GlobScopeError):
            c.read_raw_bytes("o")

    def test_allows_file_inside_the_scoped_folder(self):
        c = GoogleDriveClient(access_token="tok", folder_id="F")
        meta = {"id": "g", "name": "in.csv", "mimeType": "text/csv",
                "size": "10", "parents": ["F"]}
        with patch.object(c, "_get", side_effect=self._fake_get(meta, {})), \
             patch.object(c, "_get_bytes", return_value=b"region,amount\n"):
            content, name, mime = c.read_raw_bytes("g")
        assert name == "in.csv" and content == b"region,amount\n"

    def test_rejects_disallowed_extension(self):
        from app.data_sources.clients._file_source_common import GlobScopeError
        c = GoogleDriveClient(access_token="tok", allowed_extensions="csv")
        meta = {"id": "p", "name": "export.pdf", "mimeType": "application/pdf",
                "size": "10", "parents": ["anywhere"]}
        with patch.object(c, "_get", side_effect=self._fake_get(meta, {})), \
             patch.object(c, "_get_bytes", return_value=b"%PDF"), \
             pytest.raises(GlobScopeError):
            c.read_raw_bytes("p")

    def test_rejects_file_outside_the_shared_drive(self):
        from app.data_sources.clients._file_source_common import GlobScopeError
        c = GoogleDriveClient(access_token="tok", shared_drive_id="SD")
        meta = {"id": "x", "name": "a.csv", "mimeType": "text/csv",
                "size": "10", "parents": ["p"], "driveId": "OTHER"}
        with patch.object(c, "_get", side_effect=self._fake_get(meta, {})), \
             patch.object(c, "_get_bytes", return_value=b"x"), \
             pytest.raises(GlobScopeError):
            c.read_raw_bytes("x")


class TestGoogleSearchPagination:
    def test_follows_pagination_until_in_scope_hits_found(self):
        """A folder-scoped search drops out-of-scope hits AFTER the provider
        pages, so an entirely out-of-scope first page must not starve the picker
        — nextPageToken is followed until an in-scope match is found."""
        from app.data_sources.clients.google_drive_client import GoogleDriveClient
        c = GoogleDriveClient(access_token="t", folder_id="F")
        tree = {"other": ["root"], "root": []}

        def fake_get(url, params=None, **kw):
            if url.rstrip("/").endswith("/files"):
                if (params or {}).get("pageToken") == "p2":
                    return {"files": [{"id": "good", "name": "g.csv",
                                       "mimeType": "text/csv", "parents": ["F"]}]}
                return {"files": [{"id": "bad", "name": "b.csv", "mimeType": "text/csv",
                                   "parents": ["other"]}], "nextPageToken": "p2"}
            fid = url.rsplit("/", 1)[-1]
            return {"id": fid, "parents": tree.get(fid, [])}

        with patch.object(c, "_get", side_effect=fake_get):
            got = {f["id"] for f in c.search_files("q")}
        assert got == {"good"}

    def test_stops_after_the_page_cap(self):
        """A huge drive with no in-scope match must still terminate — the page
        cap bounds how many pages a fruitless scoped search walks."""
        from app.data_sources.clients.google_drive_client import GoogleDriveClient
        c = GoogleDriveClient(access_token="t", folder_id="F")
        calls = {"pages": 0}

        def fake_get(url, params=None, **kw):
            if url.rstrip("/").endswith("/files"):
                calls["pages"] += 1
                # Always out of scope, always another page.
                return {"files": [{"id": f"x{calls['pages']}", "name": "x.csv",
                                   "mimeType": "text/csv", "parents": ["other"]}],
                        "nextPageToken": "more"}
            return {"id": url.rsplit("/", 1)[-1], "parents": ["root"]}

        with patch.object(c, "_get", side_effect=fake_get):
            got = c.search_files("q")
        assert got == []
        assert calls["pages"] <= 10  # SEARCH_MAX_PAGES
