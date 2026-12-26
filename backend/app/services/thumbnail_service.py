"""Service for generating and managing artifact thumbnails."""

import asyncio
import contextlib
import json
import logging
from pathlib import Path
from typing import Optional

from app.services.artifact_brand import logo_data_uri
from app.services.artifact_libs import get_inline_scripts, get_ui_script
from app.services.artifact_payload import ordered_visualizations, row_count_fields

logger = logging.getLogger(__name__)


class ThumbnailService:
    """Service for generating thumbnail screenshots of artifacts using Playwright."""

    THUMBNAIL_WIDTH = 400
    THUMBNAIL_HEIGHT = 300
    UPLOADS_DIR = Path(__file__).parent.parent.parent / "uploads" / "thumbnails"

    def __init__(self):
        self.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    async def generate_thumbnail(
        self,
        artifact_id: str,
        html_content: str,
        mode: str = "page",
    ) -> Optional[str]:
        """Generate a thumbnail screenshot for an artifact.

        Args:
            artifact_id: The artifact ID (used for filename)
            html_content: Complete HTML to render
            mode: 'page' or 'slides'

        Returns:
            Relative path to thumbnail file (e.g. "thumbnails/{id}.png"), or None on failure
        """
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            logger.warning("Playwright not installed, skipping thumbnail generation")
            return None

        thumbnail_path = self.UPLOADS_DIR / f"{artifact_id}.png"

        try:
            import os
            from app.core.render_guard import RenderEgressProxy, RendererPolicy, guard_page_requests

            # Model-authored page code runs here on the server: same guard as
            # the PDF export — the page is set_content()'d with every library
            # inlined, so nothing but RENDER_ASSET_HOSTS is reachable.
            policy = RendererPolicy()
            async with RenderEgressProxy(policy.decide, label="thumbnail render") as egress, async_playwright() as p:
                # Optional executable override — same contract as the artifact
                # render validation (BOW_CHROMIUM_EXECUTABLE).
                _exe = os.environ.get("BOW_CHROMIUM_EXECUTABLE") or None
                browser = await p.chromium.launch(headless=True, executable_path=_exe, **egress.launch_kwargs())
                page = await browser.new_page(viewport={"width": 1280, "height": 720})
                await guard_page_requests(page, policy.allows_url, allows_image=policy.allows_image, label="thumbnail render")

                await page.set_content(html_content, wait_until="networkidle")

                # Wait for React to mount content and loading spinners to disappear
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
                    pass  # Timeout is acceptable for thumbnails

                # Wait for ECharts animations to complete
                await asyncio.sleep(2)

                # Take screenshot
                screenshot_bytes = await page.screenshot(
                    type="png",
                    clip={"x": 0, "y": 0, "width": 1280, "height": 720},
                )

                await browser.close()

            # Save and resize using PIL
            try:
                from PIL import Image
                import io

                # Load screenshot
                img = Image.open(io.BytesIO(screenshot_bytes))

                # Resize to thumbnail dimensions while maintaining aspect ratio
                img.thumbnail((self.THUMBNAIL_WIDTH, self.THUMBNAIL_HEIGHT), Image.Resampling.LANCZOS)

                # Save thumbnail
                img.save(thumbnail_path, "PNG", optimize=True)

            except ImportError:
                # Fallback: save raw screenshot if PIL not available
                logger.warning("PIL not installed, saving full-size screenshot")
                thumbnail_path.write_bytes(screenshot_bytes)

            from app.services import storage
            await storage.apersist(thumbnail_path, "image/png")
            return f"thumbnails/{artifact_id}.png"

        except Exception as e:
            logger.exception(f"Failed to generate thumbnail for artifact {artifact_id}: {e}")
            return None

    def get_thumbnail_path(self, artifact_id: str) -> Optional[Path]:
        """Get the filesystem path to an existing thumbnail.

        Returns:
            Full filesystem path to the thumbnail, or None if it doesn't exist
        """
        from app.services import storage
        path = self.UPLOADS_DIR / f"{artifact_id}.png"
        if storage.ensure_local(path):
            return path
        return None

    def delete_thumbnail(self, artifact_id: str) -> bool:
        """Delete a thumbnail file.

        Returns:
            True if deleted, False if not found
        """
        from app.services import storage
        path = self.UPLOADS_DIR / f"{artifact_id}.png"
        storage.discard(path)
        if path.exists():
            path.unlink()
            return True
        return False

    async def clear_for_report(self, report_id: str) -> int:
        """Drop thumbnails for every artifact of a report.

        Strict-mode shared dashboards (viewer-identity on a user-scoped
        connection) must not have a thumbnail at all: it renders the creator
        snapshot and the /thumbnails route is unauthenticated. We null the
        artifacts' thumbnail_path (so no thumbnail_url is ever served) and
        delete the PNGs. Regeneration stays skipped by regenerate_for_report.

        Returns the number of artifacts cleared.
        """
        from app.dependencies import async_session_maker
        from app.models.artifact import ArtifactVersion
        from sqlalchemy import select, update

        cleared = 0
        async with async_session_maker() as db:
            rows = (await db.execute(
                select(ArtifactVersion.id).where(
                    ArtifactVersion.report_id == str(report_id),
                    ArtifactVersion.thumbnail_path.is_not(None),
                )
            )).all()
            for (artifact_id,) in rows:
                try:
                    self.delete_thumbnail(str(artifact_id))
                except Exception:
                    logger.warning("Failed to delete thumbnail file for %s", artifact_id, exc_info=True)
                cleared += 1
            if cleared:
                await db.execute(
                    update(ArtifactVersion)
                    .where(ArtifactVersion.report_id == str(report_id))
                    .values(thumbnail_path=None)
                )
                await db.commit()
        return cleared

    def copy_thumbnail(self, source_artifact_id: str, target_artifact_id: str) -> Optional[str]:
        """Copy a thumbnail from one artifact to another.

        Returns:
            Relative path to the new thumbnail, or None if the source doesn't
            exist or could not be copied. A thumbnail is only a card's
            picture: a failed copy (a full disk, a volume that refuses it,
            object storage refusing the upload) is logged and never fails
            what is being copied (a publish, an edit, a fork).
        """
        import shutil

        from app.services import storage
        from app.services.storage import StorageError

        source_path = self.UPLOADS_DIR / f"{source_artifact_id}.png"
        target_path = self.UPLOADS_DIR / f"{target_artifact_id}.png"
        try:
            if not storage.ensure_local(source_path):
                return None
            # Content only: copying the mode and times too (copy2) fails on
            # volumes that refuse chmod/utime, though writing works.
            shutil.copyfile(source_path, target_path)
            storage.persist(target_path, "image/png")
        except (OSError, StorageError):
            logger.warning("Thumbnail %s not copied to %s", source_artifact_id, target_artifact_id, exc_info=True)
            with contextlib.suppress(OSError):
                target_path.unlink(missing_ok=True)
            return None
        return f"thumbnails/{target_artifact_id}.png"

    async def regenerate_for_report(self, report_id: str) -> Optional[str]:
        """Regenerate thumbnail for the latest artifact of a report.

        Loads the artifact, visualization data, and rebuilds the HTML for screenshot.
        Runs in background with its own database session.

        Returns:
            Relative path to the new thumbnail, or None on failure
        """
        try:
            from app.dependencies import async_session_maker
            from app.models.artifact import Artifact, ArtifactVersion
            from app.models.report import Report
            from app.models.visualization import Visualization
            from app.models.query import Query
            from app.models.step import Step
            from sqlalchemy import select, update
            from sqlalchemy.orm import selectinload

            async with async_session_maker() as db:
                # The thumbnail renders the shared Step.data snapshot with no
                # user in scope. In viewer-identity mode on user-scoped
                # connections that snapshot is credential-differentiated creator
                # data (and the thumbnail is served unauthenticated) — skip it.
                from app.services.viewer_data_policy import report_snapshot_withheld
                if await report_snapshot_withheld(db, str(report_id)):
                    logger.info(
                        "Skipping thumbnail for report %s: snapshot withheld "
                        "(viewer-identity mode on user-scoped connections)", report_id,
                    )
                    return None

                # Get the latest artifact for this report
                stmt = (
                    select(ArtifactVersion)
                    # Mode lives on the parent Artifact — explicit join.
                    .join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
                    .where(
                        ArtifactVersion.report_id == report_id,
                        ArtifactVersion.deleted_at.is_(None),
                        # Report thumbnails render the dashboard, not docs
                        Artifact.mode.in_(("page", "slides")),
                    )
                    .order_by(ArtifactVersion.created_at.desc())
                    .limit(1)
                )
                result = await db.execute(stmt)
                artifact = result.scalar_one_or_none()

                if not artifact or not artifact.content:
                    logger.warning(f"No artifact found for report {report_id}")
                    return None

                # Get report info
                report = await db.get(Report, report_id)
                if not report:
                    return None

                # Get visualization data for this report
                viz_stmt = (
                    select(Visualization)
                    .options(selectinload(Visualization.query))
                    .where(Visualization.report_id == report_id, Visualization.deleted_at.is_(None))
                )
                viz_result = await db.execute(viz_stmt)
                visualizations = viz_result.scalars().all()

                # Build visualization data array
                viz_data = []
                for viz in visualizations:
                    if not viz.query_id:
                        continue
                    query = await db.get(Query, viz.query_id)
                    if not query:
                        continue

                    # Get the default step for this query
                    step = None
                    if query.default_step_id:
                        step = await db.get(Step, query.default_step_id)
                    if not step:
                        step_result = await db.execute(
                            select(Step).where(Step.query_id == query.id).order_by(Step.created_at.desc()).limit(1)
                        )
                        step = step_result.scalar_one_or_none()

                    viz_data.append({
                        "id": str(viz.id),
                        "title": viz.title or query.title or "Untitled",
                        "view": viz.view or {},
                        "rows": step.data.get("rows", []) if step and step.data else [],
                        "columns": step.data.get("columns", []) if step and step.data else [],
                        **row_count_fields(step.data if step else None),
                        "dataModel": step.data_model or {} if step else {},
                    })

                # Build the HTML
                artifact_code = artifact.content.get("code", "")
                html_content = self._build_thumbnail_html(
                    report_id=str(report.id),
                    report_title=report.title,
                    report_theme=report.theme_name,
                    artifact_code=artifact_code,
                    visualizations=ordered_visualizations(artifact, viz_data),
                    mode=artifact.mode or "page",
                    runtime_version=int((artifact.content or {}).get("runtime_version") or 0),
                    ui_version=(artifact.content or {}).get("ui_version"),
                    org_logo=await logo_data_uri(db, artifact_code),
                )

                # Delete old thumbnail if exists
                self.delete_thumbnail(str(artifact.id))

                # Generate new thumbnail
                thumbnail_path = await self.generate_thumbnail(
                    artifact_id=str(artifact.id),
                    html_content=html_content,
                    mode=artifact.mode or "page",
                )

                if thumbnail_path:
                    # Update artifact with new thumbnail path
                    stmt = update(ArtifactVersion).where(ArtifactVersion.id == artifact.id).values(thumbnail_path=thumbnail_path)
                    await db.execute(stmt)
                    await db.commit()

                return thumbnail_path

        except Exception as e:
            logger.exception(f"Failed to regenerate thumbnail for report {report_id}: {e}")
            return None

    async def regenerate_for_release(self, release_id: str) -> Optional[str]:
        """A published dashboard's thumbnail drawn from its release (phase 5):
        the release's content over its copies' rows, saved as
        thumbnails/release-{id}.png. None of it when a reader may not get
        those rows, or when they are monitoring data (the image is served
        without a user): the copied thumbnail is removed too. A deck keeps the thumbnail it was
        published with (frozen). Runs in the background with its own session.
        """
        try:
            from app.dependencies import async_session_maker
            from app.models.artifact import Artifact
            from app.models.artifact_release import ArtifactRelease
            from app.models.query import Query
            from app.models.step import Step
            from app.models.visualization import Visualization
            from app.services.dashboard_data import any_copy_tainted, release_snapshot_withheld
            from sqlalchemy import select, update

            async with async_session_maker() as db:
                release = await db.get(ArtifactRelease, str(release_id))
                if release is None or release.status != "ready":
                    return None
                artifact = await db.get(Artifact, str(release.artifact_id))
                if artifact is None or artifact.mode == "doc":
                    return None
                stem = f"release-{release.id}"
                # First, for a deck too (its picture is its first slide): no
                # picture of rows a reader may not get -- it is served
                # without a user.
                if (release.bow_source_access
                        or await release_snapshot_withheld(db, artifact, release)
                        or await any_copy_tainted(db, release)):
                    self.delete_thumbnail(stem)
                    await db.execute(update(ArtifactRelease).where(ArtifactRelease.id == str(release.id))
                                     .values(thumbnail_path=None))
                    await db.commit()
                    return None
                if artifact.mode != "page":
                    return None  # a deck keeps the picture it was published with (frozen)
                content = release.content or {}
                rows = (await db.execute(
                    select(Visualization, Query, Step)
                    .join(Query, Query.id == Visualization.query_id)
                    .outerjoin(Step, Step.id == Query.default_step_id)
                    .where(Visualization.artifact_release_id == str(release.id),
                           Visualization.deleted_at.is_(None))
                )).all()
                viz_data = [{
                    "id": str(viz.id),
                    "title": viz.title or query.title or "Untitled",
                    "view": viz.view or {},
                    "rows": (step.data or {}).get("rows", []) if step is not None else [],
                    "columns": (step.data or {}).get("columns", []) if step is not None else [],
                    **row_count_fields(step.data if step is not None else None),
                    "dataModel": (step.data_model or {}) if step is not None else {},
                } for viz, query, step in rows]
                html_content = self._build_thumbnail_html(
                    report_id=str(artifact.id),
                    report_title=artifact.title,
                    report_theme=release.theme_name,
                    artifact_code=content.get("code", ""),
                    visualizations=ordered_visualizations(release, viz_data),
                    mode="page",
                    runtime_version=int(content.get("runtime_version") or 0),
                    ui_version=content.get("ui_version"),
                    org_logo=await logo_data_uri(db, content.get("code", "")),
                )
                self.delete_thumbnail(stem)
                thumbnail_path = await self.generate_thumbnail(artifact_id=stem, html_content=html_content,
                                                               mode="page")
                stored = await db.execute(update(ArtifactRelease).where(
                    ArtifactRelease.id == str(release.id), ArtifactRelease.status == "ready",
                ).values(thumbnail_path=thumbnail_path))
                await db.commit()
                if stored.rowcount != 1:
                    # Replaced and deleted while drawing: its file goes too.
                    self.delete_thumbnail(stem)
                    return None
                return thumbnail_path
        except Exception as e:
            logger.exception(f"Failed to regenerate thumbnail for release {release_id}: {e}")
            return None

    def _build_thumbnail_html(
        self,
        report_id: str,
        report_title: Optional[str],
        report_theme: Optional[str],
        artifact_code: str,
        visualizations: list,
        mode: str = "page",
        runtime_version: int = 0,
        ui_version: int | None = None,
        org_logo: Optional[str] = None,
    ) -> str:
        """Build HTML for thumbnail screenshot."""
        artifact_data = {
            # The organization's logo as a data URI, for a page that carries
            # its branding: this render has no network to fetch it with.
            **({"org": {"logo": org_logo}} if org_logo else {}),
            "report": {
                "id": report_id,
                "title": report_title,
                "theme": report_theme,
            },
            "visualizations": visualizations,
            # Thumbnails are shared assets — always render anonymously so no
            # viewer's identity gets baked into an image other users see.
            "current_user": None,
            "runtime": {"version": runtime_version or 0, **({"ui_version": ui_version} if ui_version is not None else {})},
        }
        data_json = json.dumps(artifact_data, default=str)

        slides_scripts = get_inline_scripts(mode="slides")
        page_scripts = get_inline_scripts(mode="page") + get_ui_script(artifact_data.get("runtime"))

        if mode == "slides":
            return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  {slides_scripts}
</head>
<body class="bg-slate-900">
  <script>window.ARTIFACT_DATA = {data_json};</script>
  {artifact_code}
</body>
</html>"""

        # Dashboard mode
        return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <script>window.ARTIFACT_DATA = {data_json};</script>
  {page_scripts}
  <style>html, body, #root {{ height: 100%; margin: 0; padding: 0; }}</style>
</head>
<body>
  <div id="root"></div>
  <script>
    window.ARTIFACT_DATA = {data_json};
    window.useArtifactData = function() {{ return window.ARTIFACT_DATA; }};
    window.__ARTIFACT_RENDER_COMPLETE__ = false;
  </script>
  {artifact_code}
  <script>
    (function detectRenderComplete() {{
      var startTime = Date.now();
      var MAX_WAIT = 15000;
      function check() {{
        if (Date.now() - startTime > MAX_WAIT) {{
          window.__ARTIFACT_RENDER_COMPLETE__ = true;
          return;
        }}
        var root = document.getElementById('root');
        if (!root || root.children.length === 0) {{
          setTimeout(check, 200);
          return;
        }}
        var spinners = root.querySelectorAll('svg animateTransform');
        for (var i = 0; i < spinners.length; i++) {{
          var svg = spinners[i].closest('svg');
          if (svg && svg.offsetWidth > 0 && svg.offsetHeight > 0) {{
            setTimeout(check, 200);
            return;
          }}
        }}
        var hasCharts = root.querySelectorAll('canvas').length > 0;
        setTimeout(function() {{
          window.__ARTIFACT_RENDER_COMPLETE__ = true;
        }}, hasCharts ? 1500 : 300);
      }}
      setTimeout(check, 200);
    }})();
  </script>
</body>
</html>"""
