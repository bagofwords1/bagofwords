"""Service for generating PDF exports of report artifacts using Playwright.

Rendering an artifact to PDF is NOT the same job as rendering it to a screen,
and treating it as one is what made emailed reports arrive with content
missing. Three differences drive everything in this module:

* A PDF page does not scroll. Every `overflow-x-auto` table wrapper and every
  `max-height` panel — which the dashboard codegen is explicitly told to emit —
  silently drops whatever it was hiding. `_PREPARE_PRINT_JS` expands them.
* The paper is much narrower than a desktop viewport. Laying out at 1280px and
  then printing to A4 re-flows everything into ~700px, so charts sized in
  pixels at init time (ECharts bakes the container size into the canvas) hang
  off the right edge and get cut. We lay out at the real printable width
  instead, then re-size the charts.
* Print layout has no relayout hook. `page.pdf()` does not run ResizeObserver
  callbacks, so anything that needs measuring must be measured and settled
  BEFORE the PDF call.

On top of that a dashboard is authored as one view, so it should arrive as one
page: `_fit_to_page` widens the layout until the content's aspect ratio matches
the sheet, then hands `page.pdf()` a matching scale. Past `MIN_SCALE` a single
page stops being readable, so we fall back to full-size pagination.
"""

import asyncio
import json
import logging
import math
import os
import re
import signal
import uuid
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit, urlunsplit

from app.core.render_guard import RenderEgressProxy, RendererPolicy, guard_page_requests
from app.services.artifact_libs import get_inline_scripts, get_ui_script
from app.services.jsx_transpile import json_for_script
from app.services.artifact_payload import UNSCOPED

logger = logging.getLogger(__name__)


_CSS_PX_PER_IN = 96
# A4 portrait, in inches.
_PAPER_IN = (8.27, 11.69)
_MARGIN_IN = 0.4

# Documents are not dashboards: they print portrait, at document margins, and
# they never shrink to fit one sheet — a report is as long as it is. 20mm is
# Word's own default and mirrors the `@page` rule in pages/print/doc.vue; the
# two must agree or the layout width the charts are sized at is not the width
# they are printed at.
_DOC_MARGIN_IN = 20 / 25.4

# The paper page signals that the markdown is laid out; charts settle after.
_DOC_READY_SELECTOR = "html[data-bow-doc-ready]"

# A chart figure carries `doc-viz--tall` (DocVizEmbed.vue) and is done when
# ECharts has put a canvas in it. Waiting on this instead of a fixed sleep is
# what keeps a half-drawn chart out of the export.
_DOC_CHARTS_READY_JS = """
() => {
  const figures = document.querySelectorAll('.doc-viz--tall');
  for (let i = 0; i < figures.length; i++) {
    if (!figures[i].querySelector('canvas, svg')) return false;
  }
  return true;
}
"""

# `_PREPARE_PRINT_JS` keeps whole anything that fits a sheet, which is right
# for a chart and wrong for a table: a table that will not fit the remaining
# space then jumps to the next page and leaves a hole where it was. Word breaks
# tables and repeats their header (`thead { display: table-header-group }`), and
# a document should read the same way. Rows stay unbroken either way.
_DOC_TABLE_BREAKS_JS = """
() => {
  let n = 0;
  const tables = document.querySelectorAll('.bow-doc table');
  for (let i = 0; i < tables.length; i++) {
    const table = tables[i];
    table.style.removeProperty('break-inside');
    // The card/figure a table sits in was marked too; a wrapper that also
    // holds a chart or an image keeps its rule.
    let el = table.parentElement;
    while (el && !el.classList.contains('bow-doc')) {
      if (!el.querySelector('canvas, img')) el.style.removeProperty('break-inside');
      el = el.parentElement;
    }
    n++;
  }
  return n;
}
"""

_FILE_PLACEHOLDER_RE = re.compile(r"\{\{\s*file:\s*([0-9a-fA-F-]{8,64})\s*(?:\|[^}]*)?\}\}")


def _page_geometry(landscape: bool) -> tuple[float, float, int, int]:
    """Return (paper_w_in, paper_h_in, content_w_px, content_h_px).

    The px values are the printable box in CSS pixels — the width Chromium
    lays the document out at when printing with scale 1.
    """
    w_in, h_in = _PAPER_IN
    if landscape:
        w_in, h_in = h_in, w_in
    content_w = round((w_in - 2 * _MARGIN_IN) * _CSS_PX_PER_IN)
    content_h = round((h_in - 2 * _MARGIN_IN) * _CSS_PX_PER_IN)
    return w_in, h_in, content_w, content_h


def _doc_page_geometry() -> tuple[int, int]:
    """The printable box of a document page, in CSS pixels.

    This is the width the paper page is laid out at, so a chart is measured for
    the sheet it lands on rather than for a desktop window.
    """
    w_in, h_in = _PAPER_IN
    return (
        round((w_in - 2 * _DOC_MARGIN_IN) * _CSS_PX_PER_IN),
        round((h_in - 2 * _DOC_MARGIN_IN) * _CSS_PX_PER_IN),
    )


def _chromium_executable() -> Optional[str]:
    """Explicit Chromium path, where the deployment provides one.

    Same convention as every other headless launch in the app (artifact render
    validation, thumbnails, jsx_transpile): images that ship a system Chromium
    instead of Playwright's own download point BOW_CHROMIUM_EXECUTABLE at it.
    """
    return os.environ.get("BOW_CHROMIUM_EXECUTABLE") or None


# Where start.sh binds uvicorn inside the standard image.
_SELF_SERVED_ORIGIN = "http://127.0.0.1:3000"


def _render_origin() -> str:
    """Origin the headless browser loads this deployment's own pages from.

    BOW_RENDER_ORIGIN wins when set (a split frontend, a non-standard port).
    Otherwise the standard image serves the SPA from this very process
    (SERVE_FRONTEND=1, see app/core/spa.py), so the page is loaded from the
    process itself over loopback. Never via base_url there: that is the public
    address, which usually sits behind a TLS proxy whose certificate (an
    internal CA, say) the bundled Chromium does not trust — the export then
    died on net::ERR_CERT_AUTHORITY_INVALID — or behind SSO, or does not even
    resolve from inside the container.

    Without either, base_url is the best guess — with one fix: `0.0.0.0` is an
    address to LISTEN on, not one to connect to.
    """
    override = (os.environ.get("BOW_RENDER_ORIGIN") or "").strip()
    if override:
        return override.rstrip("/")

    if os.environ.get("SERVE_FRONTEND", "").lower() in ("1", "true", "yes"):
        return _SELF_SERVED_ORIGIN

    from app.settings.config import settings

    base = (getattr(settings.bow_config, "base_url", None) or "http://127.0.0.1:3000").strip()
    parts = urlsplit(base if "//" in base else f"http://{base}")
    host = parts.hostname or "127.0.0.1"
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme or "http", netloc, "", "", "")).rstrip("/")


# Runs in the page right before measuring/printing. Takes the printable page
# height in CSS px so it only marks blocks that can actually fit on a page as
# unbreakable (telling Chromium to avoid breaking inside something taller than
# the sheet just moves the overflow around).
_PREPARE_PRINT_JS = """
(pageHeightPx) => {
  const stats = {expanded: 0, unstuck: 0, unbreakable: 0};

  // 1. Un-clip anything that is actually hiding content.
  //    Only elements that BOTH clip and have content beyond the clip are
  //    touched, so decorative overflow:hidden (rounded corners, masks) and
  //    ellipsis truncation keep their intended look. Expanding one container
  //    can push content past its parent, hence the repeated passes.
  for (let pass = 0; pass < 5; pass++) {
    let changed = 0;
    const all = document.querySelectorAll('*');
    for (let i = 0; i < all.length; i++) {
      const el = all[i];
      const cs = getComputedStyle(el);
      if (cs.textOverflow === 'ellipsis') continue;
      const clipsX = cs.overflowX !== 'visible';
      const clipsY = cs.overflowY !== 'visible';
      if (!clipsX && !clipsY) continue;
      const hidesX = clipsX && el.scrollWidth > el.clientWidth + 1;
      const hidesY = clipsY && el.scrollHeight > el.clientHeight + 1;
      if (!hidesX && !hidesY) continue;
      el.style.setProperty('overflow', 'visible', 'important');
      if (cs.maxHeight !== 'none') el.style.setProperty('max-height', 'none', 'important');
      if (cs.maxWidth !== 'none') el.style.setProperty('max-width', 'none', 'important');
      if (hidesY && cs.height !== 'auto') el.style.setProperty('height', 'auto', 'important');
      changed++; stats.expanded++;
    }
    if (!changed) break;
  }

  // 2. A max-width that the content has outgrown (a centered `max-w-7xl`
  //    wrapper around a 14-column table) does not clip — the content just
  //    spills out of its card and off the sheet. Let the box grow instead.
  {
    const all = document.querySelectorAll('*');
    for (let i = 0; i < all.length; i++) {
      const el = all[i];
      if (getComputedStyle(el).maxWidth === 'none') continue;
      if (el.scrollWidth <= el.clientWidth + 1) continue;
      el.style.setProperty('max-width', 'none', 'important');
      stats.widened = (stats.widened || 0) + 1;
    }
  }

  // 3. position:sticky has no meaning on paper and makes Chromium repeat or
  //    strand headers mid-flow.
  const all = document.querySelectorAll('*');
  for (let i = 0; i < all.length; i++) {
    if (getComputedStyle(all[i]).position === 'sticky') {
      all[i].style.setProperty('position', 'static', 'important');
      stats.unstuck++;
    }
  }

  // 4. Keep cards, charts and table rows whole across page boundaries.
  const blocks = document.querySelectorAll(
    'table, tr, canvas, img, figure, [class*="card"], [class*="Card"], [class*="rounded"]'
  );
  for (let i = 0; i < blocks.length; i++) {
    const h = blocks[i].getBoundingClientRect().height;
    if (h > 0 && h <= pageHeightPx) {
      blocks[i].style.setProperty('break-inside', 'avoid', 'important');
      stats.unbreakable++;
    } else {
      // Taller than the sheet after a relayout: keeping it unbreakable would
      // only push the overflow around.
      blocks[i].style.removeProperty('break-inside');
    }
  }
  return stats;
}
"""

# ECharts sizes its canvas from the container at init and only re-reads it on
# resize; page.pdf() never fires one, so a chart laid out at another width would
# print at that width. Animations are switched off at the same time: a print is
# a single instant, and catching a chart mid-animation puts a half-drawn series
# in the export.
_RESIZE_CHARTS_JS = """
() => {
  if (typeof echarts === 'undefined') return 0;
  let n = 0;
  document.querySelectorAll('[_echarts_instance_]').forEach((el) => {
    const chart = echarts.getInstanceByDom(el);
    if (!chart) return;
    try { chart.setOption({animation: false, animationDurationUpdate: 0}, false); } catch (e) {}
    try { chart.resize(); n++; } catch (e) {}
  });
  window.dispatchEvent(new Event('resize'));
  return n;
}
"""

# scrollWidth/scrollHeight on the root under-report: content that escapes a
# centred, width-capped wrapper does not always grow the root's scrollable
# overflow, and a PDF cut off exactly there is the bug this module exists to
# fix. Fall back to the furthest painted edge of any element.
_MEASURE_JS = """
() => {
  const de = document.documentElement, b = document.body;
  let w = Math.max(de.scrollWidth, b ? b.scrollWidth : 0);
  let h = Math.max(de.scrollHeight, b ? b.scrollHeight : 0);
  const sx = window.scrollX, sy = window.scrollY;
  const all = document.querySelectorAll('body *');
  for (let i = 0; i < all.length; i++) {
    const cs = getComputedStyle(all[i]);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.position === 'fixed') continue;
    const r = all[i].getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    if (r.right + sx > w) w = r.right + sx;
    if (r.bottom + sy > h) h = r.bottom + sy;
  }
  return {w: Math.ceil(w), h: Math.ceil(h)};
}
"""

# Injected into every rendered artifact. Complements _PREPARE_PRINT_JS with the
# rules that are cheaper to express as CSS than to walk the DOM for.
_PRINT_CSS = """
  html, body, #root { min-height: 100%; margin: 0; padding: 0; }
  @media print {
    /* height:100% pins the document to one viewport box; on paper the
       document has to be free to run as long as its content. */
    html, body, #root { height: auto !important; }
    body { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    thead { display: table-header-group; }
    tfoot { display: table-footer-group; }
    tr, img, canvas, svg { break-inside: avoid; }
    /* Scroll affordances are noise on paper. */
    ::-webkit-scrollbar { display: none; }
  }
"""


def _kill_chromium_tree(marker: str) -> int:
    """SIGKILL the Chromium launched with `marker` in its argv, descendants first.

    When a render times out, the task cancellation can interrupt Playwright's
    own teardown, and even a clean teardown cannot stop a renderer whose main
    thread is spinning in JS: it never services the shutdown IPC, survives its
    parent's death, reparents to init and burns a core forever. So the process
    tree has to be walked and killed leaf-first while the parent links are
    still intact. /proc-based and best-effort: on hosts without /proc (deploys
    run on Linux) this is a silent no-op.
    """
    killed = 0
    try:
        children_by_parent: dict[int, list[int]] = {}
        marked: list[int] = []
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
                stat = Path(f"/proc/{pid}/stat").read_text()
            except OSError:
                continue
            try:
                # Field 4 of /proc/pid/stat, after the parenthesised comm
                # (which may itself contain spaces).
                ppid = int(stat.rsplit(")", 1)[1].split()[1])
            except (IndexError, ValueError):
                continue
            children_by_parent.setdefault(ppid, []).append(pid)
            if marker in cmdline:
                marked.append(pid)

        def _descendants(pid: int):
            for child in children_by_parent.get(pid, []):
                yield from _descendants(child)
                yield child

        for root in marked:
            for pid in [*_descendants(root), root]:
                try:
                    os.kill(pid, signal.SIGKILL)
                    killed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return killed


class ReportPdfService:
    """Generates PDF snapshots of artifacts using headless Chromium."""

    UPLOADS_DIR = Path(__file__).parent.parent.parent / "uploads" / "pdfs"
    PPTX_DIR = Path(__file__).parent.parent.parent / "uploads" / "pptx"

    # Below this the one-page fit is too small to read, so we stop shrinking
    # and let the dashboard paginate at full size instead.
    MIN_SCALE = 0.4
    # How many widen-and-remeasure rounds the fit search gets.
    MAX_FIT_PASSES = 4
    # Hard cap on the layout box. Content wider than this is scaled down rather
    # than laid out at an absurd width.
    MAX_LAYOUT_WIDTH = 4000
    # Breathing room added when content forces the layout wider than the page.
    OVERFLOW_GUTTER_PX = 32
    # Seconds to let ECharts re-render after each layout change.
    SETTLE_SECONDS = 1.2
    # Hard wall-clock cap on one Chromium render. The individual Playwright
    # calls each have their own timeout, but page.pdf() does not — a wedged
    # renderer (huge canvas at device_scale_factor=2, OOMing tab) would
    # otherwise hang the awaiting request forever, and with it every caller
    # queued on the per-report export lock.
    RENDER_TIMEOUT_SECONDS = 150

    def __init__(self):
        self.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    async def generate_pdf(
        self,
        artifact_id: str,
        html_content: str,
        mode: str = "page",
    ) -> Optional[str]:
        """Render HTML to PDF via Playwright.

        Returns:
            Relative path to the PDF file (e.g. "pdfs/{id}.pdf"), or None on failure.
        """
        try:
            from playwright.async_api import async_playwright  # noqa: F401
        except ImportError:
            logger.warning("Playwright not installed, skipping PDF generation")
            return None

        return await self._bounded_render(
            artifact_id,
            lambda marker: self._generate_pdf_inner(artifact_id, html_content, marker),
        )

    async def _bounded_render(self, artifact_id: str, make_render) -> Optional[str]:
        """Run one Chromium render under the wall-clock cap, killing the leak.

        Shared by the dashboard and document renderers: the timeout is the
        interesting part, because cancellation interrupts Playwright's teardown
        and a wedged renderer survives even a clean one.
        """
        # Unique argv marker so a timed-out render's Chromium tree can be
        # found and killed (see _kill_chromium_tree). Chromium ignores unknown
        # switches.
        marker = f"--bow-pdf-export={uuid.uuid4().hex}"
        try:
            return await asyncio.wait_for(
                make_render(marker), timeout=self.RENDER_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            logger.error(
                "PDF render for artifact %s exceeded %ss; aborting",
                artifact_id, self.RENDER_TIMEOUT_SECONDS,
            )
            killed = await asyncio.to_thread(_kill_chromium_tree, marker)
            if killed:
                logger.info(
                    "Killed %s leftover Chromium processes for artifact %s",
                    killed, artifact_id,
                )
            return None
        except Exception as e:
            logger.exception(f"Failed to generate PDF for artifact {artifact_id}: {e}")
            await asyncio.to_thread(_kill_chromium_tree, marker)
            return None

    async def generate_doc_pdf(
        self, artifact_id: str, doc: dict[str, Any]
    ) -> Optional[str]:
        """Render a document artifact to PDF via the app's own paper page.

        Returns the relative path ("pdfs/{id}.pdf"), or None on failure.
        """
        try:
            from playwright.async_api import async_playwright  # noqa: F401
        except ImportError:
            logger.warning("Playwright not installed, skipping PDF generation")
            return None

        return await self._bounded_render(
            artifact_id,
            lambda marker: self._generate_doc_pdf_inner(artifact_id, doc, marker),
        )

    async def _generate_doc_pdf_inner(
        self, artifact_id: str, doc: dict[str, Any], marker: str
    ) -> Optional[str]:
        """Print frontend/pages/print/doc.vue with this document's data.

        The doc's own renderer is DocViewer.vue — markdown-it, the ECharts
        wrapper every chart in the app uses, mermaid. Reproducing that
        server-side would be a second renderer to keep in step, so the export
        drives the real one: inject the data, load the standalone paper page,
        settle it, print it. No app shell is involved, which is the whole point
        — printing the shell is what produced a narrow ribbon of text down the
        right margin of twenty sheets.
        """
        from playwright.async_api import async_playwright

        pdf_path = self.UPLOADS_DIR / f"{artifact_id}.pdf"
        content_w, content_h = _doc_page_geometry()
        url = f"{_render_origin()}/print/doc"
        # Only the app's own render origin (+ RENDER_ASSET_HOSTS) is reachable.
        policy = RendererPolicy([_render_origin()])

        try:
            async with RenderEgressProxy(policy.decide, label="PDF render") as egress, async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True, args=[marker], executable_path=_chromium_executable(),
                    **egress.launch_kwargs(),
                )
                # Lay out at the printable width from the start so ECharts
                # bakes the paper's width into its canvas, and at 2x so those
                # canvases are not the one blurry thing on the page.
                page = await browser.new_page(
                    viewport={"width": content_w, "height": content_h},
                    device_scale_factor=2,
                )
                await page.emulate_media(media="print", color_scheme="light")
                await guard_page_requests(page, policy.allows_url, allows_image=policy.allows_image, label="PDF render")

                # Injected BEFORE navigation: the page renders from this and
                # fetches nothing, so the route needs no session — and can
                # never serve a document to whoever opens it directly.
                await page.add_init_script(
                    f"window.__BOW_DOC__ = {json.dumps(doc, default=str)};"
                )

                response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                if response is not None and not response.ok:
                    logger.warning(
                        "Doc PDF: %s returned HTTP %s for artifact %s",
                        url, response.status, artifact_id,
                    )
                    await browser.close()
                    return None

                await page.wait_for_selector(_DOC_READY_SELECTOR, timeout=30000)
                try:
                    await page.wait_for_function(_DOC_CHARTS_READY_JS, timeout=30000)
                except Exception:
                    logger.warning(
                        "Doc PDF: charts did not finish rendering for artifact %s",
                        artifact_id,
                    )

                # The same print preparation the dashboard export uses: expand
                # what clips, unstick sticky headers, and keep whole anything
                # that fits a sheet.
                await page.add_style_tag(content=_PRINT_CSS)
                await self._settle(page, content_h)
                try:
                    await page.evaluate(_DOC_TABLE_BREAKS_JS)
                except Exception as e:
                    logger.warning("Doc PDF: could not free table page breaks: %s", e)

                # No fit-to-page search here. A document is as long as it is;
                # shrinking it to one sheet is what a dashboard wants, not a
                # report someone is going to read.
                pdf_bytes = await page.pdf(
                    prefer_css_page_size=True,
                    print_background=True,
                )
                await browser.close()

            pdf_path.write_bytes(pdf_bytes)
            logger.info(
                "Rendered doc PDF for artifact %s: layout_width=%spx", artifact_id, content_w
            )
            return f"pdfs/{artifact_id}.pdf"

        except Exception as e:
            logger.exception(f"Failed to generate doc PDF for artifact {artifact_id}: {e}")
            return None

    async def _generate_pdf_inner(
        self, artifact_id: str, html_content: str, marker: str
    ) -> Optional[str]:
        """The actual render. Callers go through generate_pdf, which bounds this
        with RENDER_TIMEOUT_SECONDS and turns any failure into None."""
        from playwright.async_api import async_playwright

        pdf_path = self.UPLOADS_DIR / f"{artifact_id}.pdf"

        # Dashboards are authored as wide grids, so a landscape sheet needs the
        # least shrink to hold one. (Only page-mode artifacts reach this path;
        # decks convert from their .pptx and docs print through
        # _generate_doc_pdf_inner, portrait and unshrunk.)
        paper_w_in, paper_h_in, content_w, content_h = _page_geometry(landscape=True)
        # The page is set_content()'d with every library inlined: it needs no
        # network at all, so nothing but RENDER_ASSET_HOSTS is reachable.
        policy = RendererPolicy()

        try:
            async with RenderEgressProxy(policy.decide, label="PDF render") as egress, async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True, args=[marker], executable_path=_chromium_executable(),
                    **egress.launch_kwargs(),
                )
                # Lay out at the printable width from the start: responsive
                # breakpoints and every JS-measured chart size are then computed
                # for the paper, not for a desktop window that does not exist.
                # device_scale_factor=2 keeps canvas-based charts crisp — they
                # are rasters in the PDF, unlike the text around them.
                page = await browser.new_page(
                    viewport={"width": content_w, "height": content_h},
                    device_scale_factor=2,
                )
                await page.emulate_media(media="print")
                await guard_page_requests(page, policy.allows_url, allows_image=policy.allows_image, label="PDF render")

                await page.set_content(html_content, wait_until="networkidle")

                # Wait for React to mount and render content
                try:
                    await page.wait_for_function("""
                        () => {
                            const root = document.getElementById('root');
                            if (!root || root.children.length === 0) return false;
                            const spinners = root.querySelectorAll('svg animateTransform');
                            for (let i = 0; i < spinners.length; i++) {
                                const svg = spinners[i].closest('svg');
                                if (svg && svg.offsetWidth > 0 && svg.offsetHeight > 0) return false;
                            }
                            return true;
                        }
                    """, timeout=15000)
                except Exception:
                    pass

                # Wait for charts/tables to render (canvas, svg, table elements)
                try:
                    await page.wait_for_function("""
                        () => {
                            const root = document.getElementById('root');
                            if (!root) return false;
                            const hasContent = root.querySelectorAll('canvas, svg:not([class*="spinner"]):not([class*="loading"]), table, .recharts-wrapper, [class*="chart"], [class*="viz"]').length > 0;
                            const hasText = root.innerText && root.innerText.trim().length > 20;
                            return hasContent || hasText;
                        }
                    """, timeout=30000)
                except Exception:
                    logger.warning("Timed out waiting for chart content to render for artifact %s", artifact_id)

                # Wait for chart animations to settle
                await asyncio.sleep(3)

                layout_w, scale = await self._fit_to_page(
                    page, artifact_id, content_w, content_h
                )

                pdf_bytes = await page.pdf(
                    width=f"{paper_w_in}in",
                    height=f"{paper_h_in}in",
                    print_background=True,
                    scale=scale,
                    margin={
                        "top": f"{_MARGIN_IN}in", "bottom": f"{_MARGIN_IN}in",
                        "left": f"{_MARGIN_IN}in", "right": f"{_MARGIN_IN}in",
                    },
                )

                await browser.close()

            pdf_path.write_bytes(pdf_bytes)
            logger.info(
                "Rendered PDF for artifact %s: layout_width=%spx scale=%.3f",
                artifact_id, layout_w, scale,
            )
            return f"pdfs/{artifact_id}.pdf"

        except Exception as e:
            logger.exception(f"Failed to generate PDF for artifact {artifact_id}: {e}")
            return None

    async def _layout_at(self, page, width: int, content_h: int) -> tuple[int, dict]:
        """Settle the document at a layout width and report what it measures.

        If the content turns out to need MORE width than it was given — an
        un-clipped nowrap table, an image with an intrinsic size — it is given
        that width and re-settled rather than left to be cut at the page edge.
        The re-settle matters: charts read their container size once, so a
        width the charts never saw would print them at the wrong size.
        """
        measured: dict[str, Any] = {"w": width, "h": content_h}
        for _ in range(3):
            width = max(1, min(width, self.MAX_LAYOUT_WIDTH))
            await page.set_viewport_size({"width": width, "height": content_h})
            await self._settle(page, content_h)
            measured = await page.evaluate(_MEASURE_JS)
            if measured["w"] <= width + 1 or width >= self.MAX_LAYOUT_WIDTH:
                break
            # A block does not apply its padding to content that overflows it,
            # so a table given exactly its own width ends up with its last
            # column border flush against the card edge and the page margin —
            # it reads as cut even though nothing is missing. Add a gutter.
            width = measured["w"] + self.OVERFLOW_GUTTER_PX
        return width, measured

    async def _fit_to_page(
        self, page, artifact_id: str, content_w: int, content_h: int
    ) -> tuple[int, float]:
        """Un-clip the document and find a layout width + scale that fits a page.

        Chromium lays a printed page out at `content_w / scale` CSS px, so
        choosing a scale is the same as choosing a layout width — and a wider
        layout is what buys height, because responsive grids reflow into more
        columns and get shorter. Search over layout width, then report the
        matching scale.

        Returns (layout_width_px, scale).
        """
        max_fit_w = round(content_w / self.MIN_SCALE)
        layout_w = content_w
        fits = False

        for attempt in range(1, self.MAX_FIT_PASSES + 1):
            layout_w, measured = await self._layout_at(page, layout_w, content_h)

            # A document H tall and W wide fits one sheet at layout width L
            # when H <= content_h * L / content_w and W <= L. Solve for L.
            # If the layout reflows with width, H shrinks as L grows and the
            # next pass converges downward; if it does not (fixed-height charts,
            # long tables), this is already the exact answer.
            needed_w = max(measured["w"], content_w * measured["h"] / content_h)
            fits = needed_w <= layout_w + 1
            logger.debug(
                "PDF fit pass %s for %s: layout_w=%s doc=%sx%s needed_w=%.0f fits=%s",
                attempt, artifact_id, layout_w, measured["w"], measured["h"],
                needed_w, fits,
            )
            if fits or needed_w > max_fit_w:
                break
            if abs(needed_w - layout_w) / layout_w < 0.02:
                # Converged without quite fitting; take it rather than oscillate.
                layout_w = math.ceil(needed_w)
                layout_w, measured = await self._layout_at(page, layout_w, content_h)
                fits = measured["w"] <= layout_w + 1 and (
                    measured["h"] <= content_h * layout_w / content_w + 1
                )
                break
            layout_w = math.ceil(needed_w)

        if not fits:
            # One page would mean shrinking past legibility. Go back to full
            # size and let it paginate — still full-width, still nothing
            # clipped, just more than one sheet.
            logger.info(
                "Artifact %s does not fit one page above scale %.2f; "
                "paginating at full size", artifact_id, self.MIN_SCALE,
            )
            layout_w, _ = await self._layout_at(page, content_w, content_h)

        scale = max(0.1, min(1.0, content_w / layout_w))
        return layout_w, round(scale, 4)

    async def _settle(self, page, content_h: int) -> None:
        """Prepare the DOM for paper and give the charts time to re-render."""
        try:
            stats = await page.evaluate(_PREPARE_PRINT_JS, content_h)
            logger.debug("PDF print prep: %s", stats)
        except Exception as e:
            logger.warning("PDF print prep failed: %s", e)
        try:
            await page.evaluate(_RESIZE_CHARTS_JS)
        except Exception:
            pass
        await asyncio.sleep(self.SETTLE_SECONDS)

    async def generate_for_report(
        self, report_id: str, *, viewer: Any = UNSCOPED, out_key: Optional[str] = None,
    ) -> Optional[str]:
        """Generate a PDF for the latest artifact of a report.

        `viewer` (a User, or None for an anonymous share-link reader) resolves
        every query's rows through viewer_data_policy.resolve_step_data — the
        public JSON view's path — so the PDF holds exactly what that reader
        may see. Omitted (UNSCOPED), the stored snapshot is rendered as before.

        `out_key` names the output file (UPLOADS_DIR/<out_key>.pdf) instead of
        the artifact id — per-recipient renders (report_bursting) use a unique
        key so one reader's copy can never be overwritten by, or served as,
        another's. The caller owns (and deletes) that file.

        Returns:
            Absolute filesystem path to the PDF, or None on failure.
        """
        try:
            from app.dependencies import async_session_maker
            from app.models.artifact import Artifact, ArtifactVersion
            from app.services.viewer_data_policy import report_snapshot_withheld
            from sqlalchemy import select

            async with async_session_maker() as db:
                # A report-level PDF renders the shared Step.data snapshot with
                # no user in scope. In viewer-identity mode on user-scoped
                # connections that snapshot is credential-differentiated creator
                # data — refuse (callers skip the attachment). Owner-initiated
                # per-artifact exports use generate_for_artifact, not this path.
                if await report_snapshot_withheld(db, str(report_id)):
                    logger.info(
                        "Refusing report PDF for %s: snapshot withheld "
                        "(viewer-identity mode on user-scoped connections)", report_id,
                    )
                    return None

                # Prefer the dashboard: a report that has one shows it, and
                # that is what a report-level PDF should be. A deck falls back
                # to its .pptx (_render_slides_pdf) and a document to its paper
                # page (_render_doc_pdf), so a report made only of one of those
                # still exports rather than silently producing nothing.
                artifact = None
                for wanted_mode in ("page", "slides", "doc"):
                    stmt = (
                        select(ArtifactVersion)
                        # Mode lives on the parent Artifact — explicit join.
                        .join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
                        .where(
                            ArtifactVersion.report_id == report_id,
                            ArtifactVersion.deleted_at.is_(None),
                            Artifact.mode == wanted_mode,
                        )
                        .order_by(ArtifactVersion.created_at.desc())
                        .limit(1)
                    )
                    result = await db.execute(stmt)
                    artifact = result.scalar_one_or_none()
                    if artifact is not None and artifact.content:
                        break
                    artifact = None

                if not artifact:
                    logger.warning(f"No artifact found for report {report_id}")
                    return None

                from app.services.viewer_data_policy import org_has_company_policy
                if await org_has_company_policy(db, artifact.organization_id):
                    return None
                viewer = await self._attach_viewer(db, viewer)
                return await self._render_artifact_pdf(db, artifact, viewer=viewer, out_key=out_key)

        except Exception as e:
            logger.exception(f"Failed to generate PDF for report {report_id}: {e}")
            return None

    async def generate_for_artifact(
        self, artifact_id: str, *, viewer: Any = UNSCOPED, out_key: Optional[str] = None,
    ) -> Optional[str]:
        """Generate a PDF for a specific artifact.

        `viewer` / `out_key` as in generate_for_report.

        Returns:
            Absolute filesystem path to the PDF, or None on failure.
        """
        try:
            from app.dependencies import async_session_maker
            from app.models.artifact import ArtifactVersion

            async with async_session_maker() as db:
                artifact = await db.get(ArtifactVersion, artifact_id)
                if not artifact or artifact.deleted_at is not None or not artifact.content:
                    logger.warning(f"No usable artifact found for id {artifact_id}")
                    return None

                from app.services.viewer_data_policy import org_has_company_policy
                if await org_has_company_policy(db, artifact.organization_id):
                    return None
                viewer = await self._attach_viewer(db, viewer)
                return await self._render_artifact_pdf(db, artifact, viewer=viewer, out_key=out_key)

        except Exception as e:
            logger.exception(f"Failed to generate PDF for artifact {artifact_id}: {e}")
            return None

    async def generate_for_release(self, db, render) -> Optional[str]:
        """Generate a PDF of a published dashboard for one reader
        (dashboard_data.ReleaseRender: the release's content and the rows that
        reader may see). Returns the absolute path, or None on failure."""
        try:
            from app.services.viewer_data_policy import org_has_company_policy
            if not render.content or await org_has_company_policy(db, render.organization_id):
                return None
            return await self._render_artifact_pdf(db, render)
        except Exception as e:
            logger.exception(f"Failed to generate PDF for {render.id}: {e}")
            return None

    @staticmethod
    async def _attach_viewer(db, viewer: Any) -> Any:
        """Re-load a User viewer in this session.

        The viewer usually comes from another session (a request, a bursting
        loop); the policy checks behind resolve_step_data read relationships
        off it, which a detached instance cannot lazy-load."""
        if viewer is UNSCOPED or viewer is None:
            return viewer
        from app.models.user import User

        return (await db.get(User, str(viewer.id))) or viewer

    def _out_file_id(self, artifact, out_key: Optional[str]) -> str:
        """The file stem a render writes to under UPLOADS_DIR.

        Defaults to the artifact id (the shared, overwritten export path every
        caller used before). A per-recipient render passes its own key so two
        readers' copies of one artifact can never overwrite — and be served
        as — each other."""
        if out_key:
            if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,119}", out_key) or ".." in out_key:
                raise ValueError("unsafe PDF output key")
            return out_key
        return str(artifact.id)

    async def _render_artifact_pdf(
        self, db, artifact, *, viewer: Any = UNSCOPED, out_key: Optional[str] = None,
    ) -> Optional[str]:
        """Dispatch to the renderer that matches the artifact's mode.

        Returns the absolute filesystem path to the PDF, or None on failure.
        """
        mode = (artifact.mode or "page").lower()
        file_id = self._out_file_id(artifact, out_key)

        if mode == "slides":
            # A slides artifact's content['code'] is python-pptx source, not
            # HTML — feeding it to the HTML renderer produced a blank page.
            # The deck itself is the artifact; convert that. For a reader
            # whose rows differ from the stored ones the deck is re-run from
            # its stored code, or refused (see deck_bytes_for_viewer).
            return await self._render_slides_pdf(db, artifact, viewer=viewer, file_id=file_id)

        if mode == "doc":
            # A doc is markdown + {{viz:...}} placeholders, rendered by
            # DocViewer.vue. It has no content['code'] for the HTML path below,
            # and its own renderer is the frontend's — so print that.
            return await self._render_doc_pdf(db, artifact, viewer=viewer, file_id=file_id)

        return await self._render_page_pdf(db, artifact, viewer=viewer, file_id=file_id)

    async def _render_doc_pdf(
        self, db, artifact, *, viewer: Any = UNSCOPED, file_id: Optional[str] = None,
    ) -> Optional[str]:
        """Collect a document's data and print it on paper.

        Returns the absolute filesystem path to the PDF, or None on failure.
        """
        from app.services.artifact_payload import collect_visualizations

        file_id = file_id or str(artifact.id)
        markdown = (artifact.content or {}).get("markdown") or ""
        if not markdown.strip():
            logger.warning("Doc artifact %s has no markdown to render", artifact.id)
            return None

        doc = {
            "title": artifact.title or "Document",
            "markdown": markdown,
            # Same collection (and same ordering) the dashboard export uses, so
            # a {{viz:id}} binds to exactly the rows the viewer sees.
            "visualizations": await collect_visualizations(db, artifact, viewer=viewer),
            "files": await self._doc_file_datauris(db, markdown),
        }
        rel_path = await self.generate_doc_pdf(file_id, doc)
        if rel_path:
            return str(self.UPLOADS_DIR / f"{file_id}.pdf")
        return None

    async def _doc_file_datauris(self, db, markdown: str) -> dict[str, str]:
        """Embedded images by file id, as data: URIs.

        A doc references files by placeholder rather than recording them in
        content['files'] the way a dashboard does, so the ids come from the
        markdown itself. The headless browser has no session to fetch them with
        — without this every {{file:...}} would print as "image unavailable".
        """
        from app.ai.tools.implementations._artifact_images import build_file_datauris

        ids = list(dict.fromkeys(_FILE_PLACEHOLDER_RE.findall(markdown)))
        if not ids:
            return {}
        try:
            entries = await build_file_datauris(db, [{"id": fid} for fid in ids])
        except Exception as e:
            logger.warning("Doc PDF: could not inline embedded files: %s", e)
            return {}
        return {e["id"]: e["dataUri"] for e in entries if e.get("dataUri")}

    def _baked_deck(self, artifact) -> Optional[tuple[bytes, str]]:
        """(bytes, filename) of the .pptx slide generation wrote to disk."""
        from app.services import storage
        src = None
        if artifact.pptx_path:
            candidate = Path(artifact.pptx_path)
            if storage.ensure_local(candidate):
                src = candidate
        if src is None:
            candidate = self.PPTX_DIR / f"{artifact.id}.pptx"
            if storage.ensure_local(candidate):
                src = candidate
        if src is None:
            logger.warning("No .pptx on disk for slides artifact %s", artifact.id)
            return None
        try:
            return src.read_bytes(), src.name
        except OSError as e:
            logger.warning("Could not read deck for slides artifact %s: %s", artifact.id, e)
            return None

    async def deck_bytes_for_viewer(self, db, artifact, viewer: Any) -> Optional[bytes]:
        """The .pptx a given reader may receive, or None when there is none.

        A deck is produced by its stored python-pptx code (content['code'])
        executed over the visualizations' rows — create_artifact and
        edit_artifact both run it through PptxCodeExecutor with no LLM in the
        loop. So:

        * the stored rows are exactly what this reader sees (owner, plain
          decks) → the deck generation already wrote;
        * the reader resolves to their OWN rows for some query (a signed-in
          member who ran an identity-scoped query) → the stored code is
          re-executed in the sandbox over those rows, never the baked file;
        * any query is withheld from the reader, or the deck has no stored
          code to replay → None (callers refuse / send without the deck).
        """
        from app.services.artifact_payload import (
            ROWS_PERSONAL, ROWS_WITHHELD, viewer_rows_state,
        )

        from app.services.viewer_data_policy import org_has_company_policy
        if await org_has_company_policy(db, getattr(artifact, "organization_id", None)):
            return None
        state = await viewer_rows_state(db, artifact, viewer)
        if state == ROWS_WITHHELD:
            logger.info("Refusing deck for %s: rows withheld from this viewer", artifact.id)
            return None
        if state == ROWS_PERSONAL:
            return await self._replay_deck(db, artifact, viewer)
        baked = self._baked_deck(artifact)
        return baked[0] if baked else None

    async def _replay_deck(self, db, artifact, viewer: Any) -> Optional[bytes]:
        """Re-execute a deck's stored code over `viewer`'s rows (no LLM)."""
        import tempfile

        from app.ai.code_execution.pptx_executor import PptxCodeExecutor
        from app.ai.tools.implementations._artifact_images import load_image_bytes
        from app.models.report import Report
        from app.services.artifact_payload import collect_visualizations

        content = artifact.content or {}
        code = content.get("code") or ""
        if not code.strip():
            # Nothing to replay (a deck known only as a finished binary): the
            # baked file holds someone else's rows, so there is no deck for
            # this reader.
            logger.info("Deck %s has no stored code to re-run for this viewer", artifact.id)
            return None

        # Same shape edit_artifact hands the executor when it re-runs a deck:
        # the artifact's own visualizations, in its index order.
        vizs = await collect_visualizations(db, artifact, viewer=viewer)
        wanted = [str(v) for v in (content.get("visualization_ids") or [])]
        if wanted:
            by_id = {v["id"]: v for v in vizs}
            vizs = [by_id[v] for v in wanted if v in by_id]
        vizs = [{k: val for k, val in v.items() if k != "applied_params"} for v in vizs]

        report = await db.get(Report, artifact.report_id)
        report_data = {
            "id": str(report.id) if report else None,
            "title": getattr(report, "title", None) if report else None,
            "theme": getattr(report, "theme", None) if report else None,
        }
        images = await load_image_bytes(db, content.get("files") or [])

        with tempfile.TemporaryDirectory(prefix="bow-deck-") as td:
            out = Path(td) / "deck.pptx"
            try:
                await asyncio.to_thread(
                    PptxCodeExecutor(logger=logger).execute_pptx_code,
                    code=code, visualizations=vizs, report=report_data,
                    output_path=out, images=images,
                )
                return out.read_bytes()
            except Exception as e:  # noqa: BLE001
                logger.warning("Re-running deck %s for a viewer failed: %s", artifact.id, e)
                return None

    async def _render_slides_pdf(
        self, db, artifact, *, viewer: Any = UNSCOPED, file_id: Optional[str] = None,
    ) -> Optional[str]:
        """Convert a slides artifact's .pptx (for this reader) to PDF via LibreOffice."""
        from app.data_sources.clients._office_convert import office_to_pdf_bytes

        file_id = file_id or str(artifact.id)
        if viewer is UNSCOPED:
            baked = self._baked_deck(artifact)
            if baked is None:
                return None
            raw, name = baked
        else:
            raw = await self.deck_bytes_for_viewer(db, artifact, viewer)
            if raw is None:
                return None
            name = f"{artifact.id}.pptx"

        # Blocking subprocess — off the event loop. The shared helper already
        # handles the per-call LibreOffice profile (concurrent conversions
        # otherwise block each other) and every failure mode.
        data = await asyncio.to_thread(office_to_pdf_bytes, raw, name)
        if not data:
            logger.warning(
                "LibreOffice could not convert the deck for slides artifact %s; "
                "sending without a PDF attachment", artifact.id,
            )
            return None

        dest = self.UPLOADS_DIR / f"{file_id}.pdf"
        dest.write_bytes(data)
        return str(dest)

    async def _render_page_pdf(
        self, db, artifact, *, viewer: Any = UNSCOPED, file_id: Optional[str] = None,
    ) -> Optional[str]:
        """Build the dashboard HTML (with its report's data) and render to PDF.

        Returns the absolute filesystem path to the PDF, or None on failure.
        """
        from app.services.artifact_payload import collect_artifact_payload

        file_id = file_id or str(artifact.id)
        payload = await collect_artifact_payload(db, artifact, viewer=viewer)
        if payload is None:
            return None

        html_content = self._build_pdf_html(
            artifact_data=payload,
            artifact_code=artifact.content.get("code", ""),
        )

        rel_path = await self.generate_pdf(
            artifact_id=file_id,
            html_content=html_content,
            mode=artifact.mode or "page",
        )

        if rel_path:
            return str(self.UPLOADS_DIR / f"{file_id}.pdf")
        return None

    def _build_pdf_html(
        self,
        artifact_data: dict,
        artifact_code: str,
    ) -> str:
        """Build the standalone HTML the headless browser renders for print.

        Only a page (dashboard) artifact reaches here: slides print from their
        .pptx (_render_slides_pdf) and a doc from its own viewer
        (_render_doc_pdf), so the page libs are always the ones to load.

        artifact_data comes from services.artifact_payload.collect_artifact_payload
        — shared with the standalone HTML export so both stay in step. PDF
        exports are shareable documents, so it renders anonymously
        (current_user is None).
        """
        # Escaped for a <script> block, as the HTML export does: a "</script>"
        # in a row value, a title or a filter must not end the tag early (the
        # libs after it would be lost and the rest parsed as HTML).
        data_json = json_for_script(artifact_data)

        page_scripts = get_inline_scripts(mode="page") + get_ui_script(artifact_data.get("runtime"))

        # ARTIFACT_DATA goes in BEFORE the libs: artifact-globals.js decides at
        # load time, from ARTIFACT_DATA.runtime.version, whether to draw with
        # the themed kit (v11+) or the legacy one, and ingests the param store.
        # Set only in <body>, every dashboard printed with the legacy kit —
        # accent KPI cards came out white with their values invisible. Same
        # order as thumbnail_service and the standalone HTML export.
        # __BOW_INFO = false: the per-widget ⓘ only opens on a click, so paper
        # never shows it, whatever the dashboard's show_widget_info (the HTML
        # export and the render check do the same).
        return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <script>window.ARTIFACT_DATA = {data_json}; window.__BOW_INFO = false;</script>
  {page_scripts}
  <style>{_PRINT_CSS}</style>
</head>
<body>
  <div id="root"></div>
  <script>
    window.useArtifactData = function() {{ return window.ARTIFACT_DATA; }};
  </script>
  {artifact_code}
</body>
</html>"""
