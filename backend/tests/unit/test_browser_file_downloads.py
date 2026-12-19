"""Files a page hands over reach the report, whichever way the page delivers them.

Government and vendor portals rarely link a PDF plainly: they fetch it and
hand over a ``blob:`` URL (as a download or in a new tab), open it with
``target=_blank``, or serve it at a URL the agent opens directly. Every one of
those must end as a saved report file listed in the tool's ``downloads``,
exactly once.

These drive the real browser_navigate / browser_act tools against a local site
in a real headless Chromium; only the report file store (save_download) is
replaced. Skipped where no Chromium can be launched.
"""
from __future__ import annotations

import asyncio
import functools
import http.server
import threading
import time
from types import SimpleNamespace

import pytest

import app.ai.tools.implementations._browser_common as bc
import app.ai.tools.implementations.browser_navigate as nav_mod
from app.ai.tools.implementations.browser_act import BrowserActTool
from app.ai.tools.implementations.browser_navigate import BrowserNavigateTool
from app.ai.tools.implementations.browser_snapshot import BrowserSnapshotTool

_PDF = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)

_INDEX = b"""<html><body>
<button onclick="fetch('/files/permit.pdf').then(r=>r.blob()).then(b=>window.open(window.URL.createObjectURL(new Blob([b],{type:'application/pdf'}))))">Open in new tab</button>
<button onclick="fetch('/files/permit.pdf').then(r=>r.blob()).then(b=>{const a=document.createElement('a');a.href=window.URL.createObjectURL(b);a.download='section-2.pdf';a.click()})">Save as</button>
<a href="/files/permit.pdf" target="_blank">Plain link, new tab</a>
<a href="/other.html">Next page</a>
<button onclick="fetch('/slow/plan.pdf').then(r=>r.blob()).then(b=>{const a=document.createElement('a');a.href=window.URL.createObjectURL(b);a.download='plan.pdf';a.click()})">Slow file</button>
<button onclick="setTimeout(()=>{const a=document.createElement('a');a.href='/files/late.pdf';a.download='late.pdf';a.click()},2500)">Later file</button>
</body></html>"""

# A page the way an invisible reCAPTCHA leaves it: its badge iframe next to the
# page's own controls -- and, for contrast, a real checkbox challenge.
_BADGE_PAGE = b"""<html><body>
<button>Plan instructions</button>
<iframe title="reCAPTCHA" srcdoc="<div>protected by <b>reCAPTCHA</b></div><a href='#'>Privacy</a> - <a href='#'>Terms</a>"></iframe>
</body></html>"""
_CHALLENGE_PAGE = b"""<html><body>
<iframe title="reCAPTCHA" srcdoc="<label><input type=checkbox> I'm not a robot</label><div>protected by reCAPTCHA</div>"></iframe>
</body></html>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/slow/"):
            # Longer than a click's settle window: the portal's own API call.
            time.sleep(4)
            body, ctype = _PDF, "application/pdf"
        elif self.path.startswith("/files/"):
            body, ctype = _PDF, "application/pdf"
        elif self.path == "/badge.html":
            body, ctype = _BADGE_PAGE, "text/html"
        elif self.path == "/challenge.html":
            body, ctype = _CHALLENGE_PAGE, "text/html"
        else:
            body, ctype = _INDEX, "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _chromium_available() -> bool:
    async def probe():
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            kw = {"headless": True}
            exe = bc.chromium_executable()
            if exe:
                kw["executable_path"] = exe
            b = await p.chromium.launch(**kw)
            await b.close()
    try:
        asyncio.run(probe())
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _chromium_available(), reason="no launchable Chromium")


@pytest.fixture
def browser(site, monkeypatch):
    """Tools wired to a browser connection that allows `site`; returns
    (run, saved) where saved records every file written to the report."""
    saved: list = []

    async def fake_save(ctx, data, filename, content_type):
        saved.append({"filename": filename, "content_type": content_type, "data": data})
        return f"file-{len(saved)}"

    monkeypatch.setattr(bc, "save_download", fake_save)
    monkeypatch.setattr(nav_mod, "browser_connections", lambda ctx: [bc.BrowserConnection(id="conn", patterns=(site + "/**",))])
    report_id = f"rep-{id(saved)}"
    ctx = {"report": SimpleNamespace(id=report_id)}

    async def run(tool, inp):
        end = None
        async for ev in type(tool).run_stream.__wrapped__(tool, inp, ctx):
            if ev.type == "tool.end":
                end = ev.payload
        return end["output"]

    run.ctx = ctx
    yield run, saved, report_id


async def _click(run, session_id, label):
    s = bc.session_manager.get(session_id, run.ctx)
    snap, _ = await bc.build_snapshot(s.page)
    line = next(l for l in snap.splitlines() if label in l and "ref=" in l)
    ref = line.split("ref=")[1].split("]")[0]
    return await run(BrowserActTool(), {"session_id": session_id, "ref": ref, "action": "click"})


@pytest.mark.asyncio
@pytest.mark.parametrize("control", ["Open in new tab", "Save as", "Plain link, new tab"])
async def test_a_file_a_click_hands_over_is_saved_once(browser, site, control):
    run, saved, report_id = browser
    try:
        page = await run(BrowserNavigateTool(), {"url": site + "/"})
        assert page["success"]
        out = await _click(run, page["session_id"], control)
        assert out["success"]
        assert out["downloads"] and len(out["downloads"]) == 1
        assert len(saved) == 1
        assert saved[0]["data"].startswith(b"%PDF")
        assert saved[0]["filename"].endswith(".pdf")
        # The agent stays on the page it was working in, not a leftover tab.
        assert out["url"].startswith(site)
    finally:
        await bc.session_manager.close_report(report_id)


@pytest.mark.asyncio
async def test_opening_a_file_url_directly_saves_it(browser, site):
    run, saved, report_id = browser
    try:
        out = await run(BrowserNavigateTool(), {"url": site + "/files/notice.pdf"})
        assert out["success"], out.get("error_message")
        assert [d["filename"] for d in out["downloads"]] == ["notice.pdf"]
        assert len(saved) == 1 and saved[0]["data"].startswith(b"%PDF")
    finally:
        await bc.session_manager.close_report(report_id)


@pytest.mark.asyncio
async def test_reusing_a_session_never_saves_a_file_twice(browser, site):
    run, saved, report_id = browser
    try:
        for _ in range(3):
            page = await run(BrowserNavigateTool(), {"url": site + "/"})
        out = await _click(run, page["session_id"], "Save as")
        assert len(out["downloads"]) == 1
        assert len(saved) == 1
    finally:
        await bc.session_manager.close_report(report_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["blob:https://portal.example.gov/3f2a-11", "data:application/pdf;base64,JVBERi0="])
async def test_in_page_urls_get_a_usable_answer_not_an_allowlist_refusal(browser, url):
    run, _saved, _rid = browser
    out = await run(BrowserNavigateTool(), {"url": url})
    assert out["success"] is False
    assert out["error_code"] == "unsupported_url"


@pytest.mark.parametrize("pat", ["blob:https://portal.example.gov/**", "data:application/pdf"])
def test_in_page_url_patterns_are_rejected_with_a_reason(pat):
    err = bc.validate_url_pattern(pat)
    assert err and pat.split(":")[0] + ":" in err


@pytest.mark.asyncio
async def test_a_file_the_page_fetches_slowly_is_still_handed_to_the_click(browser, site):
    """Portals fetch the document through their own API first (seconds, after
    a captcha token call): the click waits for the request it started."""
    run, saved, report_id = browser
    try:
        page = await run(BrowserNavigateTool(), {"url": site + "/"})
        out = await _click(run, page["session_id"], "Slow file")
        assert out["success"]
        assert [d["filename"] for d in out["downloads"] or []] == ["plan.pdf"]
        assert len(saved) == 1 and saved[0]["data"].startswith(b"%PDF")
    finally:
        await bc.session_manager.close_report(report_id)


@pytest.mark.asyncio
async def test_a_file_that_arrives_after_the_click_is_collected_by_the_next_snapshot(browser, site):
    run, saved, report_id = browser
    try:
        page = await run(BrowserNavigateTool(), {"url": site + "/"})
        sid = page["session_id"]
        out = await _click(run, sid, "Later file")
        assert out["success"] and not out.get("downloads")

        s = bc.session_manager.get(sid, run.ctx)
        deadline = time.monotonic() + 15
        while not (s.download_tasks or s.received_files) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)

        snap = await run(BrowserSnapshotTool(), {"session_id": sid})
        assert [d["filename"] for d in snap["downloads"] or []] == ["late.pdf"]
        assert len(saved) == 1
        # Collected once: the next look reports nothing new.
        again = await run(BrowserSnapshotTool(), {"session_id": sid})
        assert not again.get("downloads") and len(saved) == 1
    finally:
        await bc.session_manager.close_report(report_id)


@pytest.mark.asyncio
async def test_a_made_up_session_id_resolves_to_the_conversations_only_browser(browser, site):
    run, _saved, report_id = browser
    try:
        page = await run(BrowserNavigateTool(), {"url": site + "/"})
        snap = await run(BrowserSnapshotTool(), {"session_id": "browser_session_1"})
        assert snap["success"] and snap["session_id"] == page["session_id"]

        # A session that was closed stays closed: its id never reaches the
        # browser the conversation opened after it.
        await bc.session_manager.close_report(report_id)
        fresh = await run(BrowserNavigateTool(), {"url": site + "/"})
        assert fresh["session_id"] != page["session_id"]
        assert bc.session_manager.get(page["session_id"], run.ctx) is None
    finally:
        await bc.session_manager.close_report(report_id)


@pytest.mark.asyncio
async def test_a_passive_recaptcha_badge_is_not_shown_as_a_wall_but_a_challenge_is(browser, site):
    run, _saved, report_id = browser
    try:
        badge = await run(BrowserNavigateTool(), {"url": site + "/badge.html"})
        assert "passive; not a challenge" in badge["snapshot"]
        assert "Plan instructions" in badge["snapshot"]

        challenge = await run(BrowserNavigateTool(), {"url": site + "/challenge.html"})
        assert "passive; not a challenge" not in challenge["snapshot"]
        assert "not a robot" in challenge["snapshot"]
    finally:
        await bc.session_manager.close_report(report_id)
