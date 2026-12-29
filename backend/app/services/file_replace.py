"""Replace the content of an agent's file and keep its id.

Saved queries (and the broadcasts and dashboards built on them) name their
files by id, so uploading a new month's workbook as a new file changes nothing
for them. Replacing keeps the row and moves it to new bytes: every later run
reads the new content.

The new bytes get a path of their own. A run that is already reading the old
path finishes on it, and the old version stays one step back for ``restore``.
"""
import asyncio
import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import aiofiles
from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.core.permission_resolver import resolve_permissions
from app.errors import AppError, ErrorCode
from app.models.data_source_file_association import data_source_file_association
from app.models.file import File
from app.models.organization import Organization
from app.models.user import User
from app.schemas.file_schema import FileUsage
from app.services.file_preview import generate_file_preview
from app.services.file_service import _persist_or_fail, discard_file_bytes


def _extension(name: str | None) -> str:
    return os.path.splitext(name or "")[1].lower()


async def _agent_file(db: AsyncSession, data_source_id: str, file_id: str, organization: Organization,
                      *, lock: bool = False) -> File:
    stmt = (
        select(File).options(lazyload("*"))
        .join(data_source_file_association, File.id == data_source_file_association.c.file_id)
        .where(
            File.id == file_id, File.organization_id == str(organization.id), File.deleted_at.is_(None),
            data_source_file_association.c.data_source_id == data_source_id,
        )
    )
    if lock:
        # Two replaces at once: the second sees the first one's version as the
        # previous one, so no bytes are left behind without a row.
        stmt = stmt.with_for_update(of=File).execution_options(populate_existing=True)
    file = (await db.execute(stmt)).scalars().first()
    if file is None:
        raise AppError.not_found(ErrorCode.FILE_NOT_FOUND, "File not found")
    return file


async def _agents_of(db: AsyncSession, file_id: str) -> set[str]:
    return {str(i) for i in (await db.execute(
        select(data_source_file_association.c.data_source_id)
        .where(data_source_file_association.c.file_id == file_id)
    )).scalars().all()}


async def _may_replace(db: AsyncSession, file: File, user: User, organization: Organization) -> bool:
    """A copied agent shares its files, and a folder can hold one too: new
    content reaches all of them, so the person must manage all of them."""
    from app.models.folder import folder_files

    rights = await resolve_permissions(db, str(user.id), str(organization.id))
    folders = {str(i) for i in (await db.execute(
        select(folder_files.c.folder_id).where(folder_files.c.file_id == str(file.id))
    )).scalars().all()}
    if file.owner_folder_id:
        folders.add(str(file.owner_folder_id))
    return (
        all(rights.has_resource_permission("data_source", i, "manage") for i in await _agents_of(db, str(file.id)))
        and all(rights.has_resource_permission("folder", i, "manage_files") for i in folders)
    )


async def _require_replaceable(db, file, user, organization) -> None:
    if not await _may_replace(db, file, user, organization):
        raise AppError.forbidden(
            ErrorCode.FILE_REPLACE_SHARED,
            "This file is shared with an agent or folder you don't manage, so you can't replace it.")


async def _broadcasts_reading(db: AsyncSession, file_id: str, organization: Organization) -> int:
    from app.models.broadcast import Broadcast
    from app.models.step import Step
    from app.services.step_files import step_source_files

    rows = (await db.execute(
        select(Broadcast.id, Broadcast.recipients_step_id, Broadcast.shared_step_ids, Broadcast.details)
        .where(Broadcast.organization_id == str(organization.id), Broadcast.deleted_at.is_(None))
    )).all()
    steps_of = {
        bid: {str(s) for s in [recipients, *(shared or []), *((d or {}).get("step_id") for d in details or [])] if s}
        for bid, recipients, shared, details in rows
    }
    wanted = set().union(*steps_of.values()) if steps_of else set()
    if not wanted:
        return 0
    # Columns only: Step.data is a large encrypted value.
    steps = (await db.execute(
        select(Step.id, Step.code, Step.source_files).where(Step.id.in_(wanted))
    )).all()
    reading = set()
    for step in steps:
        record = await step_source_files(db, step)
        if file_id in ((record or {}).get("ids") or []):
            reading.add(str(step.id))
    return sum(1 for ids in steps_of.values() if ids & reading)


async def file_usage(db: AsyncSession, data_source_id: str, file_id: str,
                     user: User, organization: Organization) -> FileUsage:
    from app.models.artifact_release import ArtifactRelease
    from app.models.artifact_release import artifact_release_file_association as released

    file = await _agent_file(db, data_source_id, file_id, organization)
    dashboards = await db.scalar(
        select(func.count(func.distinct(ArtifactRelease.artifact_id)))
        .join(released, released.c.artifact_release_id == ArtifactRelease.id)
        .where(released.c.file_id == file_id)
    )
    return FileUsage(
        broadcasts=await _broadcasts_reading(db, file_id, organization),
        dashboards=dashboards or 0,
        other_agents=len(await _agents_of(db, file_id) - {str(data_source_id)}),
        can_replace=await _may_replace(db, file, user, organization),
    )


async def replace_file(db: AsyncSession, data_source_id: str, file_id: str, upload: UploadFile,
                       user: User, organization: Organization) -> File:
    file = await _agent_file(db, data_source_id, file_id, organization)
    await _require_replaceable(db, file, user, organization)
    # Saved code picked its reader (read_excel, read_csv) from the extension.
    if _extension(upload.filename) != _extension(file.filename):
        raise AppError.bad_request(
            ErrorCode.FILE_REPLACE_TYPE, "The new file must be of the same type as the one it replaces.")

    path = f"uploads/files/{uuid.uuid4()}_{os.path.basename(file.filename)}"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    async with aiofiles.open(path, "wb") as out:
        while chunk := await upload.read(1024 * 1024):
            await out.write(chunk)
    content_type = upload.content_type or file.content_type
    await _persist_or_fail(path, content_type)

    dropped = None
    try:
        preview = await _preview(path, content_type, file.filename)
        file = await _agent_file(db, data_source_id, file_id, organization, lock=True)
        dropped = (file.previous_version or {}).get("path")
        file.previous_version = _version_of(file)
        file.path, file.content_type, file.preview = path, content_type, preview
        await db.commit()
    except BaseException:
        await db.rollback()
        await discard_file_bytes([path])
        raise
    if dropped:
        await discard_file_bytes([dropped])
    await db.refresh(file)
    return file


async def restore_file(db: AsyncSession, data_source_id: str, file_id: str,
                       user: User, organization: Organization) -> File:
    """Swap the file with the version before it, so restoring twice undoes it."""
    file = await _agent_file(db, data_source_id, file_id, organization, lock=True)
    await _require_replaceable(db, file, user, organization)
    previous = file.previous_version
    if not previous:
        raise AppError.conflict(ErrorCode.FILE_NO_PREVIOUS, "This file has no previous version.")
    file.previous_version = _version_of(file)
    file.path, file.content_type = previous["path"], previous["content_type"]
    file.preview = await _preview(file.path, file.content_type, file.filename)
    await db.commit()
    await db.refresh(file)
    return file


async def _preview(path: str, content_type: str, filename: str) -> dict:
    return await asyncio.to_thread(
        generate_file_preview, SimpleNamespace(path=path, content_type=content_type, filename=filename))


def _version_of(file: File) -> dict:
    return {"path": file.path, "content_type": file.content_type,
            "replaced_at": datetime.now(UTC).isoformat()}
