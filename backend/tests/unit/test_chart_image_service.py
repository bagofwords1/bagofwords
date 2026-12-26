"""Chart images are drawn in a real headless browser from the shipped bundle."""
import asyncio
import os

import pytest

from app.services import chart_image_service as svc

ROWS = {"rows": [{"region": "North", "sales": 12}, {"region": "South", "sales": 7}]}


def _dm(chart_type):
    return {"type": chart_type, "series": [{"name": "Sales", "key": "region", "value": "sales"}]}


def _require_browser():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            path = os.environ.get("BOW_CHROMIUM_EXECUTABLE") or p.chromium.executable_path
    except Exception:
        pytest.skip("Playwright is not installed")
    if not os.path.exists(path):
        pytest.skip("Chromium is not installed")
    try:
        svc.get_chart_image_scripts()
    except FileNotFoundError:
        pytest.skip("Vendored libraries are not downloaded")


async def _render(chart_type, data=ROWS, title="Sales"):
    return await svc.render_chart_image(title=title, view=None, data_model=_dm(chart_type), data=data, locale="en")


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["Sales by region", "</script><b>מכירות</b>"])
async def test_a_chart_becomes_a_png(title):
    from PIL import Image

    await asyncio.to_thread(_require_browser)
    path = await _render("bar_chart", title=title)
    try:
        with Image.open(path) as image:
            assert image.format == "PNG" and image.width == 1300
            # Something is drawn: not one flat colour.
            assert len(image.convert("RGB").getcolors(1 << 24)) > 10
    finally:
        os.remove(path)


@pytest.mark.asyncio
async def test_no_image_without_rows_or_a_browser(monkeypatch):
    assert await _render("bar_chart", data={"rows": []}) is None
    assert await _render("bar_chart", data=None) is None
    monkeypatch.setenv("BOW_CHROMIUM_EXECUTABLE", "/nonexistent/chromium")
    assert await _render("bar_chart") is None
