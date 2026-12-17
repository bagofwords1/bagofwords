"""A dashboard's PDF is drawn the way the screen draws it, minus what only works on a screen.

artifact-globals.js picks the themed design system (runtime v11+) or the
legacy look once, at load time, from ARTIFACT_DATA.runtime.version. The PDF
page used to set ARTIFACT_DATA only after the libs had loaded, so every
dashboard printed with the legacy kit: a KPI card the author made an accent
card (coloured background, light text) came out as a white card with a blue
top bar, its headline number white on white.

The ⓘ provenance buttons are the second part: they only open on a click, so
on paper they are noise. The page never set window.__BOW_INFO, so they printed
on every widget, even on dashboards whose owner had switched them off.

The page carries the dashboard's data inside a <script> block, so the data is
escaped for it: a "</script>" in a value must not end the tag early.

The rendering tests run the PDF page in headless Chromium and check what a
reader of the PDF would see. They need Playwright, a Chromium, and the
vendored JS libs (scripts/download-vendor-libs.sh), and skip when any is
missing; the check runs when the first of them starts, not at collection.
"""
from pathlib import Path

import pytest

from app.services.report_pdf_service import ReportPdfService, _chromium_executable


_NEEDS = "needs Playwright + a downloaded Chromium + the vendored JS libs (scripts/download-vendor-libs.sh)"


@pytest.fixture(scope="module")
def browser_stack():
    """Skips the rendering tests when the stack is missing. Runs when the
    first of them starts, not while pytest collects. Only a missing piece
    skips: any other error fails, so these tests cannot stop running
    without anyone noticing."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip(_NEEDS)
    from app.services.artifact_libs import _GLOBALS_FILENAME, _PAGE_LIBS, _find_libs_dir

    libs_dir = _find_libs_dir()
    if libs_dir is None or not all(
        (libs_dir / name).is_file() for name in (*_PAGE_LIBS, _GLOBALS_FILENAME)
    ):
        pytest.skip(_NEEDS)
    explicit = _chromium_executable()
    if explicit:
        if not Path(explicit).exists():
            pytest.skip(_NEEDS)
        return
    with sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            pytest.skip(_NEEDS)

# One accent KPI card, written the way the v11 kit documents it, bound to a viz
# (which gives it an ⓘ), plus a hand-built widget marked with data-bow-viz
# (which the ⓘ overlay picks up).
ACCENT_KPI_CODE = """<script type="text/babel">
function App() {
  const viz = useArtifactData().visualizations[0];
  return (
    <div className="p-6 space-y-4">
      <KPICard title="Units sold" value="219" subtitle="68% of target" variant="accent" viz={viz} />
      <div data-bow-viz="0" className="h-24 border">custom widget</div>
    </div>
  );
}
ReactDOM.createRoot(document.getElementById('root')).render(<App />);
</script>"""


def _render(runtime_version: int | None, extra_rows: list | None = None) -> dict:
    """Load the exact HTML the PDF export prints and report what it drew."""
    from playwright.sync_api import sync_playwright

    data: dict = {"visualizations": [
        {"id": "v1", "title": "Units sold", "rows": [{"n": 219}, *(extra_rows or [])], "columns": [{"field": "n"}]},
    ]}
    if runtime_version is not None:
        data["runtime"] = {"version": runtime_version}
    html = ReportPdfService()._build_pdf_html(artifact_data=data, artifact_code=ACCENT_KPI_CODE)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=_chromium_executable())
        try:
            page = browser.new_page()
            page.emulate_media(media="print")
            page.set_content(html, wait_until="load")
            page.wait_for_selector("text=219", timeout=15000)
            page.wait_for_timeout(500)  # the ⓘ overlay mounts after first paint
            drawn = page.evaluate("""() => {
              const value = [...document.querySelectorAll('#root p')].find(e => e.textContent === '219') || null;
              const card = value ? value.closest('.relative') : null;
              return {
                legacy: window.__bowLegacyRuntime,
                hasValue: !!value,
                hasCard: !!card,
                cardBg: card ? getComputedStyle(card).backgroundColor : null,
                valueColor: value ? getComputedStyle(value).color : null,
                infoButtons: document.querySelectorAll('[data-bow-info], [data-bow-ibtn]').length,
              };
            }""")
        finally:
            browser.close()
    # A change to the KPI card's markup says what went missing, not
    # "Cannot read properties of undefined".
    assert drawn["hasValue"], "the KPI value is no longer a <p> reading '219' inside #root"
    assert drawn["hasCard"], "the KPI value is no longer inside a card with the .relative class"
    return drawn


def test_v11_dashboard_prints_with_the_themed_kit(browser_stack):
    drawn = _render(11)
    assert drawn["legacy"] is False
    # The accent card keeps its coloured background, and its number is a
    # different colour from the card it sits on (readable on paper).
    assert drawn["cardBg"] not in ("rgb(255, 255, 255)", "rgba(0, 0, 0, 0)")
    assert drawn["valueColor"] != drawn["cardBg"]


def test_unstamped_dashboard_still_prints_with_the_legacy_kit(browser_stack):
    """Artifacts authored before v11 carry no stamp and keep their old look."""
    assert _render(None)["legacy"] is True


def test_pdf_prints_no_info_buttons(browser_stack):
    """Neither the KPI card's ⓘ nor the overlay's ⓘ reach the paper."""
    assert _render(11)["infoButtons"] == 0
    assert _render(None)["infoButtons"] == 0


CLOSING_TAG = "</script><h1 id='injected'>x</h1>"


def test_the_data_is_escaped_for_its_script_block():
    """A value holding "</script>" stays inside the data: the page's tags are
    only the ones it writes (no browser needed)."""
    data = {"visualizations": [{"id": "v1", "title": CLOSING_TAG, "rows": [{"n": CLOSING_TAG}]}]}
    html = ReportPdfService()._build_pdf_html(artifact_data=data, artifact_code="")
    assert CLOSING_TAG not in html
    assert "<\\/script>" in html
    assert html.count('"id": "v1"') == 1  # the payload is written once, before the libs


def test_a_closing_tag_in_the_data_does_not_break_the_page(browser_stack):
    """With "</script>" in a row value the libs still load and the dashboard
    still draws with its kit."""
    drawn = _render(11, extra_rows=[{"n": CLOSING_TAG}])
    assert drawn["legacy"] is False
