"""Chart images for chat channels, drawn like the figures of a report answer.

The drawing is the frontend's (frontend/utils/chartImage.ts, bundled to
public/libs/chart-image.js): the same code that draws a figure in a report, run
here in a headless browser with the result's rows. Nothing on the page is
model-written, and it gets no network.
"""

import asyncio
import json
import logging
import os
import tempfile
import time
from typing import Optional

from app.services.artifact_libs import get_chart_image_scripts

logger = logging.getLogger(__name__)

RENDER_TIMEOUT_S = 30.0
# Phones show the image wider than its CSS size: 520px * 2.5 = 1300px.
_DEVICE_SCALE = 2.5
# Each render is a Chromium of its own; an answer with several charts queues.
_slots = asyncio.Semaphore(2)


async def _screenshot(payload: str) -> Optional[bytes]:
    from playwright.async_api import async_playwright

    html = f'<!doctype html><meta charset="utf-8"><body style="margin:0"><div id="chart-image"></div>{get_chart_image_scripts()}</body>'
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True, executable_path=os.environ.get("BOW_CHROMIUM_EXECUTABLE") or None,
        )
        try:
            context = await browser.new_context(
                viewport={"width": 520, "height": 800}, device_scale_factor=_DEVICE_SCALE, offline=True,
            )
            page = await context.new_page()
            await page.set_content(html, wait_until="load")
            drawn = await page.evaluate("(json) => BowChartImage.renderChartImage(echarts, JSON.parse(json))", payload)
            if not drawn:
                return None
            return await page.locator("#chart-image").screenshot(type="png")
        finally:
            await browser.close()


async def render_chart_image(
    *, title: str, view: Optional[dict], data_model: Optional[dict], data: Optional[dict], locale: str,
) -> Optional[str]:
    """Path of a PNG of the chart (the caller deletes it), or None when there is
    no image to send: no rows, a chart type without one, or a failed render."""
    if not (data or {}).get("rows"):
        return None
    chart_type = ((view or {}).get("view") or view or data_model or {}).get("type")
    payload = json.dumps(
        {"title": title, "view": view, "dataModel": data_model, "locale": locale,
         "data": {"rows": data["rows"], "columns": data.get("columns") or []}},
        default=str,
    )
    try:
        async with _slots:
            started = time.monotonic()
            png = await asyncio.wait_for(_screenshot(payload), RENDER_TIMEOUT_S)
    except Exception as e:
        logger.warning("chart image: render failed for %s: %s", chart_type, str(e)[:300] or type(e).__name__)
        return None
    if png is None:
        logger.info("chart image: no still image for %s", chart_type)
        return None
    logger.info("chart image: %s drawn in %.1fs (%d KB)", chart_type, time.monotonic() - started, len(png) // 1024)
    fd, path = tempfile.mkstemp(suffix=".png", prefix="chart_")
    with os.fdopen(fd, "wb") as f:
        f.write(png)
    return path
