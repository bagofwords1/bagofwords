import asyncio
import base64
import json
import logging
import time
from collections import Counter
from pathlib import Path
from typing import AsyncIterator, Dict, Any, Type, List, Optional

import aiofiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.ai.tools.artifact_verification import with_automatic_artifact_check
from app.services.artifact_payload import partial_data_used, partial_data_warning, row_count_fields
from app.ai.tools.base import Tool

logger = logging.getLogger(__name__)


from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import (
    ToolEvent,
    ToolStartEvent,
    ToolProgressEvent,
    ToolEndEvent,
)
from app.ai.tools.schemas.create_artifact import CreateArtifactInput, CreateArtifactOutput
from app.ai.llm import LLM
from app.ai.llm.types import ImageInput, Message, TextDeltaEvent
from app.models.artifact import Artifact, ArtifactVersion
from app.services.artifact_service import finish_version, new_artifact, new_version
from app.models.visualization import Visualization
from app.dependencies import async_session_maker
from app.services.thumbnail_service import ThumbnailService
from app.services.artifact_ui import artifact_runtime, new_pages_use_ui, page_versions
from app.services.artifact_libs import get_inline_scripts, get_ui_script
from app.ai.code_execution.pptx_executor import PptxCodeExecutor, PptxPreviewService
from sqlalchemy import desc
from app.ai.tools.implementations._sandbox_context import (
    SANDBOX_RUNTIME_PROMPT,
    ANON_PREVIEW_NOTE,
    STATIC_PREVIEW_NOTE,
    ARTIFACT_RUNTIME_VERSION,
    build_identity_context,
)
from app.ai.tools.implementations._artifact_images import load_image_bytes
from app.ai.prompt_language import build_language_directive


class CreateArtifactTool(Tool):
    """Tool for generating React-based artifact code for dashboards.

    This tool generates standalone React/JSX code that renders visualizations
    using ECharts, styled with Tailwind CSS, and transpiled in-browser via Babel.

    The generated code runs in a sandboxed iframe and receives visualization
    data via window.ARTIFACT_DATA.
    """

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="create_artifact",
            description=(
                "Create or fully rebuild artifacts (dashboards, pages, slide presentations) from visualizations. "
                "Use for: new dashboards, full redesigns, large layout changes, or when edit_artifact cannot handle the scope. "
                "Modes: 'page' for interactive dashboards with KPI cards, charts, and responsive grids; "
                "'slides' for presentation decks (exportable to PPTX). "
                "For analytical data use visualization_ids from previous create_data tool results; resource-backed and static pages may omit them. "
                "shown as 'viz_id: <uuid>' in the conversation history. For 'slides' mode they are optional: "
                "a deck may include title, agenda and narrative slides that carry no chart. "
                "Do NOT ask the user for URLs or IDs - extract them from the conversation context. "
                "Only visualizations with successful step status are included."
            ),
            category="action",
            version="1.0.0",
            input_schema=CreateArtifactInput.model_json_schema(),
            output_schema=CreateArtifactOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=120,
            idempotent=False,
            required_permissions=[],
            is_active=True,
            tags=["artifact",  "dashboard", "slides"],
            allowed_modes=["chat", "training"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return CreateArtifactInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return CreateArtifactOutput

    # Path to the sandbox HTML file (relative to project root)
    # __file__ -> implementations -> tools -> ai -> app -> backend -> project_root
    SANDBOX_HTML_PATH = Path(__file__).parent.parent.parent.parent.parent.parent / "frontend" / "public" / "artifact-sandbox.html"

    async def _take_preview_screenshot(
        self,
        html_content: str,
    ) -> tuple[Optional[str], list[str]]:
        """Take a quick screenshot for planner reflection and capture JS errors.

        Returns (base64-encoded PNG string or None, list of JS error messages).
        """
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            logger.error(
                "Artifact render check unavailable — dashboards are being saved WITHOUT a render "
                "check until this is fixed: Playwright is not installed."
            )
            return None, []

        # Each channel has its own cap, so many chart warnings can never
        # crowd a thrown error out. Charts come before console errors: repair
        # prompts read the first few. One chart error per warning box on
        # screen (read from the DOM after the render); the console warnings,
        # which a remount or StrictMode repeats, only stand in when the page
        # couldn't be read.
        thrown: list[str] = []
        console_errors: list[str] = []
        chart_warnings: list[str] = []
        chart_boxes: list = [None]

        def _collected() -> list[str]:
            charts = chart_warnings if chart_boxes[0] is None else chart_boxes[0]
            return thrown + charts + console_errors

        try:
            import tempfile, os
            from app.core.render_guard import RenderEgressProxy, RendererPolicy, guard_page_requests

            # Model-authored code runs here on the server: the same egress
            # guard as PDF export / thumbnails (only the temp file itself and
            # RENDER_ASSET_HOSTS load).
            policy = RendererPolicy()
            page_url: dict = {}
            async with RenderEgressProxy(policy.decide, label="artifact preview") as egress, async_playwright() as p:
                # Optional executable override for deployments where the
                # Playwright-managed browser download is unavailable but a
                # compatible Chromium exists on disk.
                _exe = os.environ.get("BOW_CHROMIUM_EXECUTABLE") or None
                browser = await p.chromium.launch(headless=True, executable_path=_exe, **egress.launch_kwargs())
                page = await browser.new_page(viewport={"width": 1280, "height": 900})
                await guard_page_requests(
                    page, lambda u: u == page_url.get("url") or policy.allows_url(u),
                    allows_image=policy.allows_image, label="artifact preview"
                )

                # Capture JS errors during render. Both channels matter:
                # pageerror catches thrown/uncaught exceptions (incl. Babel
                # transform errors), console 'error' catches failures that
                # libraries report without throwing (React render errors).
                # A chart that can't draw from its props only warns (kept as
                # the fallback for the warning boxes read below); its message
                # is kept as-is, so it is fatal and drives repair.
                from app.ai.tools.implementations._artifact_refs import CHART_ERROR_PREFIX, is_chart_error

                def _on_pageerror(err):
                    if len(thrown) < 10:
                        thrown.append(str(err))

                def _on_console(msg):
                    try:
                        text = msg.text or ""
                        if msg.type == "error":
                            # Skip noise that isn't a code defect
                            if len(console_errors) >= 10 or "favicon" in text.lower():
                                return
                            entry = f"[console.error] {text}"
                            if not any(text in e for e in thrown + console_errors):
                                console_errors.append(entry)
                        elif is_chart_error(msg.type, text) and len(chart_warnings) < 20:
                            chart_warnings.append(text)
                    except Exception:
                        pass

                page.on("pageerror", _on_pageerror)
                page.on("console", _on_console)

                # Write HTML to a temp file and navigate via file:// URL.
                # This allows vendored scripts (e.g. Tailwind runtime) that use
                # document.write() to work correctly — document.write fails on
                # about:blank pages used by set_content().
                tmp = tempfile.NamedTemporaryFile(suffix=".html", delete=False, mode="w", encoding="utf-8")
                try:
                    tmp.write(html_content)
                    tmp.close()
                    page_url["url"] = f"file://{tmp.name}"
                    await page.goto(page_url["url"], wait_until="networkidle")

                    # Wait for React to mount and charts to render (short timeout).
                    # A page whose JS thread is blocked (a busy loop) can keep
                    # Playwright's own timeout from firing, so each step on the
                    # page also gets a hard bound a little above its own.
                    try:
                        await asyncio.wait_for(page.wait_for_function(
                            "window.__ARTIFACT_RENDER_COMPLETE__ === true",
                            timeout=8000,
                        ), timeout=10)
                    except Exception:
                        pass  # Take screenshot anyway — partial render is still useful

                    await asyncio.sleep(0.3)
                    # One query of the DOM: it answers at once unless the
                    # page's JS thread is blocked (a busy loop), which no wait
                    # cures. 2 s, a quarter of the readiness wait above, so a
                    # hung page falls back to the console warnings it logged.
                    try:
                        boxes, layout = await asyncio.wait_for(page.evaluate("""() => {
                          const boxes = Array.from(document.querySelectorAll('[data-bow-chart-warning]'),
                            e => [e.getAttribute('data-bow-chart-warning'), e.getAttribute('data-bow-chart-viz')]);
                          const notes = [];
                          if (window.ARTIFACT_DATA?.runtime?.ui_version === 1) {
                            if (typeof window.UI?.layoutNotes === 'function') notes.push(...window.UI.layoutNotes());
                            const any = (sel, test) => Array.from(document.querySelectorAll(sel))
                              .some(e => e.getClientRects().length && test(e));
                            if (document.documentElement.scrollWidth > innerWidth + 1) notes.push('page');
                            if (any('.bui-value', e => e.scrollWidth > e.clientWidth + 1 ||
                                e.scrollHeight > e.clientHeight + 1)) notes.push('metric');
                            if (any('[data-bow-chart] canvas', e => !e.clientWidth || !e.clientHeight)) notes.push('plot');
                          }
                          return [boxes, notes];
                        }"""), timeout=2)
                        hints = {
                            "matrix": "The matrix scrolls inside a narrow column. Give it a full row.",
                            "space": "A tall panel has little content. Shorten it or let the plot fill the panel.",
                            "goal": "Progress requires numeric value and target. Format with the format prop.",
                            "contrast": "Some text has low contrast against its background. Check text and surface colors.",
                            "hierarchy": "Many metrics have equal emphasis. Consider grouping them around the key answer.",
                            "page": "Page overflows horizontally. Stack narrow columns or scroll the table locally.",
                            "metric": "A metric exceeds its box. Widen it or shorten the displayed number.",
                            "plot": "A visible chart has zero area. Give its container a height and width.",
                        }
                        console_errors.extend("[ui-layout] " + hints[key] for key in hints if key in layout)
                        # Same form as the console warning: "[viz <id>]" keeps two
                        # vizzes with one title apart.
                        chart_boxes[0] = [CHART_ERROR_PREFIX + str(m) + (f" [viz {v}]" if v else "")
                                          for m, v in boxes if m][:20]
                    except Exception as e:
                        logger.warning(f"Reading the chart warning boxes failed; using console warnings: {e!r}")
                    screenshot_bytes = await asyncio.wait_for(
                        page.screenshot(type="png", full_page=False, timeout=30000), timeout=35)
                    await browser.close()
                    return base64.b64encode(screenshot_bytes).decode("utf-8"), _collected()
                finally:
                    os.unlink(tmp.name)
        except Exception as e:
            # Callers save the artifact anyway and report it as not
            # render-checked (RENDER_UNCHECKED_NOTE); this line is what an
            # operator finds when asking why broken dashboards get saved.
            logger.error(
                "Artifact render check unavailable — dashboards are being saved WITHOUT a render "
                f"check until this is fixed (set BOW_CHROMIUM_EXECUTABLE to a working Chromium): {e}"
            )
            return None, _collected()

    async def _generate_thumbnail_background(
        self,
        artifact_id: str,
        html_content: str,
        mode: str = "page",
    ) -> None:
        """Generate thumbnail in background and update artifact.

        Runs independently with its own database session.
        """
        try:
            thumbnail_service = ThumbnailService()
            thumbnail_path = await thumbnail_service.generate_thumbnail(
                artifact_id=artifact_id,
                html_content=html_content,
                mode=mode,
            )
            if thumbnail_path:
                # Use a fresh database session for the background update
                async with async_session_maker() as db:
                    from sqlalchemy import update
                    from app.models.artifact import ArtifactVersion
                    stmt = update(ArtifactVersion).where(ArtifactVersion.id == artifact_id).values(thumbnail_path=thumbnail_path)
                    await db.execute(stmt)
                    await db.commit()
        except Exception as e:
            logger.warning(f"Failed to generate thumbnail for artifact {artifact_id}: {e}")

    async def _load_completion_images(
        self,
        db: Any,
        head_completion_id: Optional[str],
    ) -> List[ImageInput]:
        """Load images attached to the head completion as ImageInput objects.

        Args:
            db: Database session
            head_completion_id: The completion ID to load images for

        Returns:
            List of ImageInput objects ready for vision-capable LLM
        """
        if not head_completion_id:
            return []

        images: List[ImageInput] = []
        try:
            # Query files associated with this completion that are images
            # Upload links and Rerun links (prompt.file_ids) alike.
            from app.services.completion_attachments import attached_files_by_completion
            attached = await attached_files_by_completion(db, [str(head_completion_id)], images_only=True)
            image_files = attached.get(str(head_completion_id), [])

            for f in image_files:
                if not f.path:
                    continue
                try:
                    from app.services import storage
                    await storage.aensure_local(f.path)
                    async with aiofiles.open(f.path, 'rb') as file:
                        content = await file.read()
                    images.append(ImageInput(
                        data=base64.b64encode(content).decode('utf-8'),
                        media_type=f.content_type or 'image/png',
                        source_type='base64'
                    ))
                except Exception as e:
                    logger.warning(f"Failed to load image file {f.id}: {e}")

        except Exception as e:
            logger.warning(f"Failed to query completion images: {e}")

        return images

    def _build_thumbnail_html(self, artifact_data: dict, code: str, mode: str = "page") -> str:
        """Build HTML for thumbnail generation in headless browser.

        Args:
            artifact_data: The data to inject as window.ARTIFACT_DATA
            code: The LLM-generated artifact code
            mode: 'page' for React dashboards, 'slides' for pure HTML presentations

        Returns:
            Complete HTML string ready for headless browser rendering
        """
        data_json = json.dumps(artifact_data, default=str).replace("<", "\\u003c")

        # Slides mode: pure HTML + Tailwind (no React/Babel)
        if mode == "slides":
            slides_scripts = get_inline_scripts(mode="slides")
            slides_template = """<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  __SLIDES_SCRIPTS__
  <style>
    html, body { height: 100%; margin: 0; padding: 0; }
    body { font-family: system-ui, -apple-system, sans-serif; }
    .slide { transition: opacity 0.3s ease-in-out; }
  </style>
</head>
<body class="bg-slate-900">
  <script>
    window.ARTIFACT_DATA = __ARTIFACT_DATA_JSON__;
    window.__ARTIFACT_RENDER_COMPLETE__ = false;
    setTimeout(function() {
      window.__ARTIFACT_RENDER_COMPLETE__ = true;
    }, 500);
  </script>

  __LLM_GENERATED_CODE__
</body>
</html>"""
            return slides_template.replace("__SLIDES_SCRIPTS__", slides_scripts).replace("__ARTIFACT_DATA_JSON__", data_json).replace("__LLM_GENERATED_CODE__", code)

        # Page mode: Build self-contained HTML mirroring ArtifactFrame.vue's approach.
        # get_inline_scripts("page") already includes all vendored libs + artifact-globals.js
        # so we only need to inject ARTIFACT_DATA, the LLM code, and render-complete detection.
        page_scripts = get_inline_scripts(mode="page") + get_ui_script(artifact_data.get("runtime"))
        SC = '</' + 'script>'  # Avoid parser issues in this Python string too

        html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <script>window.ARTIFACT_DATA = {data_json};window.__BOW_FIXTURE_MODE__=true;</script>
  {page_scripts}
  <style>
    html, body, #root {{ height: 100%; margin: 0; padding: 0; }}
    body {{ font-family: system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }}
  </style>
</head>
<body>
  <div id="root"></div>

  <script>
    window.ARTIFACT_DATA = {data_json};
    window.__ARTIFACT_RENDER_COMPLETE__ = false;
    window.__BOW_INFO = false;
  {SC}

  <script>
    // Params-runtime safety net for the headless validation render: the real
    // useParams/useParamOptions live in artifact-globals.js and need no host
    // to merely render, but if the loaded globals bundle predates them (stale
    // build output) correct artifact code would phantom-fail with
    // "useParams is not defined" and burn the repair loop. Stubs mirror the
    // no-params shape; they are defined ONLY when the globals didn't.
    if (typeof window.useParams !== 'function') {{
      window.useParams = function() {{
        return {{ declarations: [], values: {{}}, pending: {{}}, loading: false,
                 error: null, setParam: function() {{}}, setParams: function() {{}},
                 apply: function() {{}}, refresh: function() {{}},
                 getOptions: function() {{ return null; }} }};
      }};
    }}
    if (typeof window.useParamOptions !== 'function') {{
      window.useParamOptions = function() {{ return null; }};
    }}
    if (typeof window.useCurrentUser !== 'function') {{
      window.useCurrentUser = function() {{
        var d = window.ARTIFACT_DATA || {{}};
        return d.current_user || null;
      }};
    }}
  {SC}

  {code}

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
        var hasCharts = root.querySelectorAll('canvas').length > 0 ||
                        root.querySelectorAll('[_echarts_instance_]').length > 0;
        setTimeout(function() {{
          window.resizeAllCharts && window.resizeAllCharts();
          window.__ARTIFACT_RENDER_COMPLETE__ = true;
        }}, hasCharts ? 1500 : 300);
      }}
      setTimeout(check, 200);
    }})();
  {SC}
</body>
</html>"""
        return html

    # Maximum in-tool repair LLM calls per artifact operation. Bounded so a
    # stubborn defect can't consume the whole tool timeout — after this the
    # tool returns a structured failure and the planner decides.
    MAX_RENDER_REPAIR_ATTEMPTS = 5

    # Appended to the observation of a page that was saved without a render:
    # the model must not report an unrendered page as working.
    RENDER_UNCHECKED_NOTE = (
        " NOT RENDER-CHECKED: this server could not start its browser, so the code was saved "
        "without being rendered and may fail when opened. Do NOT tell the user it works or "
        "renders correctly. Say it was saved without a render check and ask them to open it "
        "and report any error."
    )

    @staticmethod
    def stored_render_errors(errors: List[str]) -> List[str]:
        """Layout suggestions belong to the current turn, never a later repair."""
        return [e for e in (errors or []) if not e.startswith("[ui-layout] ")]

    @staticmethod
    def fatal_render_errors(errors: List[str]) -> List[str]:
        """Errors that gate completion: thrown/uncaught exceptions, and charts
        that can't draw from their props (`[bow-chart] …`).

        Preview layout notes and `[console.error]` entries are advisory — React dev builds log
        non-fatal warnings through console.error, so they inform repair but
        never fail an otherwise working artifact.
        """
        return [e for e in (errors or []) if not e.startswith(("[console.error]", "[ui-layout] "))]

    @staticmethod
    def chart_render_errors(errors: List[str]) -> List[str]:
        """The render errors of charts that can't draw from their props.

        They drive repair like any fatal error, but a page whose only fatal
        errors they are is still saved, with them as a warning: the rest of
        the page works, and the viewer sees a box where the chart would be.
        """
        from app.ai.tools.implementations._artifact_refs import CHART_ERROR_PREFIX
        return [e for e in (errors or []) if e.startswith(CHART_ERROR_PREFIX)]

    @staticmethod
    def _chart_list(chart_errors: List[str]) -> str:
        from app.ai.tools.implementations._artifact_refs import CHART_ERROR_PREFIX
        return "; ".join(e[len(CHART_ERROR_PREFIX):] if e.startswith(CHART_ERROR_PREFIX) else e for e in chart_errors)

    @classmethod
    def chart_errors_warning(cls, chart_errors: List[str], maybe_old: bool = False) -> str:
        """What the planner reads about a page saved with charts that can't draw."""
        return (f"Saved, but {len(chart_errors)} chart(s) can't draw and show a warning box instead: "
                f"{cls._chart_list(chart_errors)}" + (cls.CHART_BASELINE_MISSING_NOTE if maybe_old else "")
                + " Fix them with edit_artifact.")

    @classmethod
    def known_chart_errors_note(cls, known: List[str]) -> str:
        """The non-blocking note for charts an edit found already broken."""
        return (f"{len(known)} chart(s) were already broken before this edit (not blocking): "
                f"{cls._chart_list(known)} Fix them with edit_artifact when you can.")

    # Said with chart errors that could not be compared with the previous version.
    CHART_BASELINE_MISSING_NOTE = (
        " The previous version could not be rendered to compare, so a chart may have been broken "
        "before this edit too."
    )

    async def _chart_baseline(
        self, artifact_data: Dict[str, Any], previous_code: str,
        previous_render_errors: Optional[List[str]], deadline_monotonic: Optional[float],
    ) -> Optional[Counter]:
        """The chart errors ``previous_code`` renders, as a multiset of
        normalized messages; None when they can't be known.

        Rendered, not read from the stored render_errors: versions saved
        before chart errors were captured have none. Those stored errors are
        the fallback when the previous render fails (no screenshot).
        """
        shot, before = None, []
        remaining = None if deadline_monotonic is None else deadline_monotonic - time.monotonic()
        if remaining is None or remaining > 0:
            try:
                html = self._build_thumbnail_html(artifact_data, previous_code, mode="page")
                render = self._take_preview_screenshot(html)
                shot, before = await (render if remaining is None else asyncio.wait_for(render, remaining))
            except Exception as e:
                logger.warning(f"Rendering the previous version to compare chart errors failed: {e}")
        if shot is not None:
            return Counter(" ".join(e.split()) for e in self.chart_render_errors(before))
        stored = self.chart_render_errors(previous_render_errors or [])
        logger.warning(
            "The previous version could not be rendered to compare chart errors; "
            + ("using its stored render errors." if stored else "every chart error counts as new.")
        )
        return Counter(" ".join(e.split()) for e in stored) if stored else None

    async def _split_known_chart_errors(
        self, errors: List[str], artifact_data: Dict[str, Any], previous_code: Optional[str],
        cache: Dict[str, Any], *, previous_render_errors: Optional[List[str]] = None,
        deadline_monotonic: Optional[float] = None,
    ) -> tuple:
        """(gating, known): ``errors`` split into those that gate and the chart
        errors ``previous_code`` already rendered.

        An edit is judged on the chart errors it adds, like chart_prop_errors:
        a chart the page already got wrong never blocks an unrelated edit,
        while a second chart broken the same way still counts (a multiset).
        The previous code is rendered at most once per ``cache`` (one tool
        call), and only when chart errors are all that could gate.
        ``cache["baseline"] is None`` means no comparison was possible.
        """
        from app.ai.tools.implementations._artifact_refs import CHART_ERROR_PREFIX
        charts = self.chart_render_errors(errors)
        if previous_code is None or not charts or len(charts) != len(self.fatal_render_errors(errors)):
            # Nothing to compare, or a thrown error fails/repairs this anyway.
            return list(errors), []
        if "baseline" not in cache:
            cache["baseline"] = await self._chart_baseline(
                artifact_data, previous_code, previous_render_errors, deadline_monotonic)
        if cache["baseline"] is None:
            return list(errors), []
        left = Counter(cache["baseline"])
        gating: List[str] = []
        known: List[str] = []
        for e in errors:
            key = " ".join(e.split())
            if e.startswith(CHART_ERROR_PREFIX) and left[key] > 0:
                left[key] -= 1
                known.append(e)
            else:
                gating.append(e)
        return gating, known

    @staticmethod
    def params_wiring_errors(code: str, artifact_data: Dict[str, Any], *, previous_code: Optional[str] = None, previous_visualization_ids: Optional[List[str]] = None) -> List[str]:
        """Contract check: declared input params must be WIRED in the code.

        A dashboard whose queries declare input parameters but whose code never
        calls useParams()/setParam renders controls that only mutate local
        state — selecting a value silently never re-runs the data. Returns
        synthetic repair errors (empty when satisfied) that ride the same
        repair loop as render errors. Identity params are exempt: they render
        as a badge, not a control.
        """
        # An ordinary legacy edit must not retrofit requirements introduced
        # after that dashboard was saved. Still reject newly broken wiring.
        version = ((artifact_data or {}).get("runtime") or {}).get("version") or 0
        if previous_code is not None and int(version) < ARTIFACT_RUNTIME_VERSION:
            previous_data = artifact_data
            if previous_visualization_ids is not None:
                previous_data = {**artifact_data, "visualizations": [
                    v for v in artifact_data.get("visualizations", [])
                    if str(v.get("id")) in previous_visualization_ids
                ]}
            before = CreateArtifactTool.params_wiring_errors(previous_code, previous_data)
            after = CreateArtifactTool.params_wiring_errors(code, artifact_data)
            return [error for error in after if error not in before]

        names: List[str] = []
        seen: set = set()
        for v in (artifact_data or {}).get("visualizations") or []:
            for p in (v.get("parameters") or []) if isinstance(v, dict) else []:
                name = p.get("name") if isinstance(p, dict) else None
                if not name or name in seen or (p.get("source") or "input") == "identity":
                    continue
                seen.add(name)
                names.append(name)
        if not names:
            return []
        src = code or ""
        if "useParams" not in src or "setParam" not in src:
            return [
                "[params contract] This dashboard's queries declare input parameter(s) "
                f"{', '.join(names)}, but the code never calls useParams()/setParam — a "
                "control that only sets local React state never re-runs the data. Wire "
                "every param control to useParams().setParam('<name>', value) — bind "
                "option.value (never the label), drive a loading state from "
                "useParams().loading, and render useParams().error when set."
            ]
        # Declaration-driven custom controls bind names dynamically. This is
        # a limited wiring diagnostic, not proof of browser behavior.
        dynamic = "declarations" in src and (".map(" in src or ".map (" in src)
        missing = [] if dynamic else [n for n in names if n not in src]
        if missing:
            return [
                "[params contract] Parameter(s) " + ", ".join(missing) + " are declared "
                "by this dashboard's queries but never referenced in the code — each "
                "needs a control wired to useParams().setParam('<name>', value)."
            ]
        return []

    async def _fix_code(
        self,
        code: str,
        errors: List[str],
        mode: str,
        runtime_ctx: Dict[str, Any],
    ) -> Optional[str]:
        """Compact in-tool repair: current code + exact errors → corrected code.

        Deliberately does NOT rebuild the full generation prompt — the model
        already produced this code; it needs the error, not the whole context.
        Returns the corrected code, or None if repair was unavailable/failed.
        """
        sigkill_event = runtime_ctx.get("sigkill_event")
        if sigkill_event and sigkill_event.is_set():
            return None

        error_text = "\n".join(f"- {e}" for e in errors[:5])

        fix_prompt = f"""You previously wrote the React dashboard code below. It runs in a sandboxed iframe (React 18 + Babel standalone + Tailwind with theme tokens + ECharts via <EChart>, <TrendChart> and <RankChart>, setTheme()/useTheme(), data via useArtifactData()/vizById()). When rendered, it produced these errors:

{error_text}

Current code:
```
{code}
```

Fix ONLY what the errors require — do not redesign, restyle, or restructure anything else. Common causes: using a variable/component before its declaration, duplicate declarations, undefined symbols, unguarded nullish values before string methods, malformed JSX.

Output the FULL corrected code wrapped in <script type="text/babel"> ... </script>. No explanations, no diff markers, no markdown fences."""

        llm = LLM(runtime_ctx.get("model"), usage_session_maker=async_session_maker,
                  reasoning_effort=runtime_ctx.get("reasoning_effort"))
        try:
            chunks: list[str] = []
            async for evt in llm.inference_stream_v2(
                messages=[Message(role="user", content=fix_prompt)],
                usage_scope="create_artifact_fix",
            ):
                if sigkill_event and sigkill_event.is_set():
                    return None
                if isinstance(evt, TextDeltaEvent):
                    chunks.append(evt.text)
            fixed = self._extract_code("".join(chunks), mode=mode)
            return fixed if fixed and fixed.strip() else None
        except Exception:
            logger.exception("In-tool code repair failed")
            return None

    async def _fix_pptx_code(
        self,
        code: str,
        error: str,
        runtime_ctx: Dict[str, Any],
    ) -> Optional[str]:
        """Compact in-tool repair for slides: current code + exact error → corrected code.

        Slides twin of _fix_code: the model already produced this code; it
        needs the executor's error, not the whole generation context.
        Returns the corrected code, or None if repair was unavailable/failed.
        """
        sigkill_event = runtime_ctx.get("sigkill_event")
        if sigkill_event and sigkill_event.is_set():
            return None

        fix_prompt = f"""You previously wrote the python-pptx code below. It runs in a sandboxed namespace that already provides: Presentation, Inches, Pt, Emu, RGBColor, PP_ALIGN, MSO_ANCHOR, MSO_SHAPE, XL_CHART_TYPE, XL_LEGEND_POSITION, CategoryChartData, ChartData, plus the data variables `visualizations` (list of dicts with 'title', 'columns', 'rows'), `report`, `image`/`image_ids`, and `_pptx_output_path` (the code must call prs.save(_pptx_output_path)). Note that each entry of viz['columns'] is a DICT like {{'field': 'Revenue', 'headerName': 'Revenue'}} — use col['field'] to get the row key, never pass the dict itself where a string is expected. When executed, it failed with this error:

{error}

Current code:
```python
{code}
```

Fix ONLY what the error requires — do not redesign, restyle, or restructure anything else. Common causes: passing a non-string (e.g. a column dict) to a text property, indexing a row with the wrong key, referencing an undefined name, wrong python-pptx API usage. A "Forbidden attribute access" error means the code touched a `_`-prefixed internal (e.g. `_element`, `fill._xPr`): rewrite that part with the public python-pptx API, dropping the effect if no public API exists.

Output the FULL corrected code in a ```python code block. No explanations, no diff markers."""

        llm = LLM(runtime_ctx.get("model"), usage_session_maker=async_session_maker,
                  reasoning_effort=runtime_ctx.get("reasoning_effort"))
        try:
            chunks: list[str] = []
            async for evt in llm.inference_stream_v2(
                messages=[Message(role="user", content=fix_prompt)],
                usage_scope="create_artifact_fix",
            ):
                if sigkill_event and sigkill_event.is_set():
                    return None
                if isinstance(evt, TextDeltaEvent):
                    chunks.append(evt.text)
            fixed = self._extract_code("".join(chunks), mode="slides")
            return fixed if fixed and fixed.strip() else None
        except Exception:
            logger.exception("In-tool PPTX code repair failed")
            return None

    @staticmethod
    def _pptx_error_text(exc: Exception) -> str:
        """Trimmed executor error for repair prompts and observations.

        Keeps the frames inside the generated code (reported as <string>) and
        the final exception line — the sandbox internals above them are noise
        the repair model can't act on. Code run in the sandbox raised in the
        child process; its traceback (with the <string> frames) arrives as
        `traceback_text`, while `exc.__traceback__` only covers the runner.
        """
        import traceback as _tb

        child_tb = getattr(exc, "traceback_text", "") or ""
        if child_tb:
            flat = child_tb.splitlines()
        else:
            lines = _tb.format_exception(type(exc), exc, exc.__traceback__)
            flat = "".join(lines).splitlines()
        kept = [l for l in flat if '<string>' in l]
        # Final line always carries the exception type + message
        if flat:
            kept.append(flat[-1])
        text = "\n".join(kept[-12:]) if kept else str(exc)
        # This text reaches the model and the user: no server paths in it.
        from app.errors.redact import redact_paths
        return redact_paths(text)[:2000]

    @staticmethod
    def _first_preview_base64(preview_images: List[str]) -> Optional[str]:
        """Base64 of the first slide preview PNG, or None if unavailable."""
        if not preview_images:
            return None
        import base64

        path = Path(__file__).parent.parent.parent.parent.parent / "uploads" / preview_images[0]
        from app.services import storage
        storage.ensure_local(path)
        try:
            return base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError:
            return None

    async def _execute_and_repair_pptx(
        self,
        code: str,
        visualizations: List[Dict[str, Any]],
        report_data: Dict[str, Any],
        output_path: Path,
        images: Dict[str, bytes],
        runtime_ctx: Dict[str, Any],
        deadline_monotonic: Optional[float] = None,
        max_repairs: Optional[int] = None,
    ) -> AsyncIterator[Any]:
        """Execute slides code and repair it in-tool when it fails.

        max_repairs caps the LLM repair rounds (None = MAX_RENDER_REPAIR_ATTEMPTS;
        0 = execute-only, no repair LLM — the planner-authored path).

        Slides twin of _validate_and_repair_stream. Async generator: yields
        ToolProgressEvent items for the UI, then a final dict result:
          {"code", "ok", "error", "repair_attempts"}

        - Only executor exceptions gate; a successful run ends the loop.
        - If repair can't produce a working deck, the ORIGINAL code and its
          error are returned so what's persisted matches what was executed.
        """
        import time as _time

        def _time_left() -> bool:
            return deadline_monotonic is None or _time.monotonic() < deadline_monotonic

        sigkill_event = runtime_ctx.get("sigkill_event")
        executor = PptxCodeExecutor(logger=logger)
        # Set when a run fails with an error no rewrite of the code can fix
        # (e.g. the host refuses to run deck code): repairing is pointless.
        terminal = {"hit": False}

        def _try(candidate_code: str) -> Optional[str]:
            """Run once; returns None on success, trimmed error text on failure."""
            try:
                executor.execute_pptx_code(
                    code=candidate_code,
                    visualizations=visualizations,
                    report=report_data,
                    output_path=output_path,
                    images=images,
                )
                return None
            except Exception as e:
                logger.error(f"PPTX execution failed: {e}")
                terminal["hit"] = bool(getattr(e, "terminal_execution_error", False))
                return self._pptx_error_text(e)

        yield ToolProgressEvent(type="tool.progress", payload={"stage": "executing_pptx_code"})
        error = _try(code)

        original_code = code
        original_error = error
        candidate = code
        attempts = 0
        _pptx_repair_budget = self.MAX_RENDER_REPAIR_ATTEMPTS if max_repairs is None else max_repairs

        while (
            error
            and not terminal["hit"]
            and attempts < _pptx_repair_budget
            and _time_left()
            and not (sigkill_event and sigkill_event.is_set())
        ):
            attempts += 1
            yield ToolProgressEvent(
                type="tool.progress",
                payload={"stage": "repairing_code", "attempt": attempts, "error_count": 1},
            )
            fixed = await self._fix_pptx_code(candidate, error, runtime_ctx)
            if not fixed or fixed == candidate:
                break

            yield ToolProgressEvent(
                type="tool.progress",
                payload={"stage": "executing_pptx_code", "attempt": attempts},
            )
            error = _try(fixed)
            candidate = fixed

        if not error:
            yield {
                "code": candidate,
                "ok": True,
                "error": None,
                "repair_attempts": attempts,
            }
        else:
            # Repair didn't converge — return the original, verified-broken
            # state rather than an unverified intermediate, and drop any deck
            # a partial attempt may have left behind.
            try:
                if output_path.exists():
                    output_path.unlink()
            except OSError:
                pass
            from app.services import storage
            storage.discard(output_path)
            yield {
                "code": original_code,
                "ok": False,
                # A refusal met on a repaired attempt is what the caller has
                # to act on; the first run's code error no longer matters.
                "error": error if terminal["hit"] else original_error,
                "repair_attempts": attempts,
            }

    async def _validate_and_repair_stream(
        self,
        code: str,
        artifact_data: Dict[str, Any],
        mode: str,
        runtime_ctx: Dict[str, Any],
        deadline_monotonic: Optional[float] = None,
        max_repairs: Optional[int] = None,
        strict: bool = False,
        previous_code: Optional[str] = None,
        previous_render_errors: Optional[List[str]] = None,
    ) -> AsyncIterator[Any]:
        """Render-validate page code and repair it in-tool when it fails.

        max_repairs caps the LLM repair rounds (None = MAX_RENDER_REPAIR_ATTEMPTS;
        0 = pure validation, no repair LLM — the planner-authored path).
        Contract errors (viz refs, params wiring, page checks) left after the
        repairs fail the result in both modes; they are merged into `errors`.
        strict=True also fails on file-reference errors when render
        validation is unavailable. previous_code (an edit): the chart errors
        that code already rendered don't gate or drive repair (they stay in
        `errors` and come back as "known_chart_errors"); only those the edit
        adds count. previous_render_errors (its stored ones) stand in when
        the previous code can't be rendered.

        Async generator: yields ToolProgressEvent items for the UI, then a
        final dict result:
          {"code", "clean", "screenshot", "errors", "repair_attempts"}

        - Validation always runs (it needs Playwright, not a vision model or
          the allow_llm_see_data flag — errors are not data).
        - Only fatal (thrown) errors gate; console errors ride along as
          repair context.
        - If repair can't produce a clean render, the ORIGINAL code and its
          errors are returned so what's persisted matches what was verified.
        - Except when charts that can't draw are the only fatal errors left
          (and no contract error): the last candidate is clean, and the result
          carries them as "chart_errors" for the caller to warn about.
        """
        import time as _time

        def _time_left() -> bool:
            return deadline_monotonic is None or _time.monotonic() < deadline_monotonic

        sigkill_event = runtime_ctx.get("sigkill_event")

        yield ToolProgressEvent(type="tool.progress", payload={"stage": "validating_render"})
        try:
            html = self._build_thumbnail_html(artifact_data, code, mode=mode)
        except Exception as e:
            # Validation infrastructure unavailable (e.g. vendored libs not
            # downloaded) must not fail artifact creation — pass through
            # unvalidated, exactly like the missing-Playwright fallback.
            logger.warning(f"Render validation unavailable (thumbnail HTML build failed): {e}")
            # The <BowFile> check reads only the code and the attached files,
            # so it still applies: an unattached file shows "File not found".
            from app.ai.tools.implementations._artifact_refs import file_reference_errors
            file_errors = file_reference_errors(code, artifact_data) if mode == "page" else []
            yield {
                "code": code,
                "clean": not (strict and file_errors),
                "screenshot": None,
                "errors": list(file_errors) if strict else [],
                "repair_attempts": 0,
                "params_wiring_errors": file_errors,
                "validation_skipped": True,
            }
            return
        screenshot, errors = await self._take_preview_screenshot(html)
        chart_cache: Dict[str, Any] = {}

        async def _gate(errs):
            return await self._split_known_chart_errors(
                errs, artifact_data, previous_code, chart_cache,
                previous_render_errors=previous_render_errors, deadline_monotonic=deadline_monotonic)

        gating, known_charts = await _gate(errors)
        fatal = self.fatal_render_errors(gating)
        # Params-wiring contract rides the same repair loop: an unwired param
        # renders fine but silently never re-runs the data — as much a defect
        # as a thrown error, and fixable by the same in-tool repair.
        # The viz-reference contract rides along too: a reference to a viz that
        # isn't in the payload (or a payload viz the code never renders) is a
        # silent-wrong-data defect no screenshot can catch.
        from app.ai.tools.implementations._artifact_refs import viz_reference_errors, design_errors, chart_prop_errors, file_reference_errors, raw_chart_errors, focal_point_errors, viewer_name_errors
        _hc = (runtime_ctx or {}).get("head_completion")
        _layout_key = str(getattr(_hc, "id", "") or "") or None
        wiring = self.params_wiring_errors(code, artifact_data) if mode == "page" else []
        if mode == "page":
            wiring = wiring + viz_reference_errors(code, artifact_data) + design_errors(code, artifact_data) + chart_prop_errors(code, artifact_data) + file_reference_errors(code, artifact_data) + raw_chart_errors(code, artifact_data) + viewer_name_errors(code, artifact_data) + focal_point_errors(code, artifact_data, once_key=_layout_key)

        original_code = code
        original_screenshot = screenshot
        original_errors = errors
        original_wiring = list(wiring)
        candidate = code
        attempts = 0
        _repair_budget = self.MAX_RENDER_REPAIR_ATTEMPTS if max_repairs is None else max_repairs

        while (
            (fatal or wiring)
            and attempts < _repair_budget
            and _time_left()
            and not (sigkill_event and sigkill_event.is_set())
        ):
            attempts += 1
            yield ToolProgressEvent(
                type="tool.progress",
                payload={"stage": "repairing_code", "attempt": attempts, "error_count": len(fatal) + len(wiring)},
            )
            repair_errors = list(gating) + wiring
            ui = (artifact_data.get("runtime") or {}).get("ui_version") == 1
            if ui and "<script" in candidate and "</script>" not in candidate:
                from app.ai.tools.implementations._artifact_refs import INCOMPLETE_PAGE_HINT
                repair_errors.insert(0, INCOMPLETE_PAGE_HINT)
            fixed = await self._fix_code(candidate, repair_errors, mode, runtime_ctx)
            if ui and fixed:
                from app.ai.tools.implementations._artifact_refs import normalize_page_code
                fixed, _ = normalize_page_code(fixed, ui_version=1, previous_code=previous_code or "")
            if not fixed or fixed == candidate:
                break

            yield ToolProgressEvent(
                type="tool.progress",
                payload={"stage": "validating_render", "attempt": attempts},
            )
            html = self._build_thumbnail_html(artifact_data, fixed, mode=mode)
            screenshot, errors = await self._take_preview_screenshot(html)
            gating, known_charts = await _gate(errors)
            candidate = fixed
            fatal = self.fatal_render_errors(gating)
            wiring = self.params_wiring_errors(candidate, artifact_data) if mode == "page" else []
            if mode == "page":
                wiring = wiring + viz_reference_errors(candidate, artifact_data) + design_errors(candidate, artifact_data) + chart_prop_errors(candidate, artifact_data) + file_reference_errors(candidate, artifact_data) + raw_chart_errors(candidate, artifact_data) + viewer_name_errors(candidate, artifact_data) + focal_point_errors(candidate, artifact_data, once_key=_layout_key)

        if not fatal and wiring:
            # Contract errors left after the repairs are as fatal as render
            # errors, whoever wrote the code: return them as the failure so the
            # planner gets the exact list to fix. The tool-generated path used
            # to save such a page with only a note, so every page check (a
            # viewer's name in the title, a dead control, raw charts) could
            # be skipped by not sending code.
            yield {
                "code": original_code,
                "clean": False,
                "screenshot": screenshot,
                "errors": list(errors) + list(wiring),
                "repair_attempts": attempts,
                "params_wiring_errors": wiring,
            }
        elif not fatal:
            # Renders and passes every page check.
            yield {
                "code": candidate,
                "clean": True,
                "screenshot": screenshot,
                "errors": errors,
                "repair_attempts": attempts,
                "params_wiring_errors": wiring,
                "known_chart_errors": known_charts,
            }
        elif not wiring and fatal == self.chart_render_errors(fatal):
            # Only charts that can't draw are left after the repairs: the page
            # works around their warning boxes, so it is saved, and the caller
            # tells the planner which charts to fix.
            yield {
                "code": candidate,
                "clean": True,
                "screenshot": screenshot,
                "errors": errors,
                "repair_attempts": attempts,
                "params_wiring_errors": wiring,
                "chart_errors": fatal,
                "known_chart_errors": known_charts,
                "chart_baseline_missing": previous_code is not None and chart_cache.get("baseline", Counter()) is None,
            }
        else:
            # Repair didn't converge — return the original, verified-broken
            # state rather than an unverified intermediate.
            yield {
                "code": original_code,
                "clean": False,
                "screenshot": original_screenshot,
                "errors": original_errors,
                "repair_attempts": attempts,
                "params_wiring_errors": original_wiring,
            }

    def _build_viz_profile(self, viz: Dict[str, Any], allow_llm_see_data: bool) -> Dict[str, Any]:
        """Build a privacy-aware profile of a visualization's data."""
        # Enrich columns with dtype/unique_count from column_info. min/max are
        # verbatim cells: only when the model may see data, or for a date
        # column (a time range), as create_data's profile does.
        column_info = viz.get("column_info") or {}
        raw_columns = viz.get("columns", [])
        enriched_columns = []
        for c in raw_columns:
            col = dict(c) if isinstance(c, dict) else {"field": c}
            field = col.get("field") or col.get("headerName") or col.get("name")
            if field and field in column_info:
                meta = column_info[field]
                col["dtype"] = meta.get("dtype")
                col["unique_count"] = meta.get("unique_count")
                dtype = str(meta.get("dtype") or "").lower()
                if allow_llm_see_data or "date" in dtype or "time" in dtype:
                    if meta.get("min") is not None:
                        col["min"] = meta["min"]
                    if meta.get("max") is not None:
                        col["max"] = meta["max"]
            enriched_columns.append(col)

        profile: Dict[str, Any] = {
            "id": viz.get("id"),
            "title": viz.get("title"),
            "query_id": viz.get("query_id"),
            "chart_type": viz.get("data_model_type") or "table",
            # row_count is the query's real size. loaded_row_count is how many
            # rows the page receives at runtime (the org row limit can cut it),
            # sample_row_count how many are shown to generation/preview.
            "row_count": viz.get("row_count", 0),
            "loaded_row_count": viz.get("loaded_row_count", viz.get("row_count", 0)),
            "truncated": bool(viz.get("truncated")),
            "sample_row_count": viz.get("sample_row_count", len(viz.get("rows") or [])),
            "columns": enriched_columns,
        }

        # Include data model hints
        data_model = viz.get("dataModel") or {}
        if data_model:
            series = data_model.get("series", [])
            if series:
                profile["series_config"] = series[:3]  # First 3 series configs
            if data_model.get("group_by"):
                profile["group_by"] = data_model.get("group_by")

        # Include view configuration hints
        view = viz.get("view") or {}
        if view:
            inner_view = view.get("view") or view
            profile["view_config"] = {
                "type": inner_view.get("type"),
                "x": inner_view.get("x"),
                "y": inner_view.get("y"),
                "category": inner_view.get("category"),
                "value": inner_view.get("value"),
            }
            # Surface aggregation (top-level) + per-series aggregations so the
            # artifact can honor granular-data handling rather than reading
            # the first row.
            if inner_view.get("aggregation"):
                profile["view_config"]["aggregation"] = inner_view.get("aggregation")
            series_styles = inner_view.get("seriesStyles") or []
            series_aggs = [
                {"key": s.get("key"), "aggregation": s.get("aggregation")}
                for s in series_styles
                if isinstance(s, dict) and s.get("aggregation")
            ]
            if series_aggs:
                profile["view_config"]["series_aggregations"] = series_aggs
            default_filters = inner_view.get("defaultFilters") or []
            if default_filters:
                profile["view_config"]["default_filters"] = default_filters
            # Include palette if present
            palette = inner_view.get("palette") or {}
            if palette.get("colors"):
                profile["colors"] = palette.get("colors")[:5]

        # Declared server-side query parameters (useParams contract). Compact:
        # the artifact needs name/type/source/label/default/options to build
        # controls, nothing more.
        params = viz.get("parameters") or []
        if params:
            profile["parameters"] = [
                {
                    k: p.get(k)
                    for k in ("name", "type", "label", "source", "default", "required", "options", "options_source", "strict_options", "description")
                    if p.get(k) is not None or k in ("name", "source")
                }
                for p in params
                if isinstance(p, dict) and p.get("name")
            ]

        # Include sample data if allowed
        if allow_llm_see_data:
            rows = viz.get("rows", [])
            if rows:
                profile["sample_rows"] = rows[:5]  # First 5 rows
                # Compute basic stats for numeric columns
                if rows and isinstance(rows[0], dict):
                    stats = {}
                    for col in viz.get("columns", []):
                        col_name = col if isinstance(col, str) else col.get("field", col.get("name"))
                        if col_name:
                            values = [r.get(col_name) for r in rows if r.get(col_name) is not None]
                            numeric_values = [v for v in values if isinstance(v, (int, float))]
                            if numeric_values:
                                stats[col_name] = {
                                    "min": min(numeric_values),
                                    "max": max(numeric_values),
                                    "sample_values": numeric_values[:3]
                                }
                            elif values:
                                unique = list(set(str(v) for v in values[:20]))
                                stats[col_name] = {
                                    "unique_count": len(unique),
                                    "sample_values": unique[:5]
                                }
                    if stats:
                        profile["column_stats"] = stats

        return profile

    @with_automatic_artifact_check
    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = CreateArtifactInput(**tool_input)
        # Repair budget: leave headroom under the runner's 300s hard timeout
        # for the final persist + observation after the last repair round.
        _repair_deadline = time.monotonic() + 210

        yield ToolStartEvent(type="tool.start", payload={"title": data.title or "Artifact"})
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "init"})

        # Get runtime context
        sigkill_event = runtime_ctx.get("sigkill_event")
        report = runtime_ctx.get("report")
        user = runtime_ctx.get("user")
        organization = runtime_ctx.get("organization")
        db = runtime_ctx.get("db")
        context_hub = runtime_ctx.get("context_hub")
        organization_settings = runtime_ctx.get("settings")
        # The MCP entry point runs this tool without the agent's settings
        # object; it passes the organization's settings for the brand alone.
        brand_settings = organization_settings or runtime_ctx.get("brand_settings")

        # Reject unavailable persistence before generating code or a pending version.
        if data.resources:
            from app.services.artifact_resource_policy import artifact_resources_enabled
            if not await artifact_resources_enabled(db, organization.id):
                yield ToolEndEvent(type="tool.end", payload={"output": {"success": False}, "observation": {
                    "error": "Artifact resources are disabled in organization settings. Ask an organization admin to enable Artifact resources in AI settings; do not promise persistence while disabled."}})
                return

        # Check privacy setting
        allow_llm_see_data = True
        if organization_settings:
            try:
                allow_llm_see_data = organization_settings.get_config("allow_llm_see_data").value
            except Exception:
                allow_llm_see_data = True

        instruction_context_builder = runtime_ctx.get("instruction_context_builder") or (
            getattr(context_hub, "instruction_builder", None) if context_hub else None
        )

        # Get conversation history context (similar to create_data.py)
        context_view = runtime_ctx.get("context_view")
        messages_context = ""
        try:
            _messages_section_obj = getattr(context_view.warm, "messages", None) if context_view else None
            messages_context = _messages_section_obj.render() if _messages_section_obj else ""
        except Exception as e:
            logger.warning(f"Failed to extract messages context: {e}")
            messages_context = ""

        # Load images attached to the head completion for vision-capable models
        head_completion = runtime_ctx.get("head_completion")
        head_completion_id = str(head_completion.id) if head_completion else None
        completion_images = await self._load_completion_images(db, head_completion_id)

        # Validate model supports vision if images are present
        model = runtime_ctx.get("model")
        if completion_images and not getattr(model, "supports_vision", False):
            logger.info(f"Model doesn't support vision, skipping {len(completion_images)} completion images")
            completion_images = []

        # Note: Previous artifacts are now available via observation context (from create_artifact/read_artifact)
        # No need to fetch from DB - the planner can call read_artifact if needed

        # Fetch visualizations by ID from database
        visualizations: List[Dict[str, Any]] = []
        warnings: List[str] = []
        included_viz_ids: List[str] = []

        # Fetch all visualizations in a single batched query
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "loading_visualizations"})
        from app.models.query import Query
        from app.models.step import Step
        report_id = str(report.id) if report else None
        # A miscopied id (an extra or missing character, a lost tail) is
        # matched to the one visualization of this report it nearly spells,
        # and the same slip is corrected in the authored code.
        from app.ai.tools.implementations._viz_ids import (
            apply_id_corrections, correct_code_viz_refs, ensure_available, resolve_visualization_ids,
        )
        viz_resolution = await resolve_visualization_ids(db, report_id, data.visualization_ids)
        requested_viz_ids = viz_resolution.ids
        warnings.extend(viz_resolution.correction_notes())
        if data.code and viz_resolution.corrections:
            data.code = apply_id_corrections(data.code, viz_resolution.corrections)
        # Why each id that cannot be used was refused, in words a person can act on.
        viz_problems: List[str] = []
        viz_fetch_failed = False
        try:
            # populate_existing=True forces SQLAlchemy to refresh objects from DB
            # rather than returning stale identity-map copies (e.g. query.steps or
            # query.default_step may have been loaded before the step was created/updated)
            result = await db.execute(
                select(Visualization)
                .options(
                    selectinload(Visualization.query).selectinload(Query.default_step),
                    selectinload(Visualization.query).selectinload(Query.steps),
                )
                .where(Visualization.id.in_(requested_viz_ids))
                .execution_options(populate_existing=True)
            )
            fetched_vizs = {str(v.id): v for v in result.scalars().all()}
        except Exception as e:
            logger.exception("Failed to batch-fetch visualizations")
            fetched_vizs = {}
            warnings.append(f"Error fetching visualizations: {str(e)}")
            viz_problems.append("The visualizations could not be loaded (a temporary error).")
            viz_fetch_failed = True

        # Process each requested viz in order, validating and building entries
        for viz_id in requested_viz_ids:
            viz = fetched_vizs.get(viz_id)
            if viz is None:
                if not viz_fetch_failed:
                    warnings.append(f"Visualization {viz_id} not found")
                    viz_problems.append(f"Visualization {viz_id} was not found in this report.")
                continue

            # Validate viz belongs to the report
            if report_id and str(viz.report_id) != report_id:
                warnings.append(f"Visualization {viz_id} does not belong to this report")
                viz_problems.append(f"Visualization {viz_id} does not belong to this report.")
                continue

            # Get the step with data (prefer default_step, fallback to latest step)
            step = None
            if viz.query and viz.query.default_step:
                step = viz.query.default_step
            elif viz.query and viz.query.steps:
                step = viz.query.steps[-1] if viz.query.steps else None

            # Check if the associated step is successful
            step_status = step.status if step else None
            if step_status != "success":
                _has_query = viz.query is not None
                _has_default = viz.query.default_step is not None if _has_query else False
                _steps_len = len(viz.query.steps) if _has_query and viz.query.steps else 0
                _default_step_id = getattr(viz.query, 'default_step_id', None) if _has_query else None
                logger.warning(
                    f"Visualization {viz_id} skipped: step_status='{step_status}', "
                    f"has_query={_has_query}, default_step_id={_default_step_id}, "
                    f"has_default_step={_has_default}, steps_count={_steps_len}"
                )
                warnings.append(f"Visualization {viz_id} skipped: step status is '{step_status or 'unknown'}' (not success)")
                viz_problems.append(
                    f"Visualization \"{viz.title or 'Untitled'}\" ({viz_id}) has no successful result "
                    f"(its step status is '{step_status or 'unknown'}')."
                )
                continue

            # Get data directly from step (like frontend does). Generation and
            # headless preview see a bounded sample; the live render receives
            # every stored row from the frontend. Keep the counts so the
            # sample is never mislabeled as the whole dataset.
            step_data = step.data if step else {}
            _all_rows = (step_data.get("rows") or []) if step_data else []
            rows = _all_rows[:100]
            row_counts = row_count_fields(step_data)
            raw_columns = step_data.get("columns") or [] if step_data else []
            data_model = step.data_model if step else {}
            step_info = step_data.get("info") or {} if step_data else {}
            column_info = step_info.get("column_info") or {}

            # Keep raw column objects (with field/headerName) — matches the prompt contract
            columns = raw_columns

            # Extract field names for internal use (filterable columns, logging)
            column_fields = []
            for c in raw_columns:
                if isinstance(c, str):
                    column_fields.append(c)
                elif isinstance(c, dict):
                    col_name = c.get("field") or c.get("colId") or c.get("headerName") or c.get("name")
                    if col_name:
                        column_fields.append(col_name)

            # Build visualization entry
            view_dict = viz.view or {}
            query_id = str(viz.query_id) if viz.query_id else None

            ventry = {
                "id": str(viz.id),
                "title": viz.title,
                "query_id": query_id,
                "view": self._trim_none(view_dict),
                "data_model_type": (view_dict.get("view") or {}).get("type") or view_dict.get("type"),
                "columns": columns,
                "column_info": column_info,
                # row_count is the query's real size (loaded_row_count is what
                # the org row limit left for the page); rows is a sample capped
                # at 100 for generation/preview. The old code reported the
                # truncated length as row_count, so the LLM couldn't know the
                # data was sampled and generated truncation workarounds.
                **row_counts,
                "sample_row_count": len(rows),
                "rows": rows,
                # The profile the planner reads calls this same list
                # `sample_rows` (see _build_viz_profile), so generated code
                # reaches for either name. Expose both: picking the wrong one
                # used to yield [] and fail the whole deck with
                # "chart data contains no categories".
                "sample_rows": rows,
                "dataModel": data_model or {},
                # Declared query parameters (ParamSpec dicts): the dashboard
                # should render a control per input param via useParams() and
                # a "scoped to you" badge for identity params.
                "parameters": list(getattr(viz.query, "parameters", None) or []) if viz.query else [],
            }

            # Debug logging
            logger.info(f"Visualization {viz.title}: {len(rows)} rows, {len(column_fields)} columns: {column_fields[:5] if column_fields else 'none'}")
            if rows:
                logger.info(f"  Sample row keys: {list(rows[0].keys())[:5] if isinstance(rows[0], dict) else 'not a dict'}")

            visualizations.append(ventry)
            included_viz_ids.append(str(viz.id))

        # Resolve any embedded files (generated images / uploaded images or PDFs).
        # Only files the run's user may see: embedding a file makes it readable
        # by everyone who can view the artifact. Stored on the artifact content
        # so the frontend can fetch + inject them for the <BowFile> component.
        # The same rule as edit_artifact (_artifact_files): images and PDFs the
        # run's user may see; every requested id must resolve, with one answer
        # for missing, forbidden and wrong-type ids.
        included_files: List[Dict[str, Any]] = []
        from app.ai.tools.implementations._artifact_refs import normalize_file_id
        requested_file_ids = list(dict.fromkeys(
            normalize_file_id(f) for f in getattr(data, "file_ids", None) or [] if str(f or "").strip()
        ))
        if requested_file_ids:
            from app.ai.tools.implementations._artifact_files import attachable_files, FileLookupFailed
            file_error: Optional[Dict[str, Any]] = None
            try:
                attachable = await attachable_files(
                    db, user=user, report=report, organization=organization, file_ids=requested_file_ids,
                )
                refused = [fid for fid in requested_file_ids if fid not in attachable]
                if refused:
                    file_error = {
                        "type": "file_not_attachable",
                        "message": f"Cannot attach file {refused[0]}: it does not exist, you cannot access it, or it is not an image or PDF.",
                        "file_ids": refused,
                        "remediation": "Pass only ids of images or PDFs from the conversation's files.",
                    }
            except FileLookupFailed:
                file_error = {
                    "type": "file_lookup_failed",
                    "message": "Could not look up the requested files (a temporary error). Nothing was created.",
                    "file_ids": requested_file_ids,
                    "remediation": "Call create_artifact again with the same arguments.",
                }
            if file_error:
                yield ToolEndEvent(
                    type="tool.end",
                    payload={
                        "output": {"success": False, "error": file_error["message"]},
                        "observation": {"summary": f"Failed to create artifact: {file_error['message']}", "error": file_error},
                    },
                )
                return
            included_files = [attachable[fid] for fid in requested_file_ids]

        # Explicit analytical/file references must resolve. A page that requests
        # neither may be a static site or a resource-backed application.
        if (data.visualization_ids or data.file_ids) and not visualizations and not included_files and data.mode != "slides":
            # Say which id failed and why, and hand back the ids that would
            # work, so the retry is a copy from this error.
            available = await ensure_available(db, report_id, viz_resolution)
            problem_text = " ".join(viz_problems) or "None of the requested visualizations could be used."
            remediation = viz_resolution.remediation()
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "error": problem_text,
                    },
                    "observation": {
                        "summary": "Failed to create artifact: no valid visualizations resolved",
                        "error": {
                            "type": "no_valid_visualizations",
                            "message": f"{problem_text} {remediation}",
                            "requested_ids": data.visualization_ids,
                            "warnings": warnings,
                            "available_visualizations": available,
                            "remediation": remediation,
                        },
                    },
                },
            )
            return

        # The id list can be right while the code carries the slip.
        if data.code and included_viz_ids:
            data.code = correct_code_viz_refs(data.code, included_viz_ids)

        # Build visualization profiles (privacy-aware)
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "building_profiles"})
        viz_profiles = [self._build_viz_profile(v, allow_llm_see_data) for v in visualizations]

        # Emit visualizations_resolved
        yield ToolProgressEvent(type="tool.progress", payload={
            "stage": "visualizations_resolved",
            "tool_name": "create_artifact",
            "visualizations": [
                {"id": v["id"], "title": v["title"], "type": v.get("data_model_type", "")}
                for v in visualizations
            ],
        })

        # Build instruction context
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "building_context"})
        instructions_context = ""
        try:
            if instruction_context_builder is not None:
                inst_section = await instruction_context_builder.build(categories=["dashboard", "visualization", "general"])
                instructions_context = inst_section.render() or ""
        except Exception:
            pass

        # Rebuild-over-existing: an explicit replace target makes this call the
        # next VERSION of that artifact. Without it, always a NEW artifact —
        # even when the report already has one (decision D3).
        replace_source = None
        replace_fallback_note = ""
        if getattr(data, "replaces_artifact_id", None):
            from app.services.artifact_service import ArtifactService
            candidate = await ArtifactService().get(db, str(data.replaces_artifact_id))
            if (
                candidate is not None
                and report is not None
                and str(candidate.report_id) == str(report.id)
                and (organization is None or str(candidate.organization_id) == str(organization.id))
                and candidate.mode == data.mode
            ):
                replace_source = candidate
            else:
                logger.warning(
                    "create_artifact: replaces_artifact_id=%s does not match an artifact of "
                    "report %s / mode %s — falling back to a new artifact",
                    data.replaces_artifact_id, getattr(report, "id", None), data.mode,
                )
                replace_fallback_note = (
                    " NOTE: replaces_artifact_id did not match an existing artifact of this "
                    "report and mode, so a NEW artifact was created instead."
                )

        replace_content = dict(replace_source.content or {}) if replace_source is not None else {}
        versions = page_versions(
            ARTIFACT_RUNTIME_VERSION,
            replace_content if replace_source is not None else None,
            upgrade=data.upgrade_ui,
        ) if data.mode == "page" else {"runtime_version": ARTIFACT_RUNTIME_VERSION}

        # Create artifact early with pending status so frontend can show it
        if replace_source is not None:
            artifact = await new_version(
                db,
                replace_source,
                user_id=str(user.id) if user else None,
                title=data.title,
                content={},  # Empty content initially
                generation_prompt=data.prompt,
                status="pending",
            )
        else:
            artifact = await new_artifact(
                db,
                report_id=str(report.id) if report else None,
                user_id=str(user.id) if user else None,
                organization_id=str(organization.id) if organization else None,
                mode=data.mode,
                title=data.title or "Untitled Artifact",
                content={},  # Empty content initially
                generation_prompt=data.prompt,
                status="pending",
            )
        await db.commit()

        # Notify frontend that artifact is created (pending)
        yield ToolProgressEvent(
            type="tool.progress",
            payload={
                "stage": "artifact_created",
                "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
                "status": "pending",
                "timing": False,
            }
        )

        # Build the prompt for generating React code
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "building_prompt"})

        # Identity vocabulary for page mode: the requester's current_user as an
        # example + org group names, so identity intent ("show to Finance",
        # "greet by department") resolves against real names instead of guesses.
        identity_context = ""
        if data.mode == "page":
            identity_context = await build_identity_context(db, user, organization)

        # Rebuild-over-existing: when this report already has a completed artifact
        # of the same mode, its code goes into the prompt as the preservation
        # baseline — a rebuild must reproduce everything the request doesn't name.
        prior_code = ""
        if data.mode == "page" and replace_source is not None and isinstance(replace_source.content, dict):
            prior_code = replace_source.content.get("code") or ""
        elif data.mode == "page" and report is not None:
            try:
                _prev_res = await db.execute(
                    select(ArtifactVersion)
                    # Mode lives on the parent Artifact — explicit join.
                    .join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
                    .where(
                        ArtifactVersion.report_id == str(report.id),
                        Artifact.mode == "page",
                        ArtifactVersion.status == "completed",
                        ArtifactVersion.id != artifact.id,
                    )
                    .order_by(ArtifactVersion.created_at.desc())
                    .limit(1)
                )
                _prev = _prev_res.scalar_one_or_none()
                if _prev is not None and isinstance(_prev.content, dict):
                    prior_code = _prev.content.get("code") or ""
            except Exception:
                logger.warning("Failed to load prior artifact code for rebuild reference", exc_info=True)
                prior_code = ""

        # ═══════════════════════════════════════════════════════════════════
        # Planner-authored path (primary): the planner supplies the complete
        # source in `code` — NO in-tool generation LLM. Validation below is a
        # single strict pass; failures return structured errors and persist
        # nothing (the planner's own loop is the repair loop).
        # ═══════════════════════════════════════════════════════════════════
        planner_authored = bool((data.code or "").strip())
        buffer = ""
        slides_detected = 0
        if not planner_authored:
            prompt = self._build_prompt(
                user_prompt=data.prompt,
                title=data.title,
                mode=data.mode,
                viz_profiles=viz_profiles,
                instructions_context=instructions_context,
                identity_context=identity_context,
                report_title=getattr(report, 'title', None) if report else None,
                allow_llm_see_data=allow_llm_see_data,
                messages_context=messages_context,
                image_count=len(completion_images),
                organization_settings=organization_settings,
                files=included_files,
                prior_code=prior_code,
            )
            if data.resources:
                prompt += '\nDeclared resources (use these names and fields):\n' + json.dumps([r.model_dump() for r in data.resources])
            if data.mode == "page" and versions.get("ui_version") == 1 and not prior_code:
                from app.ai.agents.planner.artifact_ui_reference import page_example
                prompt += page_example(data.prompt, viz_profiles)
            if data.mode == "page" and not prior_code:
                _brand = self._organization_brand(organization, brand_settings)
                if _brand:
                    from app.services.artifact_brand import brand_prompt
                    prompt += brand_prompt(_brand)
            # Static reference goes in the system prompt so provider-side prompt
            # caching reuses it across artifact calls (page mode only — slides
            # keeps its single-prompt path).
            system_prompt = self._build_page_system_prompt(ui=bool(versions.get("ui_version"))) if data.mode == "page" else None

            # Stream from LLM
            yield ToolProgressEvent(type="tool.progress", payload={"stage": "llm_generating"})
            llm = LLM(runtime_ctx.get("model"), usage_session_maker=async_session_maker,
                  reasoning_effort=runtime_ctx.get("reasoning_effort"))
            buffer = ""
            slides_detected = 0  # Track number of slides detected during streaming

            async for evt in llm.inference_stream_v2(
                messages=[Message(role="user", content=prompt)],
                system=system_prompt,
                images=completion_images if completion_images else None,
                usage_scope="create_artifact",
                usage_scope_ref_id=str(report.id) if report else None,
            ):
                if sigkill_event and sigkill_event.is_set():
                    break
                if isinstance(evt, TextDeltaEvent):
                    buffer += evt.text

                # For slides mode, detect new slides as they're generated
                if data.mode == "slides":
                    # Count slide sections in buffer
                    current_slides = buffer.count('<section class="slide"')
                    if current_slides > slides_detected:
                        # New slide detected
                        for i in range(slides_detected, current_slides):
                            yield ToolProgressEvent(
                                type="tool.progress",
                                payload={
                                    "stage": "slide_generated",
                                    "slide_index": i,
                                    "total_slides": current_slides,
                                    "timing": False,
                                }
                            )
                        slides_detected = current_slides

                # Stream partial updates
                if len(buffer) % 100 == 0:  # Throttle updates
                    yield ToolProgressEvent(
                        type="tool.progress",
                        payload={"stage": "generating", "chars": len(buffer), "timing": False}
                    )

        # Check sigkill after LLM generation
        if sigkill_event and sigkill_event.is_set():
            # Update artifact to stopped status
            artifact.status = "stopped"
            await db.commit()
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {"success": False, "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id), "error": "Stopped by user"},
                    "observation": {"summary": "Artifact creation stopped by user", "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id), "stopped": True},
                },
            )
            return

        # Extract the code: from the planner-authored source (tolerating a
        # bare script without fences) or from the generation buffer.
        if planner_authored:
            _raw = (data.code or "").strip()
            code = self._extract_code(_raw, mode=data.mode) or _raw
        else:
            code = self._extract_code(buffer, mode=data.mode)

        # Deterministic repairs (module statements, names wrongly taken from
        # React): each removes something that cannot work in the page runtime,
        # so they also hold where no browser can render.
        if data.mode == "page":
            from app.ai.tools.implementations._artifact_refs import normalize_page_code
            code, _repair_notes = normalize_page_code(
                code, ui_version=versions.get("ui_version"), previous_code=prior_code,
            )
            warnings.extend(_repair_notes)
            # The organization's branding (Settings → Branding, "Use this
            # branding in dashboards") is one line of the page's own code, so
            # every host draws it the same way. A NEW page gets the current
            # brand; a rebuild keeps the line the page had, or the lack of one
            # — an existing dashboard is never restyled behind its author.
            from app.services.artifact_brand import stamp
            _branded = stamp(
                code, prior_code=prior_code,
                brand=None if prior_code else self._organization_brand(organization, brand_settings),
            )
            if _branded != code:
                code = _branded
                if not prior_code:
                    warnings.append(
                        "Added the organization's branding as the first line of the script (`setBrand(...)`): "
                        "accent, appearance, corners, fonts and the header logo come from it. Keep the line on edits, "
                        "unless the user asked for this dashboard without the organization's branding — then "
                        "replace it with `setBrand(null)`."
                    )

        # ═══════════════════════════════════════════════════════════════════════
        # Mode-specific processing: slides uses python-pptx, page skips to save
        # ═══════════════════════════════════════════════════════════════════════

        pptx_path: Optional[str] = None
        pptx_success: bool = True
        pptx_error: Optional[str] = None
        pptx_repair_attempts: int = 0
        preview_images: List[str] = []

        if data.mode == "slides":
            # ═══════════════════════════════════════════════════════════════════
            # SLIDES MODE: Execute python-pptx code (repairing in-tool on
            # failure, mirroring page-mode render validation) and generate
            # previews.
            # ═══════════════════════════════════════════════════════════════════
            report_data = {
                "id": str(report.id) if report else None,
                "title": getattr(report, "title", None) if report else None,
                "theme": getattr(report, "theme", None) if report else None,
            }

            uploads_dir = Path(__file__).parent.parent.parent.parent.parent / "uploads" / "pptx"
            uploads_dir.mkdir(parents=True, exist_ok=True)
            output_path = uploads_dir / f"{artifact.id}.pptx"

            _pptx_result: Optional[Dict[str, Any]] = None
            async for _item in self._execute_and_repair_pptx(
                code,
                visualizations,
                report_data,
                output_path,
                await load_image_bytes(db, included_files),
                runtime_ctx,
                deadline_monotonic=_repair_deadline,
                max_repairs=(0 if planner_authored else None),
            ):
                if isinstance(_item, dict):
                    _pptx_result = _item
                else:
                    yield _item
            if _pptx_result is not None:
                code = _pptx_result["code"]
                pptx_success = bool(_pptx_result["ok"])
                pptx_error = _pptx_result["error"]
                pptx_repair_attempts = int(_pptx_result["repair_attempts"] or 0)
            if pptx_success:
                pptx_path = str(output_path)

            # Previews are rendered by LibreOffice, which is a separate concern
            # from building the deck: it can be missing an import filter or be
            # misconfigured while the .pptx itself is perfectly valid. Failing
            # the artifact here would also make the export endpoint refuse to
            # serve a deck the user can open, so a preview failure only costs
            # the preview.
            if pptx_success and pptx_path:
                yield ToolProgressEvent(
                    type="tool.progress",
                    payload={"stage": "generating_previews"}
                )
                try:
                    preview_service = PptxPreviewService(logger=logger)
                    preview_images = preview_service.generate_previews(
                        pptx_path=Path(pptx_path),
                        artifact_id=str(artifact.id),
                    )
                except Exception as e:
                    logger.warning(
                        f"PPTX preview generation failed; deck is still downloadable: {e}"
                    )

        # ═══════════════════════════════════════════════════════════════════════
        # Page mode: render-validate (and repair in-tool) BEFORE persisting.
        # "completed" must mean "renders without fatal errors" — the old flow
        # committed completed first and only then discovered render errors,
        # pushing every repair through a full outer planner iteration.
        # Validation runs regardless of vision support or allow_llm_see_data:
        # errors are not data. Only the screenshot ATTACHMENT is gated below.
        # ═══════════════════════════════════════════════════════════════════════
        screenshot_base64: Optional[str] = None
        render_errors: list[str] = []
        render_clean = True
        repair_attempts = 0
        params_wiring_errors: list[str] = []
        chart_errors: list[str] = []
        thumbnail_html: Optional[str] = None
        artifact_data: Optional[Dict[str, Any]] = None

        if data.mode == "page":
            artifact_data = {
                "_fixture_resources": [r.model_dump(include={"name", "kind", "fields"}) for r in data.resources],
                "report": {
                    "id": str(report.id) if report else None,
                    "title": getattr(report, "title", None) if report else None,
                    "theme": getattr(report, "theme", None) if report else None,
                },
                "visualizations": visualizations,
                # Headless validation renders anonymously on purpose: identity
                # is per-viewer, injected by the host at render time, and this
                # exercises the null-guard path in every artifact before it is
                # persisted.
                "current_user": None,
                "runtime": artifact_runtime(versions),
            }
            # No network in the headless render: hand it the logo the page shows.
            from app.services.artifact_brand import logo_data_uri
            _logo = await logo_data_uri(db, code)
            if _logo:
                artifact_data["org"] = {"logo": _logo}
            from types import SimpleNamespace
            from app.services.artifact_payload import collect_params
            artifact_data["params"] = await collect_params(db, SimpleNamespace(
                report_id=str(report.id), content={"visualization_ids": included_viz_ids},
            ))
            # Inline embedded files as data URIs so the headless render
            # (which has no auth context) can show images/PDFs via <BowFile>.
            if included_files:
                artifact_data["files"] = await self._build_file_datauris(db, included_files)

            from app.ai.tools.implementations._artifact_parse import ParseCheckUnavailable, parse_check_with_quote_repair
            validation_unavailable = False
            parse_error = None
            if planner_authored:
                try:
                    code, parse_error = await parse_check_with_quote_repair(code)
                    if parse_error and versions.get("ui_version") == 1 and "<script" in code and "</script>" not in code:
                        from app.ai.tools.implementations._artifact_refs import INCOMPLETE_PAGE_HINT
                        parse_error += " " + INCOMPLETE_PAGE_HINT
                except ParseCheckUnavailable as exc:
                    from app.ai.tools.implementations._artifact_refs import file_reference_errors
                    missing = file_reference_errors(code, artifact_data)
                    validation_unavailable = not missing
                    parse_error = "; ".join(missing) if missing else str(exc)

            _validate_result: Optional[Dict[str, Any]] = None
            if parse_error is not None:
                render_clean = False
                render_errors = [parse_error if validation_unavailable else f"[parse] {parse_error}"]
            else:
                async for _item in self._validate_and_repair_stream(
                    code, artifact_data, data.mode, runtime_ctx, deadline_monotonic=_repair_deadline,
                    max_repairs=(0 if planner_authored else None),
                    strict=planner_authored,
                ):
                    if isinstance(_item, dict):
                        _validate_result = _item
                    else:
                        yield _item
            if _validate_result is not None:
                code = _validate_result["code"]
                render_clean = bool(_validate_result["clean"])
                screenshot_base64 = _validate_result["screenshot"]
                render_errors = list(_validate_result["errors"] or [])
                repair_attempts = int(_validate_result["repair_attempts"] or 0)
                params_wiring_errors = list(_validate_result.get("params_wiring_errors") or [])
                chart_errors = list(_validate_result.get("chart_errors") or [])
                # Generation and its repair loop may both supply new source.
                # Check the exact candidate that would become the completed version.
                if render_clean and not planner_authored:
                    try:
                        code, parse_error = await parse_check_with_quote_repair(code)
                    except ParseCheckUnavailable as exc:
                        validation_unavailable = True
                        parse_error = str(exc)
                    if parse_error:
                        render_clean = False
                        render_errors = [parse_error if validation_unavailable else f"[parse] {parse_error}"]
            try:
                thumbnail_html = self._build_thumbnail_html(artifact_data, code, mode=data.mode)
            except Exception as e:
                logger.warning(f"Thumbnail HTML build failed: {e}")
                thumbnail_html = None

        yield ToolProgressEvent(type="tool.progress", payload={"stage": "saving_artifact"})

        # Build content object (code is final — post-repair when repair ran)
        content: Dict[str, Any] = {
            "code": code,
            "visualization_ids": included_viz_ids,
            # Stored rows are never rewritten; this stamp tells every host which
            # runtime generation (design system, className semantics) to apply.
            **versions,
        }

        # Embedded files (generated images / uploaded images/PDFs) referenced by
        # <BowFile id=...>. Stored as {id, content_type, filename}; the frontend
        # resolves the bytes and injects them into ARTIFACT_DATA.files.
        if included_files:
            content["files"] = included_files

        # Add slides-specific content
        if data.mode == "slides" and preview_images:
            content["preview_images"] = preview_images

        if replace_content.get('sdk_version') == 1:
            content = {**content, 'sdk_version': 1,
                       'resource_requirements': replace_content.get('resource_requirements', {})}
        artifact.content = content
        if data.mode == "page" and render_clean:
            # Precompile the final code in the background so the first view can
            # skip in-browser Babel (app.services.artifact_precompile).
            from app.services.artifact_precompile import schedule_compile
            schedule_compile(content.get("code"))
        # The outcome is applied after the resources savepoint below
        # (finish_version): a failure there commits the version as failed,
        # and must not carry an "edited" write with it.
        if data.mode == "slides":
            final_status = "completed" if pptx_success else "failed"
            # Persist the executor error like page mode persists render errors,
            # so read_artifact and later repairs can see WHY the deck failed.
            if pptx_error:
                artifact.render_errors = [pptx_error]
        else:
            final_status = "completed" if render_clean else "failed"

        # Set pptx_path for slides mode
        if pptx_path:
            artifact.pptx_path = pptx_path

        # Persist screenshot and render errors for later retrieval (read_artifact)
        if screenshot_base64 or render_errors:
            artifact.screenshot_base64 = screenshot_base64
            artifact.render_errors = self.stored_render_errors(render_errors) or None

        resource_artifact_version_id = str(artifact.id)
        try:
            if data.resources and data.mode == "page" and render_clean:
                import os
                from app.services.artifact_resource_service import ArtifactResources, fail
                from app.schemas.artifact_resource_schema import ResourceChange
                from hashlib import sha256
                from datetime import datetime
                from sqlalchemy import update
                from app.models.artifact_resource import ArtifactResource
                from app.schemas.artifact_resource_schema import ResourceDefinition
                # Savepoint: a rejected definition rolls back only the resource
                # work, never the agent's shared session state.
                async with db.begin_nested():
                    resource_service = await ArtifactResources.open(db, str(artifact.artifact_id), user, organization.id, manage=True)
                    # Serialize with schema mutations. Rebuilding UI is not permission
                    # to silently migrate existing data or overwrite resource policies.
                    await db.execute(update(Artifact).where(Artifact.id == artifact.artifact_id).values(updated_at=datetime.utcnow()))
                    for definition in sorted(data.resources, key=lambda d: d.kind == 'ai'):
                        existing = await db.scalar(select(ArtifactResource).where(
                            ArtifactResource.artifact_id == artifact.artifact_id,
                            ArtifactResource.name == definition.name,
                        ))
                        if existing is not None:
                            if existing.deleted_at is not None:
                                fail('CONFLICT', f"Resource name '{definition.name}' belonged to a deleted resource and stays reserved so older versions never bind to new data. Choose a new name.")
                            expected = definition.model_dump()
                            if definition.kind == 'ai' and definition.model_id is None:
                                expected['model_id'] = existing.definition.get('model_id')
                            if expected != ResourceDefinition.model_validate(existing.definition).model_dump():
                                fail('CONFLICT', 'Resource already exists with a different definition. Read and explicitly update its schema or permissions before rebuilding.')
                            continue
                        await resource_service.configure(ResourceChange(action='create', definition=definition,
                            idempotency_key=f'create:{artifact.id}:{sha256(definition.name.encode()).hexdigest()[:32]}'))
                    requirements = {**artifact.content.get('resource_requirements', {}), **{
                        d.name: {'kind': d.kind, 'fields': {k: f.type for k, f in d.fields.items()}} for d in data.resources}}
                    artifact.content = {**artifact.content, 'sdk_version': 1, 'resource_requirements': requirements}
        except Exception as exc:
            failed = await db.get(ArtifactVersion, resource_artifact_version_id)
            if failed:
                failed.status = 'failed'
                await db.commit()
            from app.errors import AppError
            message = exc.message if isinstance(exc, AppError) else 'Resource definitions could not be applied. Check definitions and retry.'
            yield ToolEndEvent(type='tool.end', payload={'output': {'success': False}, 'observation': {'error': message}})
            return
        await finish_version(db, artifact, final_status)
        await db.commit()
        await db.refresh(artifact)

        if data.mode == "page" and thumbnail_html is not None and render_clean:
            # Generate thumbnail in background (for stored thumbnail, non-blocking)
            asyncio.create_task(
                self._generate_thumbnail_background(
                    artifact_id=str(artifact.id),
                    html_content=thumbnail_html,
                    mode=data.mode,
                )
            )
        elif preview_images:
            # For slides mode, use the first preview image as thumbnail
            first_preview = Path(__file__).parent.parent.parent.parent.parent / "uploads" / preview_images[0]
            if first_preview.exists():
                artifact.thumbnail_path = preview_images[0]
                await db.commit()

        # Slides mode that failed pptx execution (after bounded in-tool
        # repair): return a structured failure so the planner sees the real
        # error — mirror of the page-mode branch below. The artifact row is
        # persisted as status="failed" for debugging, but it is not presented
        # as a working deck.
        if data.mode == "slides" and not pptx_success:
            _error_msg = pptx_error or "unknown pptx execution error"
            slides_failure_observation: Dict[str, Any] = {
                "summary": (
                    f"Artifact '{data.title or 'Untitled'}' failed to build the presentation "
                    f"after {pptx_repair_attempts} in-tool repair attempt(s). "
                    f"Error: {_error_msg}"
                ),
                "error": {
                    "type": "pptx_execution_failed",
                    "message": _error_msg,
                    "repair_attempts": pptx_repair_attempts,
                    "remediation": (
                        "The python-pptx script does not execute. Fix the script yourself against the "
                        "exact error above and call create_artifact again with the corrected `code` "
                        "(nothing was persisted); simplify the deck if the error persists."
                    ),
                },
                "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
                "mode": data.mode,
                "resources": await resource_service.definitions() if data.resources and data.mode == "page" and render_clean else [],
            "visualization_count": len(visualizations),
                "visualization_ids": included_viz_ids,
                "render_errors": [_error_msg],
            }
            if warnings:
                slides_failure_observation["warnings"] = warnings
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
                        "error": f"PPTX execution failed: {_error_msg}",
                        "code_preview": {
                            "language": "python",
                            "code": code,
                            "collapsed_default": True,
                        },
                    },
                    "observation": slides_failure_observation,
                },
            )
            return

        # Page mode that failed render validation (after bounded in-tool
        # repair): return a structured failure so the planner sees the real
        # errors. The artifact row is persisted as status="failed" for
        # debugging, but it is not presented as a working dashboard.
        if data.mode == "page" and not render_clean:
            # A "[parse] ..." error came from the fast parse gate: the code
            # never reached a render, so report it as a syntax failure with
            # Babel's message (plus the bracket-balance hint when one applies).
            is_parse_failure = bool(render_errors) and all(e.startswith("[parse]") for e in render_errors)
            fatal_errors = self.fatal_render_errors(render_errors)
            first_error = fatal_errors[0] if fatal_errors else (render_errors[0] if render_errors else "unknown render error")
            # The browser names the symptom; say what to change.
            from app.ai.tools.implementations._artifact_refs import render_error_hint
            _fix_hint = None if is_parse_failure else render_error_hint(first_error)
            failure_observation: Dict[str, Any] = {
                "summary": (
                    f"Artifact '{data.title or 'Untitled'}' failed to parse (syntax error — "
                    f"nothing was rendered or persisted as working). {first_error}"
                    if is_parse_failure else
                    f"Artifact '{data.title or 'Untitled'}' failed render validation with "
                    f"{len(fatal_errors)} fatal error(s) after {repair_attempts} in-tool repair attempt(s). "
                    f"First error: {first_error}"
                ),
                "error": {
                    "type": "parse_error" if is_parse_failure else "render_validation_failed",
                    "message": first_error,
                    "render_errors": render_errors,
                    "repair_attempts": repair_attempts,
                    "remediation": (
                        (f"{_fix_hint} " if _fix_hint else "")
                        + "The code does not render. Fix it yourself against the exact error(s) above "
                        "and call create_artifact again with the corrected `code` (a failed create "
                        "persists nothing); simplify the layout if the errors persist."
                    ),
                },
                "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
                "mode": data.mode,
                "resources": await resource_service.definitions() if data.resources and data.mode == "page" and render_clean else [],
            "visualization_count": len(visualizations),
                "visualization_ids": included_viz_ids,
                "render_errors": render_errors,
            }
            if validation_unavailable:
                failure_observation["summary"] = first_error
                failure_observation["error"].update(
                    type="validation_unavailable",
                    remediation="Restore the server JSX compiler and retry creation.",
                )
            if warnings:
                failure_observation["warnings"] = warnings
            _model = runtime_ctx.get("model")
            if screenshot_base64 and allow_llm_see_data and _model and getattr(_model, "supports_vision", False):
                failure_observation["summary"] += ANON_PREVIEW_NOTE + STATIC_PREVIEW_NOTE
                failure_observation["images"] = [{
                    "data": screenshot_base64,
                    "media_type": "image/png",
                    "source_type": "base64",
                }]
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
                        "error": f"Render validation failed: {first_error}",
                        "code_preview": {
                            "language": "jsx",
                            "code": code,
                            "collapsed_default": True,
                        },
                    },
                    "observation": failure_observation,
                },
            )
            return

        output = CreateArtifactOutput(
            artifact_id=str(artifact.id),
            resource_artifact_id=str(artifact.artifact_id),
            code=code,
            mode=data.mode,
            title=data.title,
            version=artifact.version,
        ).model_dump()

        from app.ai.tools.artifact_verification import build_artifact_verification_hint
        from app.services.artifact_verification_policy import artifact_verification_available
        verification_hint = build_artifact_verification_hint(
            artifact_id=str(artifact.id), version=artifact.version, mode=data.mode, code=code,
            parameters=[p for v in visualizations for p in v.get("parameters", []) or []],
            available=await artifact_verification_available(runtime_ctx, str(artifact.id)),
        )
        output["verification_hint"] = verification_hint
        # False when the page was saved without being rendered (no usable
        # browser on this server): the chat card says so instead of a plain tick.
        render_checked = bool(screenshot_base64) if data.mode == "page" else None
        if render_checked is not None:
            output["render_checked"] = render_checked

        # Add UI preview fields (similar to read_artifact)
        code_lines = code.count('\n') + 1 if code else 0
        output["artifact_preview"] = {
            "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
            "title": data.title or "Untitled",
            "mode": data.mode,
            "version": artifact.version,
            "code_stats": {
                "chars": len(code),
                "lines": code_lines,
            },
            "visualization_ids": included_viz_ids,
            "resources": await resource_service.definitions() if data.resources and data.mode == "page" and render_clean else [],
            "visualization_count": len(visualizations),
        }
        # Code for collapsible toggle (collapsed by default in UI)
        output["code_preview"] = {
            "language": "jsx",
            "code": code,
            "collapsed_default": True,
        }

        # Build observation message
        if replace_source is not None:
            summary_msg = (
                f"Created v{artifact.version} of artifact '{artifact.title or 'Untitled'}' "
                f"with {len(code)} characters of code"
            )
        else:
            summary_msg = f"Created artifact '{data.title or 'Untitled'}' with {len(code)} characters of code"
        summary_msg += replace_fallback_note
        if data.mode == "slides":
            if pptx_repair_attempts:
                summary_msg += f". PPTX execution passed after {pptx_repair_attempts} in-tool repair attempt(s)."
            if preview_images:
                summary_msg += f" Generated {len(preview_images)} slide preview images."
            else:
                summary_msg += (
                    " The deck was built, but slide preview images could not be generated on this "
                    "server — the PPTX file is still downloadable."
                )
        elif data.mode == "page":
            if chart_errors:
                # Also without a screenshot: a render that broke off after the
                # charts warned still names them.
                summary_msg += ". " + self.chart_errors_warning(chart_errors)
            if not screenshot_base64:
                # The chart warning already ends its sentence.
                summary_msg += ("" if chart_errors else ".") + self.RENDER_UNCHECKED_NOTE
            elif chart_errors:
                pass  # the warning above replaces "Render validation passed"
            elif repair_attempts:
                summary_msg += f". Render validation passed after {repair_attempts} in-tool repair attempt(s)."
            else:
                summary_msg += ". Render validation passed."
            summary_msg += "".join(" " + e for e in render_errors if e.startswith("[ui-layout] "))
            console_warnings = [e for e in render_errors if e.startswith("[console.error]")]
            if console_warnings:
                summary_msg += f" {len(console_warnings)} non-fatal console error(s) were logged."

        # Screenshot attachment is gated on privacy + vision (the screenshot
        # shows the data); validation itself already ran unconditionally.
        _model = runtime_ctx.get("model")
        _attach_screenshot = bool(
            screenshot_base64 and allow_llm_see_data and _model and getattr(_model, "supports_vision", False)
        )
        if _attach_screenshot:
            summary_msg += " Screenshot of the rendered dashboard is attached — review it for visual correctness."
            summary_msg += ANON_PREVIEW_NOTE
            summary_msg += STATIC_PREVIEW_NOTE

        observation: Dict[str, Any] = {
            "summary": summary_msg,
            "verification_hint": verification_hint,
            "artifact_id": str(artifact.id),
                "resource_artifact_id": str(artifact.artifact_id),
            "mode": data.mode,
            "resources": await resource_service.definitions() if data.resources and data.mode == "page" and render_clean else [],
            "visualization_count": len(visualizations),
            "visualization_ids": included_viz_ids,
        }
        if render_checked is False:
            observation["render_checked"] = False
        if render_errors:
            observation["render_errors"] = render_errors
        if repair_attempts:
            observation["repair_attempts"] = repair_attempts
        if chart_errors:
            observation["chart_errors"] = output["chart_errors"] = chart_errors
        # Wiring contract unmet after the repair budget: the dashboard renders
        # but its param control(s) are dead — say so instead of shipping it
        # silently, so the planner can follow up with edit_artifact.
        if params_wiring_errors:
            observation["params_wired"] = False
            observation["params_wiring_errors"] = params_wiring_errors
            observation["summary"] = (
                summary_msg
                + " WARNING: declared query parameters are NOT wired to controls — "
                "selecting a value will not re-run the data. Fix with edit_artifact: "
                + params_wiring_errors[0]
            )

        # The planner is the one that can write a new query, so tell it when the
        # finished page reads a dataset the org row limit cut.
        partial_data = partial_data_used(visualizations, code) if data.mode == "page" else []
        if partial_data:
            observation["partial_data"] = partial_data
            observation["summary"] += partial_data_warning(partial_data)

        # Add preview screenshot for planner reflection (page mode)
        if _attach_screenshot:
            observation["images"] = [{
                "data": screenshot_base64,
                "media_type": "image/png",
                "source_type": "base64",
            }]

        # Add slides-specific info
        if data.mode == "slides":
            if preview_images:
                observation["preview_images"] = preview_images
                observation["slide_count"] = len(preview_images)
            if pptx_path:
                observation["pptx_path"] = pptx_path
            if pptx_repair_attempts:
                observation["repair_attempts"] = pptx_repair_attempts
            # Attach the first slide preview for planner reflection — same
            # privacy + vision gate as the page-mode screenshot (the preview
            # shows the data).
            _slides_preview_b64 = self._first_preview_base64(preview_images)
            if _slides_preview_b64 and allow_llm_see_data and _model and getattr(_model, "supports_vision", False):
                observation["summary"] += " First slide preview is attached — review it for visual correctness."
                observation["images"] = [{
                    "data": _slides_preview_b64,
                    "media_type": "image/png",
                    "source_type": "base64",
                }]

        if warnings:
            observation["warnings"] = warnings

        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": output,
                "observation": observation,
            }
        )

    def _trim_none(self, obj: Any) -> Any:
        """Remove None values and empty collections from nested structures."""
        try:
            if isinstance(obj, dict):
                out = {}
                for k, v in obj.items():
                    tv = self._trim_none(v)
                    if tv is None:
                        continue
                    if isinstance(tv, (dict, list)) and len(tv) == 0:
                        continue
                    out[k] = tv
                return out
            if isinstance(obj, list):
                items = [self._trim_none(v) for v in obj]
                return [v for v in items if not (v is None or (isinstance(v, (dict, list)) and len(v) == 0))]
            return obj
        except Exception:
            return obj

    def _build_slides_prompt(
        self,
        user_prompt: str,
        title: str | None,
        viz_profiles: List[Dict[str, Any]],
        instructions_context: str,
        report_title: str | None,
        allow_llm_see_data: bool,
        messages_context: str = "",
        image_count: int = 0,
        organization_settings: Any = None,
        files: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Build the prompt for generating slides using python-pptx code."""
        viz_json = json.dumps(viz_profiles, indent=2, default=str)

        # Embeddable art. Only images: python-pptx cannot place a PDF, and the
        # executor only loads image/* bytes, so advertising anything else would
        # promise an id that image() will reject.
        embeddable = [
            f for f in (files or [])
            if str(f.get("content_type") or "").startswith("image/")
        ]
        if embeddable:
            listed = "\n".join(
                f"  - {f['id']} — {f.get('filename') or 'image'}" for f in embeddable
            )
            embeddable_images = f"\n\n  Available image ids:\n{listed}"
        else:
            embeddable_images = (
                "\n\n  No images are attached to this deck — image_ids is empty. "
                "Build the design from shapes, color and type."
            )

        language_directive = build_language_directive(organization_settings)

        # Build attached images context
        images_context = ""
        if image_count > 0:
            images_context = f"\n**Attached Images:** {image_count} image(s) provided for visual reference. Use these to understand the design intent, branding, color schemes, or layout preferences the user wants to incorporate."

        return f"""Role: presentation author using python-pptx.{language_directive}
Generate python-pptx code to create a polished slide deck.

═══════════════════════════════════════════════════════════════════════════════
DECK CRAFT — decide this BEFORE writing any code
═══════════════════════════════════════════════════════════════════════════════

**1. Settle the storyline first.** Write the argument in one sentence: what
should the audience believe or do after seeing this? Every slide either
supports that sentence or gets cut. Then order slides so each earns the next.
The arc that works for analytical decks:

  1. Title — subject, audience, date.
  2. The headline — the single most important finding, stated outright. Do not
     save the conclusion for the end; executives read the first two slides.
  3. Evidence — one slide per supporting point, each with a chart.
  4. What changed / why — drivers, segments, root cause.
  5. So what — implications, risks, recommended actions.
  6. Appendix — detail, methodology, caveats.

  For a status or review deck, replace 2-5 with: where we are → what moved →
  what's blocked → what's next.

**2. Titles carry the message.** The title is the one line everyone reads.
Make it the finding, not the topic:
  - Weak:   "Revenue by Region"
  - Strong: "EMEA drove all of Q3 growth; every other region was flat"
A reader should page through titles alone and get the whole argument. If a
title could sit on any deck in any quarter, it is a label, not a takeaway.
Keep titles under ~12 words so they fit one line.

**3. One idea per slide.** If a slide needs "and" twice to explain, split it.
  - One chart per slide, unless two are being directly compared.
  - At most 5 bullets, at most 2 lines each, no sub-bullets.
  - No paragraphs. If prose is needed, the deliverable is a document, not a deck.
  - Numbers carry units and periods ("$4.2M, Q3" — not "4200000").
  - Put supporting detail in speaker notes via `slide.notes_slide`, not in
    shrunken body text.

**4. Never invent a number.** Every figure in a title or takeaway must match
what the chart shows. If the data does not support the claim, change the claim.

**5. Hold ONE visual system across the whole deck.** Pick a palette and stick
to it for every slide — same background family, same accent, same type scale,
same margins. A deck where slide 3 is light and slide 5 is dark, or where card
colors change without meaning, reads as broken no matter how good any single
slide is.

**6. A deck does NOT require data.** `visualizations` is often EMPTY — a topic,
narrative or announcement deck ("a deck about the 2026 World Cup") has no
charts at all, and that is a valid deck, not an error.

  - **Never index `visualizations[0]` without checking the list first.** On an
    empty list that raises IndexError and loses the whole deck. Guard every
    data-driven slide with `if visualizations:` and skip it otherwise.
  - With no data, carry the design with type, color, shapes and images: a
    full-bleed title, a section divider, a numbered-point layout, a quote, a
    stat stated as large type (only if the user supplied the number).
  - Do NOT invent charts, metrics or figures to fill the space. A confident
    typographic slide beats a fabricated bar chart.
  - Requested slide count is a hard constraint: "2 slides" means exactly 2.

═══════════════════════════════════════════════════════════════════════════════
AVAILABLE IN NAMESPACE (already provided — do not import)
═══════════════════════════════════════════════════════════════════════════════

Python-pptx classes and functions:
- Presentation, Inches, Pt, Emu, RGBColor
- PP_ALIGN, MSO_ANCHOR, MSO_SHAPE
- XL_CHART_TYPE, XL_LEGEND_POSITION
- CategoryChartData, ChartData

Note: Inches, Pt, Emu are functions, not methods.
   Use: Inches(1), Pt(24), Emu(914400)
   Not: 1.inches, 24.pt, value.inches

Data variables:
- visualizations: List[Dict] — each has 'title', 'columns', 'rows'
- report: Dict with 'id', 'title', 'theme'

Images (only present when the user attached or generated some):
- image_ids: List[str] — the embeddable image ids available to this deck
- image(file_id) -> stream — pass straight to add_picture. Returns a fresh
  stream per call, so the same image may be placed on several slides:
    pic = slide.shapes.add_picture(image(image_ids[0]), Inches(0), Inches(0),
                                   width=Inches(13.333))
  Cover the slide for a hero/background, or inset it in a content column.
  There is no filesystem access — `image()` is the only way to place art.
  When an image sits behind text, put the text on a solid-color band or panel
  drawn over the picture or the text becomes unreadable; send the picture to
  the back by inserting it first.{embeddable_images}

Use the public python-pptx API only. Never touch `_`-prefixed internals
(`_element`, `_spTree`, `fill._xPr`, raw lxml): the sandbox rejects any
private or dunder attribute and the deck fails to build.

Output:
- _pptx_output_path: str — path to save the presentation to

═══════════════════════════════════════════════════════════════════════════════
YOUR VISUALIZATIONS
═══════════════════════════════════════════════════════════════════════════════

{viz_json}

{"(Full sample data included above)" if allow_llm_see_data else "(Data samples hidden for privacy - use column names and row_count)"}

═══════════════════════════════════════════════════════════════════════════════
TASK
═══════════════════════════════════════════════════════════════════════════════

**Report Title:** {report_title or title or 'Presentation'}
**User Request:** {user_prompt}
{images_context}
{f"**Organization Instructions:** {instructions_context}" if instructions_context else ""}

═══════════════════════════════════════════════════════════════════════════════
PYTHON-PPTX QUICK REFERENCE
═══════════════════════════════════════════════════════════════════════════════

**Setup (16:9 widescreen):**
```python
prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
```

**Add blank slide with dark background:**
```python
slide = prs.slides.add_slide(prs.slide_layouts[6])  # Blank layout
background = slide.background
fill = background.fill
fill.solid()
fill.fore_color.rgb = RGBColor(15, 23, 42)  # slate-900
```

**Add text box:**
```python
txBox = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
tf = txBox.text_frame
tf.word_wrap = True
p = tf.paragraphs[0]
p.text = "Title Text"
p.font.size = Pt(44)
p.font.bold = True
p.font.color.rgb = RGBColor(255, 255, 255)
p.alignment = PP_ALIGN.CENTER
```

**Add bar chart (use this pattern for charts):**
```python
chart_data = CategoryChartData()
chart_data.categories = ['Q1', 'Q2', 'Q3', 'Q4']
chart_data.add_series('Revenue', (1.2, 1.5, 1.8, 2.1))

x, y, cx, cy = Inches(1), Inches(2), Inches(11), Inches(5)
chart = slide.shapes.add_chart(
    XL_CHART_TYPE.BAR_CLUSTERED, x, y, cx, cy, chart_data
).chart

# Style the chart
chart.has_legend = True
chart.legend.position = XL_LEGEND_POSITION.BOTTOM
chart.legend.include_in_layout = False
plot = chart.plots[0]
plot.has_data_labels = True
```

**Other chart types:**
- XL_CHART_TYPE.COLUMN_CLUSTERED - vertical bars
- XL_CHART_TYPE.LINE - line chart
- XL_CHART_TYPE.PIE - pie chart
- XL_CHART_TYPE.AREA - area chart

**Dark background (slate-900 = RGB(15, 23, 42)):**
```python
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_THEME_COLOR
background = slide.background
fill = background.fill
fill.solid()
fill.fore_color.rgb = RGBColor(15, 23, 42)
```

**Access visualization data** (only inside an `if visualizations:` guard — the
list is empty for a narrative deck):
```python
viz = visualizations[0]
# Each entry of viz['columns'] is a DICT, e.g. {{'field': 'Revenue', 'headerName': 'Revenue'}}.
# Extract the row keys from the 'field' values first:
fields = [c['field'] if isinstance(c, dict) else str(c) for c in viz['columns']]  # e.g. ['AlbumTitle', 'Revenue']
rows = viz['rows']        # list of dicts like {{'AlbumTitle': 'Greatest Hits', 'Revenue': 1500.0}}

# Get categories and values for a chart:
categories = [str(row.get(fields[0], '')) for row in rows]  # First column as labels
values = [float(row.get(fields[1]) or 0) for row in rows]   # Second column as values

# IMPORTANT: never pass a column dict itself to a text property or a row index —
# use fields[i] (a string like 'Revenue'): row[fields[1]] is row['Revenue']
```

═══════════════════════════════════════════════════════════════════════════════
DESIGN PHILOSOPHY - CREATE BEAUTIFUL, PROFESSIONAL SLIDES
═══════════════════════════════════════════════════════════════════════════════

**COLOR STRATEGY - Be Topic-Specific:**
Choose colors that feel designed for THIS topic. If your colors would work for any presentation, you haven't made specific enough choices.

Structure: One DOMINANT color (60-70% visual weight), 1-2 supporting tones, one accent.

Example palettes (pick one that fits the topic):
- **Midnight Executive**: Navy (0,31,63), Steel (119,136,153), Gold accent (212,175,55)
- **Forest & Moss**: Deep green (34,87,76), Sage (138,154,91), Cream (245,245,220)
- **Coral Energy**: Coral (255,127,80), Teal (0,128,128), Sand (244,232,214)
- **Ocean Depths**: Deep blue (0,51,102), Aqua (0,180,180), Pearl (240,248,255)
- **Sunset Warm**: Burgundy (128,0,32), Orange (255,140,0), Cream (255,253,240)
- **Modern Minimal**: Charcoal (54,69,79), Light gray (220,220,220), Teal accent (0,150,136)

**Layout variety — vary between slides:**
Every slide should have visual elements — charts, shapes, or decorative elements. Avoid text-only slides.

Vary layouts between:
- Two-column (text left, chart right or vice versa)
- Full-width chart with title above
- KPI cards in a row (3-4 metric boxes)
- Chart with callout boxes for key insights
- Split layout with accent shape dividers

**Typography:**
- Titles: 36-44pt bold, interesting positioning (not always centered)
- Body text: 18-24pt, left-aligned (avoid center-aligning body text)
- KPI numbers: 48-72pt bold for impact
- Use font color contrast: white on dark, dark on light accents

**VISUAL ELEMENTS TO ADD:**
- Accent shapes: rectangles, rounded rectangles for backgrounds
- Divider lines or shapes between sections
- Colored boxes behind KPI numbers
- Subtle shape overlays for visual interest

**Common mistakes to avoid:**
- Using `value.inches` instead of `Inches(value)` — Inches/Pt/Emu are functions.
- Repeating the same layout across slides — vary it.
- Center-aligning body text — use left alignment.
- Using only blue without topic-specific reasoning.
- Text-only slides without visual elements.
- Accent lines directly under titles (hallmark of generic slides).
- Cramming too much data — limit charts to top 8-10 items.
- Adding a chart without checking its rows first — `CategoryChartData` raises
  "chart data contains no categories" on an empty list and that failure loses
  the whole deck, not just the slide.

**Technical requirements:**
1. Define `generate_slides(visualizations, report)` returning a Presentation.
2. Use 16:9 widescreen: Inches(13.333) x Inches(7.5).
3. Create real charts with slide.shapes.add_chart() + CategoryChartData.
4. Use visualization data from the visualizations list. Read rows with
   `viz.get('rows', [])` and ALWAYS guard before charting:
   `if rows:` — build the chart; otherwise render the slide without it.
5. Margins: start shapes at Inches(0.75) to Inches(1) from edges.

**Rendering defects to prevent (these are what make a deck look broken):**
- **Charts on dark backgrounds render unreadable.** python-pptx defaults every
  chart label to near-black, which disappears on a dark slide. On a dark
  background set them explicitly — category and value tick labels, data
  labels, and the chart title:
  `chart.font.color.rgb = LIGHT` plus
  `chart.category_axis.tick_labels.font.color.rgb = LIGHT` and
  `chart.value_axis.tick_labels.font.color.rgb = LIGHT`.
  Pick series colors that contrast with the background too.
- **Content running off the slide.** The canvas is 7.5in tall. Keep every shape
  between Inches(0.4) and Inches(7.1) vertically, and inside Inches(0.75) from
  the left and right edges — a title at left=0 reads as a layout bug. Before
  emitting a card grid, check `top + height` for the LAST row fits.
- **Titles colliding with what follows.** A long title wraps to 2-3 lines. Give
  the title box enough height for the wrap and start the next element BELOW it;
  never overlap a subtitle, accent line or chart with the title block.

═══════════════════════════════════════════════════════════════════════════════
CHART CHECKLIST — verify each line against your code before you finish
═══════════════════════════════════════════════════════════════════════════════
1. SORTED. A ranked bar is sorted by value. A time axis is sorted ASCENDING (oldest → newest):
   `rows.slice().sort((a, b) => String(a.month).localeCompare(String(b.month)))` — never trust the row order.
2. TRIMMED. A ranked chart renders `.slice(0, 10)` (8–12 max) and its subtitle says so. The tail belongs in the table.
3. ONE COLOR. A single-series chart is ONE color: the theme's first palette entry, or t.colors.accent for the hero.
   Per-bar colors are only for highlighting ONE bar (the leader, the selected value) against the rest.
4. FORMATTED. Axis and label formatters use fmt(): `axisLabel: {{ formatter: v => fmt(v, {{ currency: true }}) }}`.
   Any proportion in a title, subtitle or cell comes from share(part, whole).
5. FITS. Horizontal bars need ~26px of height per bar (10 bars ≈ 300px). A legend gets its own row.
   Long category names get `axisLabel: {{ width: 110, overflow: 'truncate' }}`.

═══════════════════════════════════════════════════════════════════════════════
OUTPUT FORMAT - Example with Design Principles Applied
═══════════════════════════════════════════════════════════════════════════════

```python
def generate_slides(visualizations, report):
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Color palette - choose colors that fit the topic
    PRIMARY = RGBColor(0, 51, 102)      # Deep blue
    SECONDARY = RGBColor(0, 128, 128)   # Teal
    ACCENT = RGBColor(255, 140, 0)      # Orange accent
    BG_DARK = RGBColor(15, 23, 42)      # Dark background
    TEXT_LIGHT = RGBColor(255, 255, 255)
    TEXT_MUTED = RGBColor(148, 163, 184)

    def set_background(slide, color=BG_DARK):
        bg = slide.background
        fill = bg.fill
        fill.solid()
        fill.fore_color.rgb = color

    def add_accent_shape(slide, left, top, width, height, color):
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
        shape.fill.solid()
        shape.fill.fore_color.rgb = color
        shape.line.fill.background()
        return shape

    # ═══════════════════════════════════════════════════════════════
    # SLIDE 1: Title with accent shape
    # ═══════════════════════════════════════════════════════════════
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    set_background(slide)

    # Accent shape behind title
    add_accent_shape(slide, Inches(0), Inches(2.5), Inches(5), Inches(2.5), PRIMARY)

    title_box = slide.shapes.add_textbox(Inches(0.75), Inches(3), Inches(12), Inches(1.5))
    tf = title_box.text_frame
    p = tf.paragraphs[0]
    p.text = report.get('title', 'Presentation')
    p.font.size = Pt(48)
    p.font.bold = True
    p.font.color.rgb = TEXT_LIGHT

    # ═══════════════════════════════════════════════════════════════
    # SLIDE 2: KPI Cards Row (if we have numeric data)
    # ═══════════════════════════════════════════════════════════════
    if visualizations and visualizations[0].get('rows'):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        set_background(slide)

        viz = visualizations[0]
        rows = viz.get('rows', [])
        columns = viz.get('columns', [])

        # Create 3 KPI cards across the slide
        card_width = Inches(3.5)
        card_height = Inches(2.5)
        start_x = Inches(1)
        card_y = Inches(2.5)
        gap = Inches(0.5)

        for i, col in enumerate(columns[:3]):
            if i >= 3:
                break
            x = start_x + i * (card_width + gap)

            # Card background
            card = add_accent_shape(slide, x, card_y, card_width, card_height, PRIMARY)

            # Value (large number)
            val = rows[0].get(col, 0) if rows else 0
            val_box = slide.shapes.add_textbox(x + Inches(0.3), card_y + Inches(0.5), card_width - Inches(0.6), Inches(1.2))
            tf = val_box.text_frame
            p = tf.paragraphs[0]
            p.text = "{{:,.0f}}".format(float(val)) if isinstance(val, (int, float)) else str(val)
            p.font.size = Pt(36)
            p.font.bold = True
            p.font.color.rgb = TEXT_LIGHT

            # Label
            label_box = slide.shapes.add_textbox(x + Inches(0.3), card_y + Inches(1.7), card_width - Inches(0.6), Inches(0.6))
            tf = label_box.text_frame
            p = tf.paragraphs[0]
            p.text = col
            p.font.size = Pt(14)
            p.font.color.rgb = TEXT_MUTED

    # ═══════════════════════════════════════════════════════════════
    # SLIDE 3: Chart with title (different layout)
    # ═══════════════════════════════════════════════════════════════
    if visualizations:
        viz = visualizations[0]
        columns = viz.get('columns', [])
        rows = viz.get('rows', [])

        if len(columns) >= 2 and rows:
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            set_background(slide)

            # Title on left side
            title_box = slide.shapes.add_textbox(Inches(0.75), Inches(0.5), Inches(5), Inches(1))
            tf = title_box.text_frame
            p = tf.paragraphs[0]
            p.text = viz.get('title', 'Data Analysis')
            p.font.size = Pt(32)
            p.font.bold = True
            p.font.color.rgb = TEXT_LIGHT

            # Extract data
            col_label = columns[0]
            col_value = columns[1]
            categories = [str(row.get(col_label, ''))[:20] for row in rows[:8]]
            values = [float(row.get(col_value, 0) or 0) for row in rows[:8]]

            # Chart (full width below title)
            chart_data = CategoryChartData()
            chart_data.categories = categories
            chart_data.add_series(col_value, tuple(values))

            chart = slide.shapes.add_chart(
                XL_CHART_TYPE.BAR_CLUSTERED,
                Inches(0.75), Inches(1.5), Inches(11.833), Inches(5.5),
                chart_data
            ).chart
            chart.has_legend = False

    return prs

# Execute and save
prs = generate_slides(visualizations, report)
prs.save(_pptx_output_path)
```

Create a beautiful, varied presentation following these design principles. Each slide should look DIFFERENT from the others. Use visual elements, accent shapes, and thoughtful color choices:"""

    def _build_page_system_prompt(self, *, ui: bool | None = None) -> str:
        """Shared cacheable data-app guidance and runtime API contract."""
        from app.ai.agents.planner.artifact_sdk_reference import ARTIFACT_SDK_REFERENCE
        from app.ai.agents.planner.artifact_ui_reference import UI_REFERENCE
        from app.ai.agents.planner.data_app_authoring import CORRECTNESS, DATA_APP_AUTHORING, INTERACTIONS

        if ui is None:
            ui = new_pages_use_ui()
        shared = (SANDBOX_RUNTIME_PROMPT, ARTIFACT_SDK_REFERENCE)
        if ui:
            return "\n\n".join((UI_REFERENCE, INTERACTIONS, CORRECTNESS, *shared))
        return "\n\n".join((DATA_APP_AUTHORING, *shared))

    def _build_page_prompt(
        self,
        user_prompt: str,
        title: str | None,
        viz_profiles: List[Dict[str, Any]],
        instructions_context: str,
        report_title: str | None,
        allow_llm_see_data: bool,
        messages_context: str = "",
        image_count: int = 0,
        organization_settings: Any = None,
        files: Optional[List[Dict[str, Any]]] = None,
        identity_context: str = "",
        prior_code: str = "",
    ) -> str:
        """Build the dynamic user prompt for page/dashboard generation.

        Static reference material lives in _build_page_system_prompt (cached
        as the system prompt); this carries only per-call state.
        """
        viz_json = json.dumps(viz_profiles, indent=2, default=str)

        # Rebuild baseline: the report's current artifact code. A rebuild is
        # not a blank slate — everything the request doesn't name must survive.
        prior_code_block = ""
        if prior_code:
            _clipped = prior_code[:30000]
            _truncation_note = ""
            if len(prior_code) > 30000:
                _truncation_note = (
                    f"\nNOTE: the baseline below is TRUNCATED at 30,000 of {len(prior_code)} "
                    "characters. Preserve everything visible; for the truncated remainder, use "
                    "the YOUR VISUALIZATIONS list to ensure every viz still gets a section — do "
                    "not invent content for parts you cannot see, and do not drop their vizs.\n"
                )
            prior_code_block = (
                "\n**REBUILD OVER EXISTING ARTIFACT — PRESERVE BY DEFAULT:** this report already "
                "has a dashboard; its current code is below. You are rebuilding it, not starting "
                "fresh. Reproduce EVERYTHING the request does not explicitly change — the same "
                "charts, layout structure, styling, titles, and filters — and apply only the "
                "requested changes on top. Do not drop, restyle, or reorganize anything the user "
                "didn't name.\n" + _truncation_note + "\n```jsx\n" + _clipped + "\n```\n"
            )

        # Server-side query parameters: when any viz declares them, the
        # dashboard must wire controls through useParams() (not useFilters).
        params_directive = ""
        _param_profiles = [
            (p.get("title") or p.get("id"), p.get("parameters"))
            for p in viz_profiles if p.get("parameters")
        ]
        if _param_profiles:
            _lines = "\n".join(
                f"  - {title}: " + ", ".join(
                    f"{d.get('name')} ({d.get('type', 'string')}, {d.get('source', 'input')})"
                    for d in decls
                )
                for title, decls in _param_profiles
            )
            params_directive = (
                "\n**Server-side query parameters (MANDATORY UI):** these visualizations' queries "
                "declare parameters — the platform re-runs them at the data source when a value "
                "changes (see useParams() in the runtime reference):\n" + _lines + "\n"
                "Rules: render ONE control per unique param name (same name across queries = one "
                "control driving all of them) wired to useParams().setParam(name, value); an "
                "optional param gets an 'All' choice that sets null; identity-source params get NO "
                "input — show a small 'scoped to you' badge; show a subtle loading state while "
                "useParams().loading is true, and ALWAYS render useParams().error when set (a "
                "small banner/toast) — a failed re-run must never look like a stale table. "
                "Do NOT emulate these with useFilters/client-side "
                "filtering — the fresh rows arrive through useArtifactData() automatically. "
                "A control's choice list must be STABLE: populate it from useParamOptions(name) "
                "(declared options / options-source query, host-resolved) — NEVER derive choices "
                "from the rows that control filters, or selecting a value collapses the list to "
                "the current selection. Bind option.value into setParam — never the label. "
                "A list-typed param renders as a MULTI-select (or checkable list) that submits "
                "an ARRAY of option.value entries; empty selection = null (All). "
                "Every OTHER param type (string/number/date/id) holds ONE value and MUST use a "
                "single-choice control — `<FilterSelect single selected={[values.name]} "
                "onChange={arr => setParam('name', arr[0] ?? null)} />` — never a multi-select "
                "read through `selected[0]`: with the default multi-select, picking a second "
                "option only appends a checkbox and the param never changes.\n"
            )

        language_directive = build_language_directive(organization_settings)

        # Build attached images context
        images_context = ""
        if image_count > 0:
            images_context = f"\n**Attached Images:** {image_count} image(s) provided for visual reference. Use these to understand the design intent, branding, color schemes, or layout preferences the user wants to incorporate."

        # Build embedded-files context (generated images / uploaded images or PDFs).
        # These are rendered via the <BowFile> sandbox component by file id.
        files_context = ""
        if files:
            lines = [
                f'- id="{f["id"]}"  type={f.get("content_type", "")}  name={f.get("filename", "")}'
                for f in files
            ]
            files_context = (
                "\n**Embedded Files (render with `<BowFile>`):** You MUST place each of these "
                "files in the layout using `<BowFile id=\"<id>\" />` (see the BowFile entry in the "
                "sandbox runtime docs). Images render inline; PDFs render in a viewer. Do NOT inline "
                "base64 and do NOT use a raw <img src>. Available files:\n" + "\n".join(lines)
            )

        # Note: Previous artifact code is now available via observation context (from create_artifact/read_artifact)
        # The planner can call read_artifact if needed to load previous code into context

        return f"""═══════════════════════════════════════════════════════════════════════════════
Design request (primary specification — takes precedence when it conflicts with reference defaults)
═══════════════════════════════════════════════════════════════════════════════

**Report Title:** {report_title or title or 'Dashboard'}
**User Request:** {user_prompt}
{images_context}
{files_context}
{params_directive}
{f"**Organization Instructions:**{chr(10)}{instructions_context}" if instructions_context else ""}
{identity_context}
{f"**Conversation History:**{chr(10)}{messages_context}" if messages_context else ""}
{prior_code_block}
{language_directive}

If the user specified a theme, layout, colors, or style above — follow that exactly.
If the user did not specify styling, use the design guidance from the reference instructions.

YOUR VISUALIZATIONS:

{viz_json}

{"(Sample data included above — rows are a sample capped at 100. row_count is the query's real size; at runtime the page receives loaded_row_count rows; truncated: true means that is only part of the result)" if allow_llm_see_data else "(Data samples hidden for privacy - use column names and row_count to understand the data structure)"}

Now create the dashboard:"""

    async def _build_file_datauris(self, db, included_files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Read embedded files from disk and return them as data: URIs.

        Shared with the PDF export path — see _artifact_images.build_file_datauris.
        """
        from ._artifact_images import build_file_datauris

        return await build_file_datauris(db, included_files)

    @staticmethod
    def _organization_brand(organization, organization_settings) -> Optional[dict]:
        """The organization's branding for a new dashboard, or None when
        Settings → Branding does not apply it to dashboards."""
        try:
            from app.services.artifact_brand import brand_for_artifacts
            config = getattr(organization_settings, "config", None) or {}
            return brand_for_artifacts(
                config, str(organization.id) if organization is not None else None,
                has_logo=bool((config.get("general") or {}).get("icon_key")),
            )
        except Exception:
            return None

    def _build_prompt(
        self,
        user_prompt: str,
        title: str | None,
        mode: str,
        viz_profiles: List[Dict[str, Any]],
        instructions_context: str,
        report_title: str | None,
        allow_llm_see_data: bool,
        messages_context: str = "",
        image_count: int = 0,
        organization_settings: Any = None,
        files: Optional[List[Dict[str, Any]]] = None,
        identity_context: str = "",
        prior_code: str = "",
    ) -> str:
        """Build the prompt for generating artifact code. Dispatches to mode-specific builders."""
        if mode == "slides":
            return self._build_slides_prompt(
                user_prompt=user_prompt,
                title=title,
                viz_profiles=viz_profiles,
                instructions_context=instructions_context,
                report_title=report_title,
                allow_llm_see_data=allow_llm_see_data,
                messages_context=messages_context,
                image_count=image_count,
                organization_settings=organization_settings,
                files=files,
            )
        return self._build_page_prompt(
            user_prompt=user_prompt,
            title=title,
            viz_profiles=viz_profiles,
            instructions_context=instructions_context,
            report_title=report_title,
            allow_llm_see_data=allow_llm_see_data,
            messages_context=messages_context,
            image_count=image_count,
            organization_settings=organization_settings,
            files=files,
            identity_context=identity_context,
            prior_code=prior_code,
        )

    def _extract_code(self, response: str, mode: str = "page") -> str:
        """Extract the code from the LLM response.

        For 'page' mode: Extract React code from <script type="text/babel"> tags
        For 'slides' mode: Extract python-pptx code from python code blocks
        """
        if mode == "slides":
            return self._extract_slides_python(response)

        # Dashboard mode - extract React code from script tags
        start_marker = "<script type=\"text/babel\">"
        end_marker = "</script>"

        start_idx = response.find(start_marker)
        if start_idx == -1:
            # Try alternative markers
            start_marker = "<script type='text/babel'>"
            start_idx = response.find(start_marker)

        if start_idx != -1:
            end_idx = response.find(end_marker, start_idx)
            if end_idx != -1:
                code = response[start_idx:end_idx + len(end_marker)]
                return self._sanitize_code(self._ensure_app_wrapper(code))

        # If no script tags found, wrap the response
        code = response.strip()
        if not code.startswith("<script"):
            code = f'<script type="text/babel">\n{code}\n</script>'

        return self._sanitize_code(self._ensure_app_wrapper(code))

    @staticmethod
    def _sanitize_code(code: str) -> str:
        """Fix common LLM code generation artifacts deterministically."""
        import re

        # Fix double-brace pattern: function App() {\n{ ... }\n}
        # The LLM sometimes wraps the function body in an extra block scope.
        # Match: function App() {\n{ at the start, and }\n} at the end (before render call)
        code = re.sub(
            r'(function\s+\w+\s*\([^)]*\)\s*\{)\s*\n\s*\{',
            r'\1',
            code,
        )
        # Remove the matching trailing extra }
        # Look for }\n}\n before ReactDOM.createRoot
        code = re.sub(
            r'\}\s*\n\s*\}\s*\n(\s*ReactDOM\.createRoot)',
            r'}\n\1',
            code,
        )

        return code

    @staticmethod
    def _ensure_app_wrapper(code: str) -> str:
        """Ensure code has a proper App component wrapper.

        LLM sometimes outputs bare return statements outside a function.
        Detect and fix by wrapping the inner code in function App() + ReactDOM.createRoot.
        """
        import re

        # Check if code already has an App function/component
        if re.search(r'function\s+App\s*\(', code) or re.search(r'(?:const|let|var)\s+App\s*=', code):
            return code
        # A page that mounts itself, or exports its root under another name
        # (`export default ArtistDashboard`), already has a component: wrapping
        # it inside a new App that returns nothing would render a blank page.
        from app.ai.tools.implementations._artifact_refs import _MOUNTS_RE, exported_root
        if _MOUNTS_RE.search(code) or exported_root(code):
            return code

        # Extract inner code between script tags
        inner_match = re.search(
            r'<script\s+type=["\']text/babel["\']>\s*([\s\S]*?)\s*</script>',
            code
        )
        if not inner_match:
            return code

        inner = inner_match.group(1).strip()

        # Strip any existing broken ReactDOM.createRoot/render calls
        inner = re.sub(r'ReactDOM\.createRoot\(.*?\)\.render\(.*?\);?\s*$', '', inner, flags=re.DOTALL).strip()

        logger.warning("_ensure_app_wrapper: LLM output missing function App() wrapper — auto-wrapping")

        wrapped = (
            '<script type="text/babel">\n'
            'function App() {\n'
            f'{inner}\n'
            '}\n'
            "ReactDOM.createRoot(document.getElementById('root')).render(<App />);\n"
            '</script>'
        )
        return wrapped

    def _extract_slides_python(self, response: str) -> str:
        """Extract python-pptx code for slides mode."""
        import re

        # Try to find Python code block
        python_match = re.search(r'```python\s*([\s\S]*?)```', response)
        if python_match:
            return python_match.group(1).strip()

        # Try generic code block
        code_match = re.search(r'```\s*([\s\S]*?)```', response)
        if code_match:
            return code_match.group(1).strip()

        # Look for function definition as start marker
        func_start = response.find('def generate_slides')
        if func_start != -1:
            # Find the prs.save() call at the end
            save_end = response.rfind('prs.save(')
            if save_end != -1:
                # Include the full save line
                end_idx = response.find(')', save_end)
                if end_idx != -1:
                    return response[func_start:end_idx + 1].strip()
            return response[func_start:].strip()

        # Fallback: return the response as-is
        return response.strip()
