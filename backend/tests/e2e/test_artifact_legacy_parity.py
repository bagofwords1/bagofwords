"""Persisted legacy edit matrix. BOW_PARITY_DIR enables the full browser replay."""

import asyncio
import gzip
import json
import os
from pathlib import Path

import pytest

from app.dependencies import async_session_maker
from app.models.artifact import ArtifactVersion
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.visualization import Visualization
from app.services.artifact_payload import collect_artifact_payload
from app.services.html_export_service import build_standalone_html
from tests.e2e.test_create_artifact_replaces import _make_report, _seed_viz
from tests.e2e.test_edit_artifact_chart_viz import _edit
from tests.evals.artifact_ui.legacy import EDITS, VIEWS, fixture
from tests.fixtures.artifact import seed_artifact

OUT = os.getenv("BOW_PARITY_DIR")


async def seed(report_id):
    # Reverse creation order so a report-order lookup would swap the two measures.
    return [await _seed_viz(report_id), await _seed_viz(report_id)][::-1]


async def save(report_id, ids, page):
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        for vid, rows in zip(ids, [page.rows, [{"goal": page.goal}]], strict=True):
            viz = await db.get(Visualization, vid)
            query = await db.get(Query, viz.query_id)
            step = await db.get(Step, query.default_step_id)
            step.data = {"rows": rows, "columns": [{"field": k, "headerName": k} for k in rows[0]]}
        original = await seed_artifact(
            db,
            report_id=report_id,
            user_id=report.user_id,
            organization_id=report.organization_id,
            content={"code": page.source, "visualization_ids": ids, **page.runtime},
        )
        await db.commit()
        return str(original.id)


@pytest.mark.parametrize("index", range(len(EDITS) * len(VIEWS)) if OUT else [0, 8, 39])
def test_edit_existing_preserves_bindings_and_version(
    index,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
    monkeypatch,
):
    from tests.e2e.test_html_export_offline import BROWSER_AVAILABLE

    if not BROWSER_AVAILABLE:
        if OUT:
            pytest.fail("Full parity requires Chromium and vendored assets")
        pytest.skip("Requires Chromium and vendored assets")
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "1")
    report, _, _ = _make_report(create_report, create_user, login_user, whoami, "Synthetic periods")
    rid = report["id"]
    ids = asyncio.run(seed(rid))
    page = fixture(index, ids)
    original = asyncio.run(save(rid, ids, page))
    result = _edit(rid, original, page.find, page.replace)
    assert result["output"].get("success"), result["observation"]
    assert result["output"]["render_checked"]

    async def check():
        async with async_session_maker() as db:
            old = await db.get(ArtifactVersion, original)
            new = await db.get(ArtifactVersion, result["output"]["artifact_id"])
            assert old.content["code"] == page.source
            assert old.artifact_id == new.artifact_id and new.version > old.version
            assert new.content["visualization_ids"] == ids
            for key in ("ui_version", "runtime_version"):
                assert (key in new.content, new.content.get(key)) == (key in old.content, old.content.get(key))
            expected = page.source.replace(page.find, page.replace)
            for i, vid in enumerate(ids):
                for var in ("viz", "data.visualizations"):
                    expected = expected.replace(f"{var}[{i}]", f'vizById("{vid}")')
            assert new.content["code"] == expected
            data = await collect_artifact_payload(db, new)
            assert [v["rows"] for v in data["visualizations"]] == [page.rows, [{"goal": page.goal}]]
            if OUT:
                folder = Path(OUT)
                folder.mkdir(parents=True, exist_ok=True)
                html = await build_standalone_html(db, new)
                (folder / f"{index}.html.gz").write_bytes(gzip.compress(html.encode(), compresslevel=1))
                (folder / f"{index}.json").write_text(
                    json.dumps(
                        {
                            "before": page.source,
                            "after": new.content["code"],
                            "data": data,
                            "view": index // len(EDITS),
                            "edit": index % len(EDITS),
                        }
                    )
                )

    asyncio.run(check())


def test_existing_thumbnail_keeps_the_same_data_after_nonvisual_edit(
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
    monkeypatch,
    tmp_path,
):
    """Both renders must use the saved order, even before migration to vizById."""
    from PIL import Image, ImageChops

    from app.services.thumbnail_service import ThumbnailService
    from tests.e2e.dashboards.dashboard_setup import _publish
    from tests.e2e.test_html_export_offline import BROWSER_AVAILABLE

    if not BROWSER_AVAILABLE:
        pytest.skip("Requires Chromium and vendored assets")
    monkeypatch.setattr(ThumbnailService, "UPLOADS_DIR", tmp_path)
    service = ThumbnailService()
    report, _, _ = _make_report(create_report, create_user, login_user, whoami, "Ordered snapshot")
    rid = report["id"]
    ids = asyncio.run(seed(rid))
    original = asyncio.run(save(rid, ids, fixture(40, ids)))

    def thumbnail():
        result = asyncio.run(service.regenerate_for_report(rid))
        assert result
        with Image.open(tmp_path / Path(result).name) as img:
            return img.convert("RGB")

    async def publish_snapshot():
        async with async_session_maker() as db:
            version = await db.get(ArtifactVersion, original)
            aid = str(version.artifact_id)
        return await _publish(aid, status="ready")

    release = asyncio.run(publish_snapshot())
    before = thumbnail()
    result = _edit(rid, original, "<main ", '<main data-review="done" ')
    assert result["output"].get("success"), result["observation"]
    after = thumbnail()
    if OUT:
        Path(OUT).mkdir(parents=True, exist_ok=True)
        before.save(Path(OUT) / "thumbnail-original.png")
        after.save(Path(OUT) / "thumbnail-edited.png")
    assert after.getextrema()[0][0] < after.getextrema()[0][1], "blank thumbnail"
    assert not ImageChops.difference(before, after).getbbox()
    # The live copy still has the original positional code and release-local IDs.
    published = asyncio.run(service.regenerate_for_release(release))
    assert published
    with Image.open(tmp_path / Path(published).name) as image:
        assert not ImageChops.difference(image.convert("RGB"), after).getbbox()
