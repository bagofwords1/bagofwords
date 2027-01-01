import asyncio
import logging
import re
from collections import defaultdict as _defaultdict
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from lxml import html as lxml_html

from app.dependencies import get_async_db, get_current_organization
from app.core.auth import current_user as current_user_dep
from app.core.permissions_decorator import requires_permission
from app.errors import AppError, ErrorCode

from app.models.user import User
from app.models.organization import Organization
from app.models.artifact import ArtifactVersion as ArtifactModel
from app.models.artifact import Artifact as ArtifactParent
from app.models.visualization import Visualization
from app.models.query import Query
from app.models.report import Report as ReportModel
from app.schemas.artifact_schema import (
    ArtifactSchema,
    ArtifactListSchema,
    ArtifactCreate,
    ArtifactUpdate,
    check_artifact_content,
)
# new_artifact is aliased: `new_artifact` is a local row variable in this module
from app.services.artifact_service import ArtifactService, new_artifact as new_artifact_row, new_version
from app.services.artifact_codegen import (
    generate_echart_option_code,
    generate_section_jsx,
    generate_table_jsx,
    generate_scaffold,
    inject_section_into_code,
    is_table_type,
    remove_injected_section,
    restore_removed_viz_references,
    stub_out_viz_references,
)  # noqa: F401 — some used only in the scaffold (no-artifact) path
from app.services.pptx_export_service import PptxExportService

logger = logging.getLogger(__name__)


from app.services.artifact_ui import prepare_browser_page

from app.routes.company_content import require_stored_company_content

router = APIRouter(prefix="/artifacts", tags=["artifacts"])
service = ArtifactService()


async def _guard_rendered_artifact_for_viewer(db, artifact, current_user) -> None:
    """Refuse a rendered artifact export (PPTX, slide previews) to a non-owner
    when the report's snapshot is withheld.

    These renders bake in the shared Step.data snapshot from generation time;
    the `allow_public` visibility gate lets shared/internal/public viewers
    reach them, but in viewer-identity mode on user-scoped connections that
    snapshot is credential-differentiated creator data a viewer must not get.
    The owner keeps access to their own render.
    """
    from app.services.viewer_data_policy import report_snapshot_withheld

    report = await db.get(ReportModel, artifact.report_id) if artifact.report_id else None
    if report is None:
        return
    if current_user is not None and str(report.user_id) == str(current_user.id):
        return
    if await report_snapshot_withheld(db, str(report.id)):
        raise AppError.forbidden(
            ErrorCode.ACCESS_DENIED,
            "This dashboard runs with your credentials — open it and run to see your own data",
        )


def _get_text_content(element) -> str:
    """Extract text content from an lxml element, stripping tags."""
    if element is None:
        return ""
    return " ".join(element.text_content().split()).strip()


def _has_class(element, class_name: str) -> bool:
    """Check if element has a specific class."""
    classes = element.get("class", "")
    return class_name in classes.split()


def _parse_slides_from_html(html_code: str) -> List[Dict[str, Any]]:
    """Parse HTML slides code to extract slide structure for PPTX export.

    Uses structured pptx-* CSS classes for reliable extraction.
    Falls back to heuristic parsing for older slides.
    """
    slides = []

    try:
        doc = lxml_html.fromstring(html_code)
    except Exception:
        return []

    # Find all slide sections
    slide_elements = doc.xpath('//section[contains(@class, "slide")]')

    for slide_el in slide_elements:
        slide_num = slide_el.get("data-slide", "0")
        slide_type = slide_el.get("data-type", "")  # New: explicit type from data attribute
        slide_data: Dict[str, Any] = {"type": slide_type or "text"}

        # === PPTX-CLASS BASED EXTRACTION (preferred) ===

        # Title (pptx-title class)
        title_el = slide_el.xpath('.//*[contains(@class, "pptx-title")]')
        if title_el:
            slide_data["title"] = _get_text_content(title_el[0])
            if not slide_type:
                slide_data["type"] = "title"

        # Heading (pptx-heading class)
        heading_el = slide_el.xpath('.//*[contains(@class, "pptx-heading")]')
        if heading_el and "title" not in slide_data:
            slide_data["title"] = _get_text_content(heading_el[0])

        # Subtitle (pptx-subtitle class)
        subtitle_el = slide_el.xpath('.//*[contains(@class, "pptx-subtitle")]')
        if subtitle_el:
            slide_data["subtitle"] = _get_text_content(subtitle_el[0])

        # Metrics (pptx-metric class)
        metric_els = slide_el.xpath('.//*[contains(@class, "pptx-metric")]')
        if metric_els:
            if not slide_type:
                slide_data["type"] = "metrics"
            metrics = []
            for metric_el in metric_els[:4]:
                value_el = metric_el.xpath('.//*[contains(@class, "pptx-metric-value")]')
                label_el = metric_el.xpath('.//*[contains(@class, "pptx-metric-label")]')
                change_el = metric_el.xpath('.//*[contains(@class, "pptx-metric-change")]')
                metrics.append({
                    "value": _get_text_content(value_el[0]) if value_el else "",
                    "label": _get_text_content(label_el[0]) if label_el else "",
                    "change": _get_text_content(change_el[0]) if change_el else None,
                })
            slide_data["metrics"] = metrics

        # Bullets (pptx-bullet class)
        bullet_els = slide_el.xpath('.//*[contains(@class, "pptx-bullet")]')
        if bullet_els:
            if not slide_type and slide_data["type"] == "text":
                slide_data["type"] = "bullets"
            bullets = [_get_text_content(b) for b in bullet_els[:8]]
            bullets = [b for b in bullets if b and len(b) > 2]
            if bullets:
                slide_data["bullets"] = bullets

        # Insight (pptx-insight class)
        insight_el = slide_el.xpath('.//*[contains(@class, "pptx-insight")]')
        if insight_el:
            slide_data["insight"] = _get_text_content(insight_el[0])

        # Code (pptx-code class)
        code_els = slide_el.xpath('.//*[contains(@class, "pptx-code")]')
        if code_els:
            if not slide_type and slide_data["type"] == "text":
                slide_data["type"] = "code"
            code_snippets = [_get_text_content(c) for c in code_els[:3]]
            slide_data["code_snippets"] = code_snippets

        # Chart placeholder (pptx-chart class)
        chart_el = slide_el.xpath('.//*[contains(@class, "pptx-chart")]')
        if chart_el:
            if not slide_type and slide_data["type"] == "text":
                slide_data["type"] = "chart"
            slide_data["chartType"] = chart_el[0].get("data-chart-type", "bar")
            slide_data["vizId"] = chart_el[0].get("data-viz-id", None)

        # === FALLBACK: HEURISTIC EXTRACTION (for older slides without pptx-* classes) ===

        if "title" not in slide_data:
            # Try h1 or h2
            h1_el = slide_el.xpath('.//h1')
            h2_el = slide_el.xpath('.//h2')
            if h1_el:
                slide_data["title"] = _get_text_content(h1_el[0])
                if slide_num == "0" and not slide_type:
                    slide_data["type"] = "title"
            elif h2_el:
                slide_data["title"] = _get_text_content(h2_el[0])

        if "subtitle" not in slide_data and slide_data.get("type") == "title":
            # Look for subtitle in p tags with slate/muted styling
            p_els = slide_el.xpath('.//p[contains(@class, "text-slate") or contains(@class, "text-2xl") or contains(@class, "text-xl")]')
            if p_els:
                subtitle = _get_text_content(p_els[0])
                if subtitle and len(subtitle) > 5:
                    slide_data["subtitle"] = subtitle

        # Fallback: metrics from large text elements
        if "metrics" not in slide_data:
            value_els = slide_el.xpath('.//*[contains(@class, "text-5xl") or contains(@class, "text-6xl") or contains(@class, "text-4xl")]')
            if len(value_els) >= 2:
                if not slide_type:
                    slide_data["type"] = "metrics"
                metrics = []
                for val_el in value_els[:4]:
                    value = _get_text_content(val_el)
                    # Try to find sibling label
                    parent = val_el.getparent()
                    label_el = parent.xpath('.//*[contains(@class, "text-slate") or contains(@class, "text-sm")]') if parent is not None else []
                    label = _get_text_content(label_el[0]) if label_el else ""
                    metrics.append({"value": value, "label": label})
                slide_data["metrics"] = metrics

        # Fallback: bullets from li elements
        if "bullets" not in slide_data:
            li_els = slide_el.xpath('.//li')
            if li_els and slide_data["type"] == "text":
                slide_data["type"] = "bullets"
                bullets = [_get_text_content(li) for li in li_els[:8]]
                bullets = [b for b in bullets if b and len(b) > 2]
                if bullets:
                    slide_data["bullets"] = bullets

        # Fallback: code from pre elements
        if "code_snippets" not in slide_data:
            pre_els = slide_el.xpath('.//pre')
            if pre_els:
                if slide_data["type"] == "text":
                    slide_data["type"] = "code"
                code_snippets = [_get_text_content(p) for p in pre_els[:3]]
                slide_data["code_snippets"] = code_snippets

        # Fallback: text content from paragraphs
        if slide_data["type"] == "text" and "text" not in slide_data:
            p_els = slide_el.xpath('.//p')
            if p_els:
                paragraphs = [_get_text_content(p) for p in p_els[:5]]
                paragraphs = [p for p in paragraphs if p and len(p) > 10]
                if paragraphs:
                    slide_data["text"] = '\n\n'.join(paragraphs)[:800]

        slides.append(slide_data)

    return slides


# Keys in artifact.content that only the server writes (rendered slide
# previews are read back from disk by path). Client payloads never set them.
_SERVER_OWNED_CONTENT_KEYS = ("preview_images",)


def _without_server_owned_keys(content: Optional[dict], keep_from: Optional[dict] = None) -> Optional[dict]:
    if content is None:
        return None
    cleaned = {k: v for k, v in content.items() if k not in _SERVER_OWNED_CONTENT_KEYS}
    for key in _SERVER_OWNED_CONTENT_KEYS:
        if keep_from and key in keep_from:
            cleaned[key] = keep_from[key]
    return cleaned


@router.post("", response_model=ArtifactSchema)
@requires_permission('update_reports')
async def create_artifact(
    payload: ArtifactCreate,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Create a new artifact for a report."""
    # The report comes from the body, so the decorator can't scope it: the
    # caller must own a report in this organization.
    report = (await db.execute(
        select(ReportModel).where(
            ReportModel.id == str(payload.report_id),
            ReportModel.organization_id == str(organization.id),
            ReportModel.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if report is None or str(report.user_id) != str(current_user.id):
        raise HTTPException(status_code=404, detail="Report not found")
    payload = payload.model_copy(update={"content": _without_server_owned_keys(payload.content)})
    artifact = await service.create(
        db,
        payload,
        user_id=current_user.id,
        organization_id=organization.id,
    )
    return ArtifactSchema.model_validate(artifact)


class DocEditPayload(PydanticBaseModel):
    """User-initiated doc edit from the frontend editor (owner only)."""
    markdown: str
    title: Optional[str] = None


@router.post("/{artifact_id}/doc_edit", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('update_reports', model=ArtifactModel, owner_only=True)
async def edit_doc_content(
    artifact_id: str,
    payload: DocEditPayload,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Save a new version of a document artifact (mode='doc') edited by its owner.

    Rejected while an agent run is in progress on the report (write conflict
    guard) and when the markdown embeds invalid visualization placeholders.
    """
    artifact = await service.create_doc_version(
        db,
        artifact_id=artifact_id,
        markdown=payload.markdown,
        title=payload.title,
        user_id=str(current_user.id),
        organization_id=str(organization.id),
    )
    return ArtifactSchema.model_validate(artifact)


async def _attach_allow_popups(db: AsyncSession, version, schema: ArtifactSchema) -> None:
    """Set the iframe sandbox flag from the parent Artifact. Done here, not via a
    column_property on the version, so the subquery never rides on every
    ArtifactVersion SELECT (that breaks against pre-migration corpus schemas)."""
    parent = await db.get(ArtifactParent, str(version.artifact_id))
    schema.allow_popups = bool(getattr(parent, "allow_popups", False))


@router.get("/{artifact_id}", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('view_reports', model=ArtifactModel, owner_only=True, allow_public=True)
async def get_artifact(
    request: Request,
    response: Response,
    artifact_id: str,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Get an artifact by ID."""
    artifact = await service.get(db, artifact_id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")
    schema = ArtifactSchema.model_validate(artifact)
    prepare_browser_page(schema, request, response)
    await _attach_allow_popups(db, artifact, schema)
    return schema


@router.get("/report/{report_id}", dependencies=[Depends(require_stored_company_content)], response_model=List[ArtifactListSchema])
@requires_permission('view_reports', model=ReportModel, owner_only=True, allow_public=True)
async def list_artifacts_by_report(
    report_id: str,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """List all artifacts for a report."""
    artifacts = await service.list_by_report(
        db,
        report_id,
        organization_id=str(organization.id) if organization else None,
    )
    return [ArtifactListSchema.model_validate(a) for a in artifacts]


@router.get("/report/{report_id}/latest", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('view_reports', model=ReportModel, owner_only=True, allow_public=True)
async def get_latest_artifact(
    request: Request,
    response: Response,
    report_id: str,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Get the latest artifact for a report."""
    artifact = await service.get_latest_by_report(db, report_id)
    if not artifact:
        raise HTTPException(status_code=404, detail="No artifacts found for this report")
    schema = ArtifactSchema.model_validate(artifact)
    prepare_browser_page(schema, request, response)
    await _attach_allow_popups(db, artifact, schema)
    return schema


async def _assert_may_write_version(db, version_id: str, user) -> None:
    """Owning a version (or its conversation) is not enough to change a
    shared dashboard: its editor must still be one (collab01)."""
    from app.models.artifact import ArtifactVersion
    from app.services.dashboard_access import assert_may_write

    version = await db.get(ArtifactVersion, str(version_id))
    if version is not None:
        await assert_may_write(db, version.artifact_id, str(user.id))


@router.patch("/{artifact_id}", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('update_reports', model=ArtifactModel, owner_only=True)
async def update_artifact(
    artifact_id: str,
    payload: ArtifactUpdate,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Update an existing artifact."""
    await _assert_may_write_version(db, artifact_id, current_user)
    if payload.content is not None:
        existing = await service.get(db, artifact_id)
        if existing is not None:
            try:
                check_artifact_content(existing.mode, payload.content)
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))
        payload = payload.model_copy(update={
            "content": _without_server_owned_keys(payload.content, keep_from=(existing.content if existing else None)),
        })
    artifact = await service.update(db, artifact_id, payload)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")
    return ArtifactSchema.model_validate(artifact)


@router.delete("/{artifact_id}", dependencies=[Depends(require_stored_company_content)])
@requires_permission('delete_reports', model=ArtifactModel, owner_only=True)
async def delete_artifact(
    artifact_id: str,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Delete ONE VERSION (`artifact_id` is an ArtifactVersion id; soft).
    The dashboard goes with its last version, and nothing else is touched:
    no unpublish, no schedule. To delete a dashboard, use
    `DELETE /artifacts/{dashboard_id}/dashboard` (routes/dashboard.py)."""
    await _assert_may_write_version(db, artifact_id, current_user)
    success = await service.delete(db, artifact_id)
    if not success:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")
    return {"status": "deleted"}


@router.post("/{artifact_id}/duplicate", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('update_reports', model=ArtifactModel, owner_only=True)
async def duplicate_artifact(
    artifact_id: str,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Duplicate an artifact to make it the latest (default) version."""
    original = await service.get(db, artifact_id)
    artifact = await service.duplicate(db, artifact_id, user_id=current_user.id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")
    # Silent session event: the user reverted the report to an earlier artifact
    # version (same ledger as model changes / file uploads).
    from types import SimpleNamespace
    from app.services.session_event_service import SessionEventService
    from app.ai.context.session_events import ARTIFACT_VERSION_REVERTED
    await SessionEventService.emit_safe(
        db, report=SimpleNamespace(id=str(artifact.report_id)),
        kind=ARTIFACT_VERSION_REVERTED, user=current_user,
        meta={"title": artifact.title,
              "from_version": getattr(original, "version", None),
              "new_version": artifact.version,
              "source_artifact_id": str(artifact_id)},
        target_type="artifact", target_id=str(artifact.id),
    )
    return ArtifactSchema.model_validate(artifact)


@router.get("/{artifact_id}/export/pptx", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=ArtifactModel, owner_only=True, allow_public=True)
async def export_artifact_pptx(
    artifact_id: str,
    request: Request,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Export a slides artifact as PowerPoint (PPTX)."""
    import os as _os
    from fastapi.responses import FileResponse
    from app.ee.audit.service import audit_service

    artifact = await service.get(db, artifact_id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")

    if artifact.mode != "slides":
        raise HTTPException(status_code=400, detail="Only slides artifacts can be exported to PPTX")

    await _guard_rendered_artifact_for_viewer(db, artifact, current_user)

    # Check if artifact generation failed
    if artifact.status == "failed":
        raise HTTPException(
            status_code=400,
            detail="Slides generation failed. Please regenerate the slides before exporting."
        )

    # Sanitize filename for HTTP headers (ASCII only)
    safe_title = (artifact.title or "presentation").encode("ascii", "ignore").decode("ascii")
    safe_title = re.sub(r'[^\w\s-]', '', safe_title).strip() or "presentation"
    filename = f"{safe_title}.pptx"

    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="artifact.exported",
            user_id=current_user.id,
            resource_type="artifact",
            resource_id=artifact_id,
            details={"format": "pptx", "title": artifact.title},
            request=request,
        )
    except Exception:
        pass

    # Check if we have a pre-generated PPTX file (new python-pptx approach)
    if artifact.pptx_path and ".." not in artifact.pptx_path:
        upload_base = _os.path.realpath(_os.path.join(_os.getcwd(), "uploads"))
        resolved_pptx = _os.path.realpath(artifact.pptx_path)
        from app.services import storage
        if resolved_pptx.startswith(upload_base + _os.sep) and await storage.aensure_local(resolved_pptx):
            return FileResponse(
                path=resolved_pptx,
                media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                filename=filename,
            )

    # Fallback: Generate PPTX from HTML (legacy approach)
    slides_data = artifact.content.get("slides") if artifact.content else None
    if not slides_data:
        # Parse slides structure from HTML code
        html_code = artifact.content.get("code", "") if artifact.content else ""
        if html_code:
            slides_data = _parse_slides_from_html(html_code)

    if not slides_data:
        raise HTTPException(status_code=400, detail="No slides data available for export")

    # Generate PPTX
    pptx_service = PptxExportService()
    pptx_buffer = pptx_service.generate_pptx(
        slides=slides_data,
        title=artifact.title or "Presentation"
    )

    # Return as downloadable file
    return StreamingResponse(
        pptx_buffer,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.get("/{artifact_id}/export/html", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=ArtifactModel, owner_only=True, allow_public=True)
async def export_artifact_html(
    artifact_id: str,
    request: Request,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Export a page-mode dashboard as one standalone, fully offline HTML file.

    Everything the dashboard needs — runtime, styles, chart library, data and
    embedded media — is inlined, so the downloaded file renders with no server,
    no network and no session. See services/html_export_service.py.
    """
    from urllib.parse import quote
    from fastapi.responses import Response
    from app.ee.audit.service import audit_service
    from app.services.html_export_service import (
        ExportUnavailable,
        ascii_fallback_filename,
        build_standalone_html,
        suggested_filename,
    )

    artifact = await service.get(db, artifact_id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")

    if (artifact.mode or "page") != "page":
        raise HTTPException(
            status_code=400,
            detail="Only dashboards can be exported as HTML",
        )

    # The export bakes in the shared Step snapshot, exactly as the PPTX and
    # slide-preview renders do, so it is gated by the same viewer policy.
    await _guard_rendered_artifact_for_viewer(db, artifact, current_user)

    if artifact.status == "failed":
        raise HTTPException(
            status_code=400,
            detail="This dashboard failed to generate. Regenerate it before exporting.",
        )

    try:
        html = await build_standalone_html(db, artifact)
    except ExportUnavailable as e:
        raise HTTPException(status_code=400, detail=str(e))

    filename = suggested_filename(artifact)
    # Titles are routinely non-Latin (the product ships RTL locales), and a raw
    # non-ASCII byte in a header is invalid. Send a transliterated ASCII
    # fallback plus the RFC 5987 form, which carries the real name wherever it
    # is supported.
    disposition = (
        f'attachment; filename="{ascii_fallback_filename(filename)}"; '
        f"filename*=UTF-8''{quote(filename)}"
    )

    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="artifact.exported",
            user_id=current_user.id,
            resource_type="artifact",
            resource_id=artifact_id,
            details={"format": "html", "title": artifact.title},
            request=request,
        )
    except Exception:
        pass

    return Response(
        content=html,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": disposition,
            # A dashboard snapshot must never be reused for another viewer.
            "Cache-Control": "no-store",
            # Force the declared text/html type: never let a browser sniff this
            # user-influenced export into some other content type. Matches the
            # header set on every other content-serving route (see file.py,
            # artifact_resources.py, data_source.py). Inline execution in the
            # app origin is already prevented by the attachment disposition.
            "X-Content-Type-Options": "nosniff",
        },
    )


# One render per artifact at a time: each export launches a headless Chromium,
# so concurrent clicks would stack browser instances and race on the same
# uploads/pdfs/{artifact_id}.pdf. Mirrors the report-level lock in routes/report.py.
_artifact_pdf_export_locks: dict[str, asyncio.Lock] = _defaultdict(asyncio.Lock)

# Waiting for the lock (at most one render already in flight) plus our own
# render. Without an outer bound a request queued behind a wedged render would
# wait forever and the client would sit at "Exporting..." with no way to learn
# it failed.
_ARTIFACT_PDF_EXPORT_TIMEOUT_SECONDS = 330


@router.get("/{artifact_id}/export/pdf", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=ArtifactModel, owner_only=True, allow_public=True)
async def export_artifact_pdf(
    artifact_id: str,
    request: Request,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Export a dashboard, deck or document as PDF.

    Same renderer the emailed dashboard share already uses
    (ReportPdfService.generate_for_artifact -> headless Chromium over the
    shared snapshot); this only exposes it to the owner in-app, alongside the
    PPTX and HTML exports above. A document takes the same route: the renderer
    prints the app's own standalone paper page for it (/print/doc), so a doc
    exports as a document rather than through the browser's print dialog.
    """
    import os
    from fastapi.responses import FileResponse
    from app.ee.audit.service import audit_service
    from app.core.path_safety import UnsafePathError, safe_join
    from app.services.report_pdf_service import ReportPdfService

    artifact = await service.get(db, artifact_id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")

    # The render bakes in the shared Step snapshot, exactly as the PPTX and
    # HTML exports do, so it is gated by the same viewer policy.
    await _guard_rendered_artifact_for_viewer(db, artifact, current_user)

    if artifact.status == "failed":
        raise HTTPException(
            status_code=400,
            detail="This artifact failed to generate. Regenerate it before exporting.",
        )

    async def _generate_locked() -> Optional[str]:
        async with _artifact_pdf_export_locks[str(artifact_id)]:
            return await ReportPdfService().generate_for_artifact(str(artifact_id))

    try:
        pdf_path = await asyncio.wait_for(
            _generate_locked(), timeout=_ARTIFACT_PDF_EXPORT_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=504,
            detail="PDF export timed out. Please try again.",
        )

    if not pdf_path or not os.path.isfile(pdf_path):
        raise HTTPException(
            status_code=409,
            detail="PDF export is not available for this artifact",
        )

    # Defense-in-depth: generate_for_artifact builds this path from the DB
    # artifact id under UPLOADS_DIR, never from request input. Still, rebuild
    # the served path from that fixed root plus only the bare filename, so no
    # directory component of the computed path can point outside the tree.
    try:
        safe_pdf = safe_join(ReportPdfService.UPLOADS_DIR, os.path.basename(pdf_path))
    except UnsafePathError:
        safe_pdf = None
    if safe_pdf is None or not safe_pdf.is_file():
        raise HTTPException(
            status_code=409,
            detail="PDF export is not available for this artifact",
        )

    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="artifact.exported",
            user_id=current_user.id,
            resource_type="artifact",
            resource_id=artifact_id,
            details={"format": "pdf", "title": artifact.title},
            request=request,
        )
    except Exception:
        pass

    safe_title = (artifact.title or "artifact").encode("ascii", "ignore").decode("ascii")
    safe_title = re.sub(r'[^\w\s-]', '', safe_title).strip() or "artifact"
    return FileResponse(
        str(safe_pdf),
        media_type="application/pdf",
        filename=f"{safe_title}.pdf",
        content_disposition_type="attachment",
    )


@router.get("/{artifact_id}/previews", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=ArtifactModel, owner_only=True, allow_public=True)
async def list_slide_previews(
    artifact_id: str,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """List all preview image URLs for a slides artifact."""
    artifact = await service.get(db, artifact_id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")

    if artifact.mode != "slides":
        raise HTTPException(status_code=400, detail="Only slides artifacts have previews")

    await _guard_rendered_artifact_for_viewer(db, artifact, current_user)

    preview_images = (artifact.content or {}).get("preview_images", [])

    return {
        "artifact_id": artifact_id,
        "slide_count": len(preview_images),
        "previews": [
            f"/artifacts/{artifact_id}/preview/{i}"
            for i in range(len(preview_images))
        ],
        "preview_paths": preview_images,
    }


@router.get("/{artifact_id}/preview/{slide_index}", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=ArtifactModel, owner_only=True, allow_public=True)
async def get_slide_preview(
    artifact_id: str,
    slide_index: int,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Get preview image for a specific slide."""
    from pathlib import Path
    from fastapi.responses import FileResponse

    artifact = await service.get(db, artifact_id)
    if not artifact:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND, "Artifact not found")

    if artifact.mode != "slides":
        raise HTTPException(status_code=400, detail="Only slides artifacts have previews")

    await _guard_rendered_artifact_for_viewer(db, artifact, current_user)

    preview_images = (artifact.content or {}).get("preview_images", [])

    if slide_index < 0 or slide_index >= len(preview_images):
        raise HTTPException(status_code=404, detail=f"Slide {slide_index} not found")

    # Preview images are stored relative to uploads/pptx_previews. The path
    # lives in artifact.content, which is caller-writable, so never trust it.
    from app.core.path_safety import UnsafePathError, safe_join
    previews_dir = Path(__file__).parent.parent.parent / "uploads" / "pptx_previews"
    try:
        image_path = safe_join(previews_dir, str(preview_images[slide_index]).removeprefix("pptx_previews/"))
    except UnsafePathError:
        raise HTTPException(status_code=404, detail="Preview image not found")

    from app.services import storage
    if not await storage.aensure_local(image_path):
        raise HTTPException(status_code=404, detail="Preview image not found")

    return FileResponse(
        path=str(image_path),
        media_type="image/png",
    )


# --- Add visualization to dashboard (programmatic, no LLM) ---

class AddVisualizationBody(PydanticBaseModel):
    visualization_id: str
    # The artifact the caller is looking at. Without it the operation targets
    # the report's newest page artifact — wrong on reports holding several
    # dashboards.
    artifact_id: Optional[str] = None


async def _resolve_base_artifact(db, report_id: str, artifact_id: Optional[str]):
    """The artifact an add/remove builds its new version on: the explicitly
    named one (must belong to this report), else the report's latest."""
    if artifact_id:
        base = await service.get(db, artifact_id)
        if not base or str(base.report_id) != str(report_id):
            raise HTTPException(status_code=404, detail="Artifact not found in this report")
        # Only page dashboards: docs carry markdown (versioning one through
        # the code-rewriting paths would wipe it), and slides only render
        # <section class="slide"> blocks — an injected card would be
        # invisible there.
        if base.mode != "page":
            raise HTTPException(
                status_code=400,
                detail="Queries can only be added to or removed from dashboard artifacts",
            )
        return base
    return await service.get_latest_by_report(db, report_id)


@router.post("/report/{report_id}/add-visualization", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('update_reports', model=ReportModel, owner_only=True)
async def add_visualization_to_dashboard(
    report_id: str,
    body: AddVisualizationBody,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Add a visualization to the dashboard artifact programmatically.

    Generates ECharts code from the visualization's data_model and injects it
    into the artifact. Creates a new artifact if none exists, otherwise creates
    a new version with the section appended.
    """
    # 1. Fetch visualization with query → default_step
    stmt = (
        select(Visualization)
        .options(
            selectinload(Visualization.query).selectinload(Query.default_step),
        )
        .where(
            Visualization.id == body.visualization_id,
            Visualization.deleted_at.is_(None),
        )
    )
    result = await db.execute(stmt)
    viz = result.scalar_one_or_none()

    if not viz:
        raise HTTPException(status_code=404, detail="Visualization not found")
    if str(viz.report_id) != str(report_id):
        raise HTTPException(status_code=400, detail="Visualization does not belong to this report")

    # 2. Get step and data_model
    step = viz.query.default_step if viz.query else None
    if not step or not step.data_model:
        raise HTTPException(status_code=400, detail="Visualization has no data model")
    if step.status not in ("success", "completed"):
        raise HTTPException(status_code=400, detail="Visualization step has not completed successfully")

    data_model = step.data_model
    viz_title = viz.title or step.title or "Untitled"

    def _scaffold() -> str:
        """A page with just this visualization."""
        if is_table_type(data_model):
            section_jsx = generate_table_jsx(viz_title, data_model, body.visualization_id)
        else:
            option_code = generate_echart_option_code(data_model, body.visualization_id)
            section_jsx = generate_section_jsx(viz_title, option_code, body.visualization_id)
        return generate_scaffold([section_jsx])

    # 3. Fetch the artifact this add builds on (the one the caller is
    # looking at, else the report's latest)
    latest = await _resolve_base_artifact(db, report_id, body.artifact_id)

    if latest:
        # Check for duplicate
        existing_viz_ids = (latest.content or {}).get("visualization_ids") or []
        if body.visualization_id in existing_viz_ids:
            raise HTTPException(status_code=409, detail="Visualization already added to dashboard")

        # Older versions can hold null or no code: such a page starts over.
        existing_code = (latest.content or {}).get("code") or ""
        # A previous remove may have left this viz's original section in
        # place, stubbed and tagged. Restoring the binding relights that
        # card where it was — instead of appending a duplicate at the bottom.
        new_code = restore_removed_viz_references(existing_code, body.visualization_id) if existing_code else _scaffold()
        if new_code is None:
            new_code = inject_section_into_code(existing_code, viz_title, data_model, body.visualization_id)
        if new_code is None:
            raise HTTPException(
                status_code=400,
                detail="Could not inject section into existing artifact code. "
                       "Try using the AI editor to add the visualization instead.",
            )

        new_viz_ids = existing_viz_ids + [body.visualization_id]
        # Spread first: whatever else content carries survives the rewrite
        new_content = {**(latest.content or {}), "code": new_code, "visualization_ids": new_viz_ids}

        # Create new version
        new_artifact = await new_version(
            db,
            latest,
            user_id=str(current_user.id),
            content=new_content,
            generation_prompt=latest.generation_prompt,
        )
        await db.commit()
    else:
        # No artifact yet — generate scaffold from scratch
        code = _scaffold()

        new_artifact = await new_artifact_row(
            db,
            report_id=str(report_id),
            user_id=str(current_user.id),
            organization_id=str(organization.id),
            mode="page",
            title="Dashboard",
            content={"code": code, "visualization_ids": [body.visualization_id]},
        )
        await db.commit()

    # 4. Trigger thumbnail regeneration in background
    try:
        from app.services.thumbnail_service import ThumbnailService
        asyncio.create_task(ThumbnailService().regenerate_for_report(report_id))
    except Exception:
        logger.warning("Failed to schedule thumbnail regeneration", exc_info=True)

    return ArtifactSchema.model_validate(new_artifact)


@router.post("/report/{report_id}/remove-visualization", dependencies=[Depends(require_stored_company_content)], response_model=ArtifactSchema)
@requires_permission('update_reports', model=ReportModel, owner_only=True)
async def remove_visualization_from_dashboard(
    report_id: str,
    body: AddVisualizationBody,
    current_user: User = Depends(current_user_dep),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Detach a visualization from the dashboard artifact (inverse of
    add-visualization). Creates a new artifact version; the query itself is
    untouched and can be re-added later.

    Code handling: positional ``viz[N]`` references are first migrated to
    id-keyed ``vizById()`` (deterministic codemod) so dropping an id never
    re-points the remaining sections at the wrong dataset. The
    programmatically injected section for this viz is stripped; any other
    remaining reference to it is replaced with an empty-data stub TAGGED
    with the viz id, so the page keeps rendering and a later re-add can
    restore the original binding in place.
    """
    from app.ai.tools.implementations._artifact_refs import migrate_positional_viz_refs

    latest = await _resolve_base_artifact(db, report_id, body.artifact_id)
    if not latest:
        raise HTTPException(status_code=404, detail="No dashboard artifact for this report")

    existing_viz_ids = (latest.content or {}).get("visualization_ids") or []
    if body.visualization_id not in existing_viz_ids:
        raise HTTPException(status_code=404, detail="Visualization is not on the dashboard")

    code = (latest.content or {}).get("code", "") or ""
    # Freeze bindings against the current order before the list shrinks
    code, _ = migrate_positional_viz_refs(code, existing_viz_ids)
    code = remove_injected_section(code, body.visualization_id)
    code = stub_out_viz_references(code, body.visualization_id)

    new_viz_ids = [v for v in existing_viz_ids if v != body.visualization_id]
    new_artifact = await new_version(
        db,
        latest,
        user_id=str(current_user.id),
        content={**(latest.content or {}), "code": code, "visualization_ids": new_viz_ids},
        generation_prompt=latest.generation_prompt,
    )
    await db.commit()

    try:
        from app.services.thumbnail_service import ThumbnailService
        asyncio.create_task(ThumbnailService().regenerate_for_report(report_id))
    except Exception:
        logger.warning("Failed to schedule thumbnail regeneration", exc_info=True)

    return ArtifactSchema.model_validate(new_artifact)
