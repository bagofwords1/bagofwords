"""Unit tests for the OneNote Graph client.

Every Graph call is stubbed, so these run offline and deterministically. The
live end-to-end behaviour (real tenant, real OAuth, real notebooks) is covered
separately by the e2e sandbox run.

What matters here is the stuff that is easy to get subtly wrong:
  * the hierarchy → path flattening (section groups, subpages, '/' in names)
  * the incremental `prior_catalog` skip, which is the whole scaling story
  * media extraction from page HTML
  * the no-identity guard (OneNote has no app-only mode at all)
"""
import pytest

from app.data_sources.clients.base import Capability
from app.data_sources.clients._file_source_common import GlobScopeError
from app.data_sources.clients.graph_onenote_client import (
    GraphOneNoteClient,
)


# --------------------------------------------------------------------- fixtures

NOTEBOOK = "Pcb - Shaygo"

SECTIONS = [
    {
        "id": "sec-smt",
        "displayName": "SMT - Troubleshooting",
        "parentNotebook": {"id": "nb1", "displayName": NOTEBOOK},
        "parentSectionGroup": None,
    },
    {
        "id": "sec-sw",
        "displayName": "Software",
        "parentNotebook": {"id": "nb1", "displayName": NOTEBOOK},
        "parentSectionGroup": {"id": "grp-it", "displayName": "IT/OT"},
    },
    {
        "id": "sec-trash",
        "displayName": "Deleted Pages",
        "parentNotebook": {"id": "nb1", "displayName": NOTEBOOK},
        "parentSectionGroup": {"id": "grp-bin", "displayName": "OneNote_RecycleBin"},
    },
]

SECTION_GROUPS = [
    {
        "id": "grp-it",
        "displayName": "IT/OT",
        "parentNotebook": {"id": "nb1", "displayName": NOTEBOOK},
        "parentSectionGroup": None,
    },
    {
        "id": "grp-bin",
        "displayName": "OneNote_RecycleBin",
        "parentNotebook": {"id": "nb1", "displayName": NOTEBOOK},
        "parentSectionGroup": None,
    },
]

PAGES = {
    "sec-smt": [
        {
            "id": "pg-line",
            "title": "LINE SMT 1-4",
            "level": 0,
            "order": 0,
            "createdDateTime": "2023-10-05T10:55:00Z",
            "lastModifiedDateTime": "2024-01-02T09:00:00Z",
            "links": {"oneNoteClientUrl": {"href": "onenote:///line"}},
        },
        {
            "id": "pg-sub",
            "title": "CpliceProGui detail",
            "level": 1,
            "order": 1,
            "createdDateTime": "2023-10-06T10:55:00Z",
            "lastModifiedDateTime": "2024-01-03T09:00:00Z",
            "links": {},
        },
        {
            # Quick note with no title — must still get a usable path.
            "id": "pg-untitled",
            "title": "",
            "level": 0,
            "order": 2,
            "createdDateTime": "2024-02-11T08:00:00Z",
            "lastModifiedDateTime": "2024-02-11T08:00:00Z",
            "links": {},
        },
    ],
    "sec-sw": [
        {
            "id": "pg-xcopy",
            "title": "מכבשים / copy scripts",
            "level": 0,
            "order": 0,
            "createdDateTime": "2023-05-01T10:00:00Z",
            "lastModifiedDateTime": "2025-06-01T10:00:00Z",
            "links": {"oneNoteWebUrl": {"href": "https://onenote.com/xcopy"}},
        },
    ],
    "sec-trash": [
        {"id": "pg-dead", "title": "deleted thing", "level": 0, "order": 0,
         "createdDateTime": "2020-01-01T00:00:00Z",
         "lastModifiedDateTime": "2020-01-01T00:00:00Z", "links": {}},
    ],
}

PAGE_HTML = {
    "pg-line": (
        "<html><head><title>LINE SMT 1-4</title></head><body>"
        "<p>Troubleshooting <b>CpliceProGui</b></p>"
        "<p>1.If CpliceProGui without connection to line need to on the pc from line 4</p>"
        "<img src='https://graph.microsoft.com/v1.0/me/onenote/resources/r1/$value' "
        "data-fullres-src='https://graph.microsoft.com/v1.0/me/onenote/resources/r1full/$value' "
        "data-fullres-src-type='image/png' />"
        "</body></html>"
    ),
    "pg-xcopy": (
        "<html><body><p>set \"SOURCE=D:\\dp\\ver\\etc\\data\\*.*\"</p>"
        "<p>xcopy \"%SOURCE%\" \"%DEST%\" /E /C /H /R /Y /Z /I</p>"
        "<p>חיפוש תגיות</p><p>Xcopy xcopy roobocopy</p>"
        "<iframe data-original-src='https://youtu.be/demo'></iframe>"
        "</body></html>"
    ),
    "pg-sub": "<html><body><p>sub page body</p></body></html>",
    "pg-untitled": "<html><body><p>quick note</p></body></html>",
}


def _make_client(**kwargs):
    """A client with a delegated token and every Graph call stubbed."""
    c = GraphOneNoteClient(access_token="user-token", **kwargs)
    calls = {"get": [], "bytes": []}

    def fake_get(path, **_):
        calls["get"].append(path)
        if "/sectionGroups" in path:
            return {"value": SECTION_GROUPS}
        if "/sections/" in path and "/pages" in path:
            sec = path.split("/sections/", 1)[1].split("/pages", 1)[0]
            return {"value": PAGES.get(sec, [])}
        if path.endswith("/sections") or "/sections?" in path:
            return {"value": SECTIONS}
        if "/notebooks" in path:
            return {"value": [{"id": "nb1", "displayName": NOTEBOOK}]}
        if path.startswith("/me?"):
            return {"userPrincipalName": "demo1@example.com"}
        return {"value": []}

    def fake_get_bytes(path):
        calls["bytes"].append(path)
        for pid, body in PAGE_HTML.items():
            if f"/pages/{pid}/content" in path:
                return body.encode("utf-8")
        if "resources/" in path:
            # 1x1 PNG
            return (
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
                b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
            )
        return b""

    c._get = fake_get           # type: ignore[assignment]
    c._get_bytes = fake_get_bytes  # type: ignore[assignment]
    c._calls = calls            # type: ignore[attr-defined]
    return c


# ------------------------------------------------------------------ hierarchy


# --------------------------------------------------------------------- search

def test_search_matches_title_and_section_path():
    c = _make_client()
    # Matches by SECTION name even though no page is titled "Troubleshooting".
    hits = {h["id"] for h in c.search_files("smt troubleshooting")}
    assert "pg-line" in hits
    # Hebrew title matching works (local matching, not Graph search).
    assert {h["id"] for h in c.search_files("מכבשים")} == {"pg-xcopy"}


# ---------------------------------------------------------------------- grep


def test_grep_scoped_by_name_pattern():
    c = _make_client()
    out = c.grep_files("CpliceProGui", is_regex=False, name_pattern=f"{NOTEBOOK}/Software/**")
    assert out["total_matches"] == 0
    out2 = c.grep_files("CpliceProGui", is_regex=False)
    assert out2["total_matches"] >= 1


# ----------------------------------------------------------------------- read


def test_read_prefers_the_full_resolution_image_source():
    c = _make_client()
    c.read_file("pg-line")
    assert any("r1full" in u for u in c._calls["bytes"])


def test_read_enforces_glob_scope():
    # Note the glob spans the section GROUP segment ("IT-OT") too — the scope is
    # matched against the full flattened path, not just section/page.
    c = _make_client(include_globs=f"{NOTEBOOK}/IT-OT/Software/**")
    # In scope.
    assert c.read_file("pg-xcopy")["__note_page__"] is True
    # Out of scope — denied before any content fetch.
    with pytest.raises(GlobScopeError):
        c.read_file("pg-line")


# ------------------------------------------------------------------- catalog


def test_index_mode_none_returns_no_catalog():
    c = _make_client(index_mode="none")
    assert c.get_schemas() == []


def test_prior_tables_shape_also_skips_refetches():
    """The per-user sign-in sync passes `prior_tables` (metadata wrapped one
    level deeper), and that is the ONLY indexing path a delegated-only source
    ever takes — so the skip has to understand that shape too, or every
    sign-in re-fetches every page body."""
    first = _make_client()
    tables = first.get_schemas()
    prior_tables = {
        t.name: {"columns": [], "pks": [], "fks": [], "metadata_json": t.metadata_json}
        for t in tables
    }
    second = _make_client()
    second.get_schemas(prior_tables=prior_tables)
    assert len([b for b in second._calls["bytes"] if "/content" in b]) == 0


def test_catalog_is_capped_and_keeps_newest():
    c = _make_client(max_catalog_objects=1)
    tables = c.get_schemas()
    assert len(tables) == 1
    # Newest page wins the cap.
    assert tables[0].name.endswith("copy scripts")


# ------------------------------------------------------- delegated-only guards

def test_no_user_token_yields_empty_catalog_not_an_error():
    """OneNote has NO app-only mode (Microsoft retired it in March 2025), so an
    admin-side crawl before anyone signs in must degrade quietly."""
    c = GraphOneNoteClient(tenant_id="t", client_id="c", client_secret="s")
    assert c.get_schemas() == []
    assert c.list_files() == []


def test_test_connection_without_user_token_only_checks_credentials():
    c = GraphOneNoteClient(tenant_id="t", client_id="c", client_secret="s")
    c._token = lambda: "app-token"  # type: ignore[assignment]
    res = c.test_connection()
    assert res["success"] is True
    assert "sign in with Microsoft" in res["message"]


def test_test_connection_with_user_token_probes_onenote():
    c = _make_client()
    res = c.test_connection()
    assert res["success"] is True
    assert "demo1@example.com" in res["message"]
    assert NOTEBOOK in res["message"]


# ------------------------------------------------------------------ vocabulary


def test_note_tools_subclass_the_file_tools():
    from app.ai.tools.implementations.grep_files import GrepFilesTool
    from app.ai.tools.implementations.list_files import ListFilesTool
    from app.ai.tools.implementations.note_tools import (
        GrepNotesTool, ListNotesTool, ReadNoteTool, SearchNotesTool,
    )
    from app.ai.tools.implementations.read_file import ReadFileTool
    from app.ai.tools.implementations.search_files import SearchFilesTool

    assert issubclass(ListNotesTool, ListFilesTool)
    assert issubclass(ReadNoteTool, ReadFileTool)
    assert issubclass(SearchNotesTool, SearchFilesTool)
    assert issubclass(GrepNotesTool, GrepFilesTool)

    assert ListNotesTool().metadata.name == "list_notes"
    assert ReadNoteTool().metadata.name == "read_note"
    assert SearchNotesTool().metadata.name == "search_notes"
    assert GrepNotesTool().metadata.name == "grep_notes"
    assert GrepNotesTool._required_capability == Capability.GREP_NOTES
    # The base file tool must keep its own capability after the refactor.
    assert GrepFilesTool._required_capability == Capability.GREP_FILES
