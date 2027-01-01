from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Request
from fastapi.responses import Response
from sqlalchemy import select
from starlette.datastructures import Headers
from typing import Optional
import asyncio
import mimetypes
import os
import re
import tempfile
from urllib.parse import quote

from app.schemas.query_params import ClampedLimit
from app.services.file_service import FileService
from app.schemas.file_schema import (
    AgentFileSchema, FileSchema, FileUsage, FileSchemaWithMetadata, FileSchemaWithCompletionId, FilesDeleteRequest, FilesDeleteResult,
)
from app.errors import AppError, ErrorCode
from app.models.user import User
from app.models.file import File as FileModel
from app.core.auth import current_user
from app.models.organization import Organization
from app.dependencies import get_current_organization
from fastapi import Form
from pydantic import BaseModel
from app.errors.redact import redact_error
from app.core.permissions_decorator import requires_permission, requires_resource_permission
from sqlalchemy.ext.asyncio import AsyncSession
from app.dependencies import get_async_db
from app.models.report import Report
from app.ee.audit.service import audit_service
from app.services import file_access_service as file_access
from app.services import file_replace
from app.services import storage

router = APIRouter(tags=["files"])
file_service = FileService()

@router.post("/files", response_model=FileSchema)
@requires_permission('manage_files')
async def upload_file(request: Request, file: UploadFile = File(...), report_id: Optional[str] = Form(None), data_source_id: Optional[str] = Form(None), current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    # Attaching to a report is a write on it: owner only, like posting a
    # completion. Checked before the bytes hit disk. 404 rather than 403 so
    # other users' report ids don't leak.
    if report_id:
        from sqlalchemy.orm import lazyload
        target = (await db.execute(
            select(Report).options(lazyload("*")).where(
                Report.id == report_id, Report.organization_id == organization.id,
            )
        )).scalar_one_or_none()
        if not file_access.user_owns_report(current_user, target):
            raise HTTPException(status_code=404, detail="Report not found")
    # Attaching to an agent's library needs manage on that agent — the same
    # gate as POST /data_sources/{id}/files.
    if data_source_id:
        from app.core.permissions_decorator import check_resource_permissions
        await check_resource_permissions(
            db, str(current_user.id), str(organization.id),
            'data_source', [str(data_source_id)], 'manage',
        )
    result = await file_service.upload_file(db, file, current_user, organization, report_id, data_source_id)
    await _record_upload(db, request, file, result, current_user, organization, report_id, data_source_id)
    return result


async def _record_upload(db, request, file, result, current_user, organization, report_id, data_source_id=None,
                         **details) -> None:
    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="file.uploaded",
            user_id=current_user.id,
            resource_type="file",
            resource_id=result.id,
            details={"filename": file.filename, "content_type": file.content_type, "data_source_id": data_source_id,
                     **details},
            request=request,
        )
    except Exception:
        pass
    # Silent session event: user uploaded a file to this report (report-scoped
    # uploads only — data-source uploads are not part of a conversation).
    if report_id:
        from types import SimpleNamespace
        from app.services.session_event_service import SessionEventService
        from app.ai.context.session_events import FILE_UPLOADED
        await SessionEventService.emit_safe(
            db, report=SimpleNamespace(id=report_id), kind=FILE_UPLOADED,
            user=current_user,
            meta={"filename": file.filename, "file_id": str(result.id),
                  "content_type": file.content_type},
            target_type="file", target_id=str(result.id),
        )


@router.put("/files/uploads/{file_id}", response_model=FileSchema)
async def upload_with_link(
    file_id: str,
    token: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """Store the request body as the file an upload link was made for.

    No session: the link (MCP create_file_upload) is the capability. It names
    the person, the report and the file, and everything they need to upload it
    in the web app is checked again here, so removing them from the
    organization, taking the permission away or turning MCP off ends the links
    they hold."""
    from app.core.file_tokens import UPLOAD_MAX_BYTES, decode_upload_token

    claims = decode_upload_token(token, file_id)
    if claims is None:
        raise HTTPException(status_code=403, detail="Invalid or expired upload link")
    too_large = HTTPException(
        status_code=413, detail=f"The file is larger than {UPLOAD_MAX_BYTES // (1024 * 1024)} MB.")
    declared = request.headers.get("content-length") or ""
    if declared.isdigit() and int(declared) > UPLOAD_MAX_BYTES:
        raise too_large
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as body:
        # Read before the first query, so a slow upload holds no database
        # connection. Counted as it arrives: a chunked body declares no length.
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > UPLOAD_MAX_BYTES:
                raise too_large
            body.write(chunk)
        if not size:
            raise HTTPException(status_code=400, detail="The upload is empty: send the file as the request body.")
        body.seek(0)
        user, organization = await _authorize_upload_link(db, file_id, claims)
        content_type = mimetypes.guess_type(claims["name"])[0] or "application/octet-stream"
        file = UploadFile(body, size=size, filename=claims["name"], headers=Headers({"content-type": content_type}))
        result = await file_service.upload_file(db, file, user, organization, claims["rid"], file_id=file_id)
    await _record_upload(db, request, file, result, user, organization, claims["rid"], channel="mcp")
    return result


async def _authorize_upload_link(db: AsyncSession, file_id: str, claims: dict) -> tuple[User, Organization]:
    """The person and organization of an upload link, if the upload is still theirs to make."""
    from sqlalchemy.orm import lazyload
    from app.core.permission_resolver import assert_principal_belongs_to_org
    from app.core.permissions_decorator import require_org_permission
    from app.core.request_org import set_request_organization_id
    from app.core.request_origin import mark_programmatic_request
    from app.core.workspace_access import assert_workspace_access

    user = await db.get(User, claims["uid"])
    organization = await db.get(Organization, claims["org"])
    if user is None or not user.is_active or organization is None:
        raise HTTPException(status_code=403, detail="Invalid or expired upload link")
    settings = await organization.get_settings(db)
    if not getattr(settings.get_config("mcp_enabled"), "value", False):
        raise HTTPException(status_code=403, detail="MCP integration is not enabled for this organization")
    # As the MCP call that made the link (routes/mcp.py, mcp_auth).
    mark_programmatic_request()
    await assert_principal_belongs_to_org(db, user, organization.id)
    await assert_workspace_access(db, user, str(organization.id))
    set_request_organization_id(str(organization.id))
    await require_org_permission(db, str(user.id), str(organization.id), "manage_files")
    report = (await db.execute(
        select(Report).options(lazyload("*")).where(
            Report.id == claims["rid"], Report.organization_id == organization.id, Report.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if not file_access.user_owns_report(user, report) or report.status == "archived":
        raise HTTPException(status_code=404, detail="Report not found")
    if await db.scalar(select(FileModel.id).where(FileModel.id == file_id)):
        raise HTTPException(status_code=409, detail="This upload link was already used.")
    return user, organization


@router.post("/data_sources/{data_source_id}/files", response_model=FileSchema)
@requires_resource_permission('data_source', 'manage')
async def upload_data_source_file(
    request: Request,
    data_source_id: str,
    file: UploadFile = File(...),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    result = await file_service.upload_file(db, file, current_user, organization, None, data_source_id)
    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="file.uploaded",
            user_id=current_user.id,
            resource_type="file",
            resource_id=result.id,
            details={"filename": file.filename, "content_type": file.content_type, "data_source_id": data_source_id},
            request=request,
        )
    except Exception:
        pass
    return result

@router.get("/data_sources/{data_source_id}/files", response_model=list[AgentFileSchema])
@requires_resource_permission('data_source', 'view')
async def get_files_by_data_source(
    data_source_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await file_service.get_files_by_data_source(db, data_source_id, organization)

@router.delete("/data_sources/{data_source_id}/files/{file_id}")
@requires_resource_permission('data_source', 'manage')
async def remove_file_from_data_source(
    file_id: str,
    data_source_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    return await file_service.remove_file_from_data_source(db, file_id, data_source_id, organization, current_user)

@router.get("/data_sources/{data_source_id}/files/{file_id}/usage", response_model=FileUsage)
@requires_resource_permission('data_source', 'manage')
async def get_data_source_file_usage(
    data_source_id: str,
    file_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """What will read the new content if this file is replaced."""
    return await file_replace.file_usage(db, data_source_id, file_id, current_user, organization)


async def _log_file_change(db, request, action: str, file, user, organization, data_source_id: str) -> None:
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action=action, user_id=user.id,
            resource_type="file", resource_id=file.id,
            details={"filename": file.filename, "data_source_id": data_source_id}, request=request,
        )
    except Exception:
        pass


@router.put("/data_sources/{data_source_id}/files/{file_id}/content", response_model=AgentFileSchema)
@requires_resource_permission('data_source', 'manage')
async def replace_data_source_file(
    request: Request,
    data_source_id: str,
    file_id: str,
    file: UploadFile = File(...),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """New content for an agent's file, under the same id: saved queries,
    broadcasts and dashboards that read it get the new content on their next run."""
    replaced = await file_replace.replace_file(db, data_source_id, file_id, file, current_user, organization)
    result = AgentFileSchema.model_validate(replaced)
    await _log_file_change(db, request, "file.replaced", replaced, current_user, organization, data_source_id)
    return result


@router.post("/data_sources/{data_source_id}/files/{file_id}/restore", response_model=AgentFileSchema)
@requires_resource_permission('data_source', 'manage')
async def restore_data_source_file(
    request: Request,
    data_source_id: str,
    file_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Bring back the content the file had before it was last replaced."""
    restored = await file_replace.restore_file(db, data_source_id, file_id, current_user, organization)
    result = AgentFileSchema.model_validate(restored)
    await _log_file_change(db, request, "file.restored", restored, current_user, organization, data_source_id)
    return result

@router.get("/reports/{report_id}/files", response_model=list[FileSchemaWithCompletionId])
@requires_permission('manage_files', model=Report, reads_conversation=True)
async def get_files_by_report(report_id: str, current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    return await file_service.get_files_by_report(db, report_id, organization, current_user)

@router.delete("/reports/{report_id}/files/{file_id}")
@requires_permission('manage_files', model=Report, owner_only=True)
async def remove_file_from_report(file_id: str, report_id: str, current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    # Capture the filename before removal for the event text.
    _f = await db.get(FileModel, file_id)
    _fname = getattr(_f, "filename", None) if _f is not None else None
    result = await file_service.remove_file_from_report(db, file_id, report_id, organization, current_user)
    from types import SimpleNamespace
    from app.services.session_event_service import SessionEventService
    from app.ai.context.session_events import FILE_REMOVED
    await SessionEventService.emit_safe(
        db, report=SimpleNamespace(id=report_id), kind=FILE_REMOVED,
        user=current_user,
        meta={"filename": _fname, "file_id": str(file_id)},
        target_type="file", target_id=str(file_id),
    )
    return result

class AttachFileRequest(BaseModel):
    # Exactly one of these two shapes:
    #  - file_id: a file the user already owns (Recent uploads) — linked, not re-uploaded.
    #  - data_source_id + connection_id + ref: a picked Drive/OneDrive file — copied in.
    file_id: Optional[str] = None
    data_source_id: Optional[str] = None
    connection_id: Optional[str] = None
    ref: Optional[str] = None
    # Optional: associate with this report (owner only). Omitted on the home
    # screen, before a report exists — the file is then handed back as a chip
    # and the composer associates it on submit, exactly like a fresh upload.
    report_id: Optional[str] = None


@router.post("/files/attach", response_model=FileSchema)
@requires_permission('manage_files')
async def attach_file(
    body: AttachFileRequest,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Attach a file to the composer from the prompt-box picker — without a
    fresh upload. Two shapes:

      - {file_id}: link a file the user already uploaded (no re-upload).
      - {data_source_id, connection_id, ref}: copy a picked Google Drive /
        OneDrive file in as a normal upload (source_kind stays 'upload' so it
        shows as an attachment chip; its origin is recorded on the row).

    `report_id` is optional and, when given, is owner-gated like uploading to a
    report. The copy is a snapshot: re-running the chat reads the bytes we
    stored, not whatever the source holds later.
    """
    report_id = body.report_id
    # Attaching to a report is a write on it: owner only, checked before any
    # work. 404 (not 403) so other users' report ids don't leak — same as the
    # upload route.
    if report_id:
        from sqlalchemy.orm import lazyload
        target = (await db.execute(
            select(Report).options(lazyload("*")).where(
                Report.id == report_id, Report.organization_id == organization.id,
            )
        )).scalar_one_or_none()
        if not file_access.user_owns_report(current_user, target):
            raise HTTPException(status_code=404, detail="Report not found")

    # Path 1 — an existing file the user owns.
    if body.file_id:
        return await file_service.attach_existing_file(
            db, body.file_id, organization, current_user, report_id=report_id,
        )

    # Path 2 — copy a Drive/OneDrive file in through the connection.
    if not (body.data_source_id and body.connection_id and body.ref):
        raise HTTPException(
            status_code=400,
            detail="Provide file_id, or data_source_id + connection_id + ref.",
        )
    from app.routes.data_source import _attached_connection
    from app.services.connection_service import ConnectionService
    from app.data_sources.clients._file_source_common import FileTooLargeError, GlobScopeError
    from app.ai.tools.implementations._file_tool_common import (
        _ATTACH_MAX_BYTES, read_source_bytes, audit_file_access_denied,
    )
    from app.core.permissions_decorator import check_resource_permissions

    # Copying a file THROUGH an agent's connection is a read on that agent, so
    # gate it exactly like the browse/search endpoints the picker calls
    # (`data_source` view) — org-wide `manage_files` alone must not reach a
    # private agent's connection, nor a system_only connection's shared
    # credentials. 403 on a denied member, matching those endpoints.
    await check_resource_permissions(
        db, str(current_user.id), str(organization.id),
        "data_source", [str(body.data_source_id)], "view",
        name_resource=False,
    )

    conn = await _attached_connection(db, body.data_source_id, body.connection_id, organization)
    from app.routes.data_source import _agent_scope_kwargs
    try:
        # Through the agent, so with the agent's narrowing (its Slack channels).
        client = await ConnectionService().construct_client(
            db, conn, current_user, **await _agent_scope_kwargs(db, body.data_source_id, conn))
    except HTTPException:
        # e.g. a per-user connection the caller hasn't signed in to (403).
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to open the connection: {redact_error(e)}")
    if not hasattr(client, "read_raw_bytes"):
        raise HTTPException(status_code=400, detail="This connection's files can't be attached.")
    try:
        # The source enforces the connection's scope and rejects an oversize
        # file from its reported size before downloading it.
        content, name, mime = await read_source_bytes(client, body.ref, max_bytes=_ATTACH_MAX_BYTES)
    except GlobScopeError as e:
        await audit_file_access_denied(
            {"db": db, "organization": organization, "user": current_user},
            body.connection_id, body.ref, str(e),
        )
        raise HTTPException(status_code=403, detail="This file is outside the connection's scope.")
    except FileTooLargeError:
        raise HTTPException(status_code=413, detail="File is too large to attach.")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read file: {redact_error(e)}")
    # Backstop for readers that report no size up front (Google-native exports).
    if len(content) > _ATTACH_MAX_BYTES:
        raise HTTPException(status_code=413, detail="File is too large to attach.")

    db_file = await file_service.save_bytes_as_file(
        db, content, name, mime, current_user, organization,
        report_id=report_id,
        source_connection_id=str(body.connection_id),
        source_ref=str(body.ref),
    )
    return FileSchema.from_orm(db_file)


def _content_disposition(kind: str, filename: str) -> str:
    """A Content-Disposition value that survives a non-Latin filename.

    HTTP headers are latin-1, so interpolating a Hebrew / Cyrillic / CJK name
    straight into `filename="…"` raises UnicodeEncodeError inside the ASGI
    server and turns a perfectly readable file into a 500. That is exactly what
    an <iframe> preview of "סקירת אלבומים ומכירות.pdf" hit.

    Emit both RFC 6266 forms: a transliterated `filename=` that any client can
    parse, plus `filename*=UTF-8''…` carrying the real name for those that
    understand it. Same shape the report / agent-export / step download routes
    already use. Transliteration can strip a name down to nothing but its
    extension (".pdf"), which browsers save as a hidden extensionless file — so
    a stem with no letters or digits left is replaced outright.
    """
    name = filename or "file"
    # Control characters (CR/LF above all) survive an ascii encode and blow up
    # header serialization in h11 — or worse, split the header. Strip them from
    # the source name before either form is built.
    name = "".join(c for c in name if c.isprintable())
    if not name.strip():
        name = "file"
    # A stray double quote would terminate the quoted-string early and corrupt
    # the header, so it goes before anything else looks at the name.
    ascii_name = name.encode("ascii", "ignore").decode("ascii").strip().replace('"', "")
    # Backslash is the quoted-string escape character — a trailing one would
    # escape the closing quote itself.
    ascii_name = ascii_name.replace("\\", "")
    stem, dot, _ = ascii_name.rpartition(".")
    if not dot:
        stem = ascii_name
    if not re.search(r"[A-Za-z0-9]", stem):
        # Only a real, ASCII extension carries over. Without a dot rpartition
        # hands back the whole name, and str.isalnum() is true for Hebrew
        # letters, so "סיכום" became filename="file.סיכום": not latin-1, a 500.
        _, has_dot, ext = name.rpartition(".")
        ascii_name = f"file.{ext}" if has_dot and ext.isascii() and ext.isalnum() else "file"
    # safe='' — quote()'s default keeps "/" literal, but "/" is not an
    # attr-char in RFC 5987 ext-value, and connector names can be full paths
    # ("reports/2024/annual.pdf"): strict parsers drop the whole filename*.
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8\'\'{quote(name, safe='')}"


@router.get("/files", response_model=list[FileSchemaWithMetadata])
@requires_permission('manage_files')
async def get_files(
    mine: bool = False,
    source_kind: Optional[str] = None,
    q: Optional[str] = None,
    limit: Optional[ClampedLimit] = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The user's own files, newest first (the Files page). The optional
    filters back the prompt-box picker's "Recent uploads":
    `source_kind=upload&q=&limit=`. `mine` is accepted for that caller and is
    always true here: this listing never includes another user's files."""
    return await file_service.list_my_files(
        db, organization, current_user, source_kind=source_kind, q=q, limit=limit,
    )

async def _delete_files(request: Request, file_ids: list, current_user: User, db: AsyncSession, organization: Organization) -> dict:
    result = await file_service.delete_files(db, file_ids, organization, current_user)
    if result["deleted"]:
        try:
            await audit_service.log(
                db=db,
                organization_id=organization.id,
                action="file.deleted",
                user_id=current_user.id,
                resource_type="file",
                resource_id=result["deleted"][0] if len(result["deleted"]) == 1 else None,
                details={"file_ids": result["deleted"], "count": len(result["deleted"])},
                request=request,
            )
        except Exception:
            pass
    return result


@router.post("/files/delete", response_model=FilesDeleteResult)
@requires_permission('manage_files')
async def delete_files(request: Request, body: FilesDeleteRequest, current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    """Delete several files for good. Ids the user may not delete are listed
    under ``failed`` and do not stop the rest."""
    return await _delete_files(request, body.file_ids, current_user, db, organization)


@router.delete("/files/{file_id}", status_code=204)
@requires_permission('manage_files')
async def delete_file(file_id: str, request: Request, current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    """Delete one file for good: its row, every link to it, and its bytes."""
    result = await _delete_files(request, [file_id], current_user, db, organization)
    if result["failed"]:
        code = result["failed"][0]["error_code"]
        if code == ErrorCode.FILE_IN_USE.value:
            raise AppError.conflict(ErrorCode.FILE_IN_USE, "File is used by a dashboard")
        raise AppError.not_found(ErrorCode.FILE_NOT_FOUND, "File not found")
    return Response(status_code=204)


@router.get("/files/{file_id}/content")
@requires_permission('manage_files')
async def get_file_content(file_id: str, request: Request, current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    """Serve file content (for displaying images in chat)."""
    # file_id must be a UUID — reject anything else at the entry so the
    # parameter cannot smuggle path characters further down (Snyk python/PT).
    import uuid as _uuid
    try:
        _uuid.UUID(file_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="File not found")

    file = await file_access.get_viewable_file_or_404(db, current_user, organization, file_id)

    if not file.path:
        raise HTTPException(status_code=404, detail="File content not found")

    # Path-traversal guard at the sink. Uploaded files (and tool outputs) are
    # always stored flat under uploads/files/, so rebuild the path to open from
    # the trusted root plus the sanitized basename. os.path.basename strips any
    # directory-traversal sequences, so a tampered DB value can never make
    # open() escape uploads/files/.
    safe_path = os.path.join(os.getcwd(), "uploads", "files", os.path.basename(file.path))
    if not await storage.aensure_local(safe_path):
        raise HTTPException(status_code=404, detail="File content not found")

    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="file.downloaded",
            user_id=current_user.id,
            resource_type="file",
            resource_id=file_id,
            details={"filename": file.filename},
            request=request,
        )
    except Exception:
        pass

    # safe_path is verified above to live under uploads/ — read its bytes and
    # serve as an in-memory response so no path string is handed to a
    # framework file API.
    with open(safe_path, "rb") as _fh:
        content = _fh.read()
    return Response(
        content=content,
        media_type=file.content_type,
        headers={
            "Content-Disposition": _content_disposition("attachment", file.filename),
        },
    )


# Largest CAD file read to show its 3D model or picture.
CAD_PREVIEW_MAX_BYTES = 100 * 1024 * 1024


async def cad_preview_or_http_error(content: bytes, name: str) -> tuple[bytes, str, str]:
    """(bytes, file name, mime) of what a browser can draw of a CAD file."""
    from app.data_sources.clients._cad_file import is_cad_ext
    from app.data_sources.clients._step_model import StepModelBusy, cad_preview

    if not is_cad_ext(name.rsplit(".", 1)[-1] if "." in name else ""):
        raise HTTPException(status_code=400, detail="3D preview is only available for CAD files.")
    try:
        shown = await cad_preview(content, name)
    except StepModelBusy:
        raise HTTPException(status_code=503, detail="The 3D converter is busy. Try again in a moment.")
    if shown is None:
        raise HTTPException(status_code=422, detail="This CAD file has no preview that can be shown.")
    data, mime = shown
    return data, f"{name.rsplit('.', 1)[0]}.{'glb' if mime.startswith('model/') else 'png'}", mime


@router.get("/files/{file_id}/cad")
@requires_permission('manage_files')
async def get_file_cad_preview(
    file_id: str,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The 3D model (GLB) of a STEP file, or the picture saved in a SOLIDWORKS
    file. Authorized by the same per-file access rule as /content."""
    import uuid as _uuid
    try:
        _uuid.UUID(file_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="File not found")

    file = await file_access.get_viewable_file_or_404(db, current_user, organization, file_id)
    content = await asyncio.to_thread(_read_file_bytes_or_404, file)
    if len(content) > CAD_PREVIEW_MAX_BYTES:
        raise HTTPException(status_code=413, detail="File is too large to preview.")
    data, name, mime = await cad_preview_or_http_error(content, file.filename or "")
    # The model is the file's full geometry: opening it is recorded like a download.
    try:
        await audit_service.log(
            db=db,
            organization_id=organization.id,
            action="file.downloaded",
            user_id=current_user.id,
            resource_type="file",
            resource_id=file_id,
            details={"filename": file.filename, "view": "cad"},
            request=request,
        )
    except Exception:
        pass
    return Response(content=data, media_type=mime, headers={
        "Content-Disposition": _content_disposition("attachment", name),
        "X-Content-Type-Options": "nosniff",
    })


def _read_file_bytes_or_404(file: FileModel) -> bytes:
    """Read a stored file's bytes from the trusted uploads root (path-traversal
    guarded), or raise 404. Shared by the authed and token-gated servers."""
    if not file.path:
        raise HTTPException(status_code=404, detail="File content not found")
    safe_path = os.path.join(os.getcwd(), "uploads", "files", os.path.basename(file.path))
    if not storage.ensure_local(safe_path):
        raise HTTPException(status_code=404, detail="File content not found")
    with open(safe_path, "rb") as _fh:
        return _fh.read()


@router.get("/files/{file_id}/embed_token")
@requires_permission('manage_files')
async def get_file_embed_token(
    file_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Mint a short-lived, file-scoped capability token for embedding.

    The token lets an artifact sandbox iframe (which can't send an auth header)
    load this file via GET /files/{id}/embed?token=… . Authorized by the same
    per-file access rule as /content; the token is never persisted (minted
    fresh per render)."""
    import uuid as _uuid
    try:
        _uuid.UUID(file_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="File not found")

    await file_access.get_viewable_file_or_404(db, current_user, organization, file_id)

    from app.core.file_tokens import mint_file_token, file_embed_url
    token = mint_file_token(file_id, organization_id=str(organization.id), viewer_id=current_user.id)
    return {"file_id": file_id, "token": token, "url": file_embed_url(file_id, token)}


@router.get("/files/{file_id}/embed")
async def get_file_embed(
    file_id: str,
    token: str,
    db: AsyncSession = Depends(get_async_db),
):
    """Serve a file's bytes when presented a valid capability token — no session.

    Used by artifact sandboxes and published-report pages. The token is a
    capability for exactly this file id; org membership is NOT required because
    access was already authorized when the token was minted."""
    import uuid as _uuid
    try:
        _uuid.UUID(file_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="File not found")

    from app.core.file_tokens import decode_file_token
    claims = decode_file_token(token, file_id)
    if claims is None:
        raise HTTPException(status_code=403, detail="Invalid or expired file token")

    # The token is the capability, not the session, but it is bound to the
    # org (and, for published reports, the report) it was minted in; both are
    # re-checked here against the file itself.
    file = (await db.execute(
        select(FileModel).filter(FileModel.id == file_id)
    )).scalar_one_or_none()
    if not file or str(file.organization_id) != str(claims["org"]):
        raise HTTPException(status_code=404, detail="File not found")
    from app.services.viewer_data_policy import org_has_company_policy
    if (claims.get("rid") or claims.get("rel") or file.source_kind in ("artifact", "artifact_resource")):
        if await org_has_company_policy(db, file.organization_id):
            raise HTTPException(status_code=404, detail="File not found")
    if claims.get("uid"):
        viewer = await db.get(User, claims["uid"])
        org = await db.get(Organization, file.organization_id)
        if not viewer or not viewer.is_active or not await file_access.user_can_view_file(db, viewer, org, file):
            raise HTTPException(404, "File not found")
    if claims.get("rid"):
        from app.models.report import Report as _Report
        bound_report = (await db.execute(
            select(_Report.id).where(
                _Report.id == str(claims["rid"]),
                _Report.organization_id == str(claims["org"]),
                _Report.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if bound_report is None:
            raise HTTPException(status_code=404, detail="File not found")
        if claims.get("pub"):
            # Minted through the public link: it is only as good as that link
            # is now. Re-run the anonymous gate, so turning public sharing off
            # or unsharing the dashboard revokes it before it expires.
            from sqlalchemy.orm import lazyload
            from app.errors import AppError
            from app.services.report_service import ReportService
            report_row = (await db.execute(
                select(_Report).options(lazyload("*")).where(_Report.id == str(claims["rid"]))
            )).scalar_one()
            try:
                await ReportService()._check_visibility(db, report_row, "artifact_visibility", None)
            except (HTTPException, AppError):
                raise HTTPException(status_code=403, detail="Invalid or expired file token")
    if claims.get("rel"):
        from app.models.artifact_release import ArtifactRelease as _Release
        bound_release = (await db.execute(
            select(_Release).where(
                _Release.id == str(claims["rel"]),
                _Release.organization_id == str(claims["org"]),
                _Release.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if bound_release is None:
            raise HTTPException(status_code=404, detail="File not found")
        if claims.get("pub"):
            # Same as above, against the dashboard's own sharing (/d).
            from app.errors import AppError
            from app.models.artifact import Artifact as _Artifact
            from app.services import dashboard_access
            dashboard = (await db.execute(
                select(_Artifact).where(_Artifact.id == str(bound_release.artifact_id),
                                        _Artifact.deleted_at.is_(None))
            )).scalar_one_or_none()
            if dashboard is None:
                raise HTTPException(status_code=403, detail="Invalid or expired file token")
            try:
                await dashboard_access.check_visibility(db, dashboard, None)
            except (HTTPException, AppError):
                raise HTTPException(status_code=403, detail="Invalid or expired file token")

    content = await asyncio.to_thread(_read_file_bytes_or_404, file)
    media_type = file.content_type or "application/octet-stream"
    # This is served on the app's own origin and content_type is whatever the
    # uploader's client claimed, so only passive types render inline (for
    # <img>/<iframe>); HTML, SVG, scripts and unknowns download instead.
    inline = _embed_renders_inline(media_type)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": _content_disposition(
                "inline" if inline else "attachment", file.filename or file_id
            ),
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            # Chrome's PDF viewer refuses a sandboxed document, so inline
            # types get scripts switched off instead of a full sandbox.
            "Content-Security-Policy": "script-src 'none'; object-src 'self'" if inline else "default-src 'none'; sandbox",
        },
    )


_EMBED_INLINE_TYPES = {"application/pdf", "text/csv", "text/plain", "application/json"}


def _embed_renders_inline(media_type: str) -> bool:
    base = media_type.split(";", 1)[0].strip().lower()
    if base.startswith("image/"):
        return base != "image/svg+xml"
    return base in _EMBED_INLINE_TYPES