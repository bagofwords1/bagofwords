"""A browser screenshot is a source the answer can show and cite."""
import uuid
from types import SimpleNamespace

import pytest

from app.ai.citations import cited_ids, report_file_sources, resolve_citations, screenshot_file
from app.ai.tools.implementations._browser_common import screenshot_answer_hint


@pytest.mark.parametrize("title, url, name", [
    ("Daily News", "https://news.example.com/home", "Daily News"),
    (" ", "https://news.example.com/home", "news.example.com"),
    (None, "http://[broken", ""),
])
def test_a_screenshot_is_named_after_the_page_it_shows(title, url, name):
    file_id = str(uuid.uuid4())
    assert screenshot_file({"screenshot_file_id": file_id, "title": title, "url": url}) == (file_id, name)


@pytest.mark.parametrize("result", [None, {}, {"success": False}, {"screenshot_file_id": None}])
def test_a_capture_that_saved_nothing_is_no_source(result):
    assert screenshot_file(result) is None


@pytest.mark.parametrize("platform, shows, cites", [(None, True, True), ("slack", False, True), ("whatsapp", False, False)])
def test_the_hint_offers_only_what_the_surface_renders(platform, shows, cites):
    file_id = str(uuid.uuid4())
    hint = screenshot_answer_hint(file_id, {"platform": platform})
    assert ("{{show:" in hint) is shows
    assert ("{{cite:" in hint) is cites
    # Whatever marker it teaches must name this screenshot.
    assert all(file_id.startswith(i) for i in cited_ids(hint))
    if platform == "whatsapp":
        assert "attach_file" in hint and file_id in hint


def test_no_hint_when_the_screenshot_was_not_saved():
    assert screenshot_answer_hint(None, {}) == ""


@pytest.mark.asyncio
async def test_a_shown_screenshot_resolves_and_its_pages_are_not_trusted():
    shot = str(uuid.uuid4())
    rows = [
        ("browser_vision", {}, {"screenshot_file_id": shot, "title": "Daily News"}),
        ("browser_vision", {}, {"success": False}),
    ]

    class Db:
        async def execute(self, _query):
            return SimpleNamespace(all=lambda: rows)

    files = await report_file_sources(Db(), "report")
    assert files["names"] == {shot: "Daily News"}
    assert files["read"] == {}
    out = resolve_citations(
        [f'Here it is. {{{{cite:{shot[:8]} page="2"}}}}\n\n{{{{show:{shot[:8]}}}}}'],
        files["names"], file_ids=files["names"], aliases=files["aliases"], read_file_ids=files["read"],
    )
    assert [(e["type"], e["title"], e["shown"], e["pages"]) for e in out] == [("file", "Daily News", True, [])]
