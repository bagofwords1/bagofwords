import asyncio
import contextlib
import os

from fastapi import UploadFile
from app.schemas.file_schema import AgentFileSchema, FileSchema, FileSchemaWithCompletionId
from app.models.file import File
from app.models.report import Report
from app.models.user import User
from app.models.organization import Organization
from app.models.sheet_schema import SheetSchema
from typing import Optional
from fastapi import HTTPException
from app.models.file import report_file_association
from app.models.data_source_file_association import data_source_file_association
from app.models.data_source import DataSource
from app.models.file_tag import FileTag
from sqlalchemy.ext.asyncio import AsyncSession
import aiofiles
from sqlalchemy import select, exists, or_
from sqlalchemy.exc import IntegrityError
from app.core.path_safety import short_filename, stored_filename
from app.core.telemetry import telemetry
from app.services.file_preview import generate_file_preview
from app.data_sources.clients._file_source_common import storage_safe_name
from app.services import storage
import logging

logger = logging.getLogger(__name__)


def is_agent_owned_file(file, inherited_ids: set) -> bool:
    """True when the AGENT put this file on the report, not the user.

    Three ways that happens:
      - it was snapshotted from one of the report's data sources (the agent's
        uploaded knowledge library — an association row exists);
      - the agent fetched it through a connection during a run (source_kind
        'connector'). Those deliberately carry NO data_source_file_association:
        that table backs the Agents panel's file list, so registering every
        read there would fill it with duplicates of the same remote file;
      - a tool produced it (source_kind 'artifact': an execute_mcp response
        saved to disk, a write_csv output).

    The rule is "anything that is not an upload": a user attachment is the
    only kind that is a pending chip in the prompt box, so a new tool origin
    must never fall through to looking like one.

    Surfaces as `from_data_source`, which the chat prompt box filters on —
    without this a background read or a tool's JSON output pops up as an
    attachment chip the user never added.
    """
    kind = (getattr(file, 'source_kind', '') or '') or 'upload'
    return str(getattr(file, 'id', '')) in inherited_ids or kind != 'upload'


async def _persist_or_fail(file_location: str, content_type: Optional[str]) -> None:
    """Upload a freshly written file to the object store (no-op on local disk).

    A file only this pod holds would vanish for every other replica, so a
    failed upload fails the request instead of creating a dangling row.
    """
    try:
        await storage.apersist(file_location, content_type)
    except storage.StorageError as e:
        logger.error("File storage upload failed for %s: %s", file_location, e)
        try:
            os.remove(file_location)
        except OSError:
            pass
        raise HTTPException(status_code=503, detail="File storage is unavailable; the file was not saved.")


# What the name column's index can hold on PostgreSQL, with room to spare. The
# name on disk is cut shorter still (stored_filename).
MAX_NAME_BYTES = 1000


class FileService:
    def __init__(self):
        pass

    async def upload_file(
        self,
        db: AsyncSession,
        file: UploadFile,
        current_user: User,
        organization: Organization,
        report_id: Optional[str] = None,
        data_source_id: Optional[str] = None,
        folder_id: Optional[str] = None,
        file_id: Optional[str] = None,
    ) -> FileSchema:
        """`file_id`: store the file under this id (an upload link's). Raises
        409, keeping nothing, when a file already has it."""
        # Generate a unique filename to prevent overwriting existing files.
        # The multipart name is scrubbed first: it reaches us as whatever the
        # client's Content-Disposition header decoded to, and a name carrying
        # lone surrogates is unstorable in a UTF-8 column — the INSERT below
        # would fail mid-flush and take the request's session with it.
        # Reduce it to its last path component too: the name is client-chosen,
        # and a `../` or `\\` in it would walk the write out of uploads/files
        # (os.makedirs below happily creates the `<uuid>_..` stepping stone).
        filename = os.path.basename(storage_safe_name(file.filename or "").replace("\\", "/")) or "upload"
        filename = short_filename(filename, MAX_NAME_BYTES)
        unique_filename = stored_filename(filename)
        file_location = f"uploads/files/{unique_filename}"

        # The image pre-creates uploads/files, but a volume mounted over
        # uploads/ hides it: Docker seeds a fresh named volume from the image,
        # Kubernetes mounts an empty PVC/emptyDir and shadows the subdirectory.
        # Without this every upload raised FileNotFoundError under k8s.
        os.makedirs(os.path.dirname(file_location), exist_ok=True)

        # Async file writing
        async with aiofiles.open(file_location, "wb") as buffer:
            content = await file.read()
            await buffer.write(content)
        await _persist_or_fail(file_location, file.content_type)

        # Create the database entry
        db_file = File(
            **({"id": file_id} if file_id else {}),
            owner_folder_id=folder_id,
            filename=filename,
            content_type=file.content_type,
            path=file_location,
            user_id=current_user.id,
            organization_id=organization.id
        )

        db.add(db_file)
        if folder_id:
            from app.models.folder import folder_files
            await db.flush()
            await db.execute(folder_files.insert().values(folder_id=folder_id, file_id=db_file.id))
        try:
            await db.commit()
        except IntegrityError:
            if not file_id:
                raise
            # Two uploads raced on one link: the other one won.
            await db.rollback()
            await storage.adiscard(file_location)
            with contextlib.suppress(OSError):
                os.remove(file_location)
            raise HTTPException(status_code=409, detail="This upload link was already used.")
        await db.refresh(db_file)

        # Telemetry: file uploaded (minimal fields only)
        try:
            await telemetry.capture(
                "file_uploaded",
                {
                    "file_id": str(db_file.id),
                    "content_type": db_file.content_type,
                    "bytes": len(content or b""),
                    "report_id": report_id,
                    "data_source_id": data_source_id,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Associate with report if provided
        if report_id:
            stmt = select(Report).filter(Report.id == report_id)
            result = await db.execute(stmt)
            report = result.scalar_one_or_none()

            if report:
                report.files.append(db_file)
                await db.commit()
                await db.refresh(report)

        # Associate with data source if provided
        if data_source_id:
            stmt = select(DataSource).filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id,
            )
            result = await db.execute(stmt)
            data_source = result.scalar_one_or_none()

            if not data_source:
                raise HTTPException(status_code=404, detail="Data source not found")

            data_source.files.append(db_file)
            await db.commit()
            await db.refresh(data_source)

        # Generate raw preview (no LLM). Off the event loop: most previews are
        # instant, but a large BI app file (.qvf) is scanned end to end.
        try:
            db_file.preview = await asyncio.to_thread(generate_file_preview, db_file)
            db.add(db_file)
            await db.commit()
            await db.refresh(db_file)
            logger.info(f"Generated preview for file {db_file.filename} (type: {db_file.preview.get('type', 'unknown') if db_file.preview else 'none'})")
        except Exception as e:
            # Preview generation failure is non-fatal - log and continue
            logger.warning(f"Failed to generate preview for {db_file.filename}: {e}")
        
        # Return the file schema
        file_schema = FileSchema.from_orm(db_file)

        return file_schema

    async def save_bytes_as_file(
        self,
        db: AsyncSession,
        content: bytes,
        filename: str,
        content_type: str,
        current_user: User,
        organization: Organization,
        report_id: Optional[str] = None,
        completion_id: Optional[str] = None,
        source_connection_id: Optional[str] = None,
        source_ref: Optional[str] = None,
    ) -> File:
        """Persist raw bytes (e.g. an inbound email attachment) as a report File.

        Mirrors ``upload_file`` but takes bytes instead of an ``UploadFile``:
        writes to disk, creates the row, optionally links to a report, and
        generates a preview. Returns the ``File`` ORM object.

        ``source_connection_id`` / ``source_ref`` record where a copied file
        came from (a picked Google Drive / OneDrive file) WITHOUT changing its
        ``source_kind``: it stays ``'upload'`` so the prompt-box treats it as a
        user attachment chip (a 'connector' kind would be hidden as agent-owned
        — see ``is_agent_owned_file``).
        """
        # An inbound attachment's name comes off a MIME header — legacy
        # codepages are routine there, so scrub it before it becomes both the
        # stored name and the on-disk path (see upload_file).
        safe_name = short_filename(
            os.path.basename(storage_safe_name(filename or "")) or "attachment", MAX_NAME_BYTES)
        unique_filename = stored_filename(safe_name)
        file_location = f"uploads/files/{unique_filename}"

        # Same shadowed-mount hazard as upload_file — see the note there.
        os.makedirs(os.path.dirname(file_location), exist_ok=True)

        async with aiofiles.open(file_location, "wb") as buffer:
            await buffer.write(content)
        await _persist_or_fail(file_location, content_type)

        db_file = File(
            filename=safe_name,
            content_type=content_type or "application/octet-stream",
            path=file_location,
            user_id=current_user.id,
            organization_id=organization.id,
            source_connection_id=source_connection_id,
            source_ref=source_ref,
        )
        db.add(db_file)
        await db.commit()
        await db.refresh(db_file)

        if report_id:
            if completion_id:
                # Associate with the report but tag with the completion, so the
                # file is available to the agent (report.files -> <files> context
                # and read_file) while staying hidden from the user's composer
                # attachment tray (which hides completion-tagged files).
                await db.execute(
                    report_file_association.insert().values(
                        report_id=report_id, file_id=db_file.id, completion_id=completion_id
                    )
                )
                await db.commit()
                await db.refresh(db_file)
            else:
                stmt = select(Report).filter(Report.id == report_id)
                result = await db.execute(stmt)
                report = result.scalar_one_or_none()
                if report:
                    report.files.append(db_file)
                    await db.commit()
                    await db.refresh(report)

        try:
            db_file.preview = await asyncio.to_thread(generate_file_preview, db_file)
            db.add(db_file)
            await db.commit()
            await db.refresh(db_file)
        except Exception as e:  # noqa: BLE001 — preview is best-effort
            logger.warning(f"Failed to generate preview for {db_file.filename}: {e}")

        return db_file
    
    async def attach_existing_file(
        self, db: AsyncSession, file_id: str, organization: Organization,
        current_user: User, report_id: Optional[str] = None,
    ) -> FileSchema:
        """Return a file the user already owns, optionally linking it to a report
        without re-uploading it — the picker's "Recent uploads" path. The file
        must be this user's own upload in this org (404 otherwise, so other
        users' file ids don't leak). Only genuine uploads qualify: an
        agent-fetched or tool-produced row (source_kind 'connector'/'artifact'/
        'artifact_resource') is excluded even when the caller owns it, matching
        the 'upload'-only filter Recent uploads lists with and what
        user_can_view_file allows for ordinary file access. With no report_id
        (the home screen, before a report exists) it just validates ownership
        and hands the file back as a chip. Idempotent: re-attaching an
        already-linked file is a no-op."""
        file = await db.get(File, file_id)
        # Mirror is_agent_owned_file's convention: a null/empty source_kind is a
        # legacy plain upload.
        kind = (getattr(file, 'source_kind', '') or '') if file is not None else ''
        if (file is None or str(file.organization_id) != str(organization.id)
                or str(file.user_id) != str(current_user.id)
                or (kind or 'upload') != 'upload'):
            raise HTTPException(status_code=404, detail="File not found")

        if report_id:
            existing = (await db.execute(
                select(report_file_association).filter_by(report_id=report_id, file_id=file_id)
            )).first()
            if not existing:
                stmt = select(Report).filter(
                    Report.id == report_id, Report.organization_id == organization.id,
                )
                report = (await db.execute(stmt)).scalar_one_or_none()
                if not report:
                    raise HTTPException(status_code=404, detail="Report not found")
                report.files.append(file)
                await db.commit()
                await db.refresh(file)
        return FileSchema.from_orm(file)

    async def remove_file_from_report(self, db: AsyncSession, file_id: str, report_id: str, organization: Organization, current_user: User):
        stmt = select(Report).filter(Report.id == report_id, Report.organization_id == organization.id)
        result = await db.execute(stmt)
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # Only the association is looked up: whether some file with this id
        # exists elsewhere (another report/org) must not change the answer.
        stmt = select(report_file_association).filter_by(
            report_id=report_id, file_id=file_id
        )
        result = await db.execute(stmt)
        association = result.first()
        if not association:
            raise HTTPException(status_code=404, detail="File not found")

        await db.execute(
            report_file_association.delete().where(
                (report_file_association.c.report_id == report_id) &
                (report_file_association.c.file_id == file_id)
            )
        )
        await db.commit()

        return True
        
    # How many files one bulk delete may name.
    BULK_DELETE_MAX = 2000

    async def delete_files(self, db: AsyncSession, file_ids: list, organization: Organization, current_user: User) -> dict:
        """Delete files for good: the row, every link to it, and its bytes.

        Only the user who created a file (their upload, or the tool output of
        their run) may delete it — admins included: the Files page lists only
        your own files, and nobody deletes a file they cannot see there. A
        file backing a dashboard resource or a published dashboard release is
        refused — the dashboard owns it. Every id is checked; refusals are
        reported per id and do not stop the others.

        Returns ``{"deleted": [ids], "failed": [{"id", "error_code", "reason"}]}``.
        """
        from app.errors import ErrorCode

        ids = list(dict.fromkeys(str(i) for i in (file_ids or []) if i))
        result = {"deleted": [], "failed": []}
        if not ids:
            return result

        rows = {
            str(f.id): f for f in (await db.execute(
                select(File).where(File.id.in_(ids), File.organization_id == str(organization.id))
            )).scalars().all()
        }
        in_use = await files_in_use(db, ids)

        from app.models.folder import folder_files
        from app.core.permission_resolver import resolve_permissions
        placements = {}
        for fid, folder in (await db.execute(select(folder_files.c.file_id, folder_files.c.folder_id)
                                             .where(folder_files.c.file_id.in_(ids)))).all():
            placements.setdefault(fid, set()).add(folder)
        rights = await resolve_permissions(db, current_user.id, organization.id)
        doomed = []
        for fid in ids:
            f = rows.get(fid)
            # Another org's id, or someone else's file: same answer, so ids
            # from elsewhere do not leak.
            folders = placements.get(fid, set()) | ({f.owner_folder_id} if f and f.owner_folder_id else set())
            if f is None or str(f.user_id) != str(current_user.id) or any(
                not rights.has_resource_permission("folder", folder, "manage_files") for folder in folders
            ):
                result["failed"].append({"id": fid, "error_code": ErrorCode.FILE_NOT_FOUND.value, "reason": "not found"})
            elif fid in in_use or f.source_kind == "artifact_resource":
                result["failed"].append({"id": fid, "error_code": ErrorCode.FILE_IN_USE.value, "reason": "used by a dashboard"})
            else:
                doomed.append(f)
        result["deleted"] = await purge_files(db, doomed)
        return result

    async def get_files(self, db: AsyncSession, organization: Organization, current_user: User):
        """Files the user may reference (the @-mention picker): their own
        uploads plus the libraries of agents and projects they can see (every
        file, for a full admin). The Files page uses ``list_my_files``."""
        from app.services.file_access_service import visible_files_clause

        stmt = select(File).filter(File.organization_id == organization.id)
        scope = await visible_files_clause(db, current_user, organization)
        if scope is not None:
            stmt = stmt.filter(scope)
        return (await db.execute(stmt)).scalars().all()

    async def list_my_files(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        source_kind: Optional[str] = None,
        q: Optional[str] = None,
        limit: Optional[int] = None,
    ):
        """The Files page: the user's own files — their uploads and the output
        of their runs — with tags, schemas and whether each can be deleted.

        Admins included. Another user's files (uploads in their private
        reports, raw tool output from their runs) are reached through the
        report they belong to, not listed here. Dashboard-owned files are
        left out: the dashboard manages them.

        The prompt-box picker's "Recent uploads" narrows the same listing:
          - `source_kind` — e.g. 'upload' to exclude agent-fetched/tool files.
          - `q`           — case-insensitive filename substring match.
          - `limit`       — keep only the newest N.
        """
        from app.services import file_access_service
        stmt = select(File).where(
            File.organization_id == str(organization.id),
            File.user_id == str(current_user.id),
            await file_access_service.visible_files_clause(db, current_user, organization),
            or_(File.source_kind.is_(None), File.source_kind != "artifact_resource"),
        ).order_by(File.created_at.desc())
        if source_kind:
            stmt = stmt.filter(File.source_kind == source_kind)
        if q and q.strip():
            # ilike → lower(..) LIKE lower(..) on both Postgres and SQLite, so
            # the match is case-insensitive without relying on a SQLite quirk.
            stmt = stmt.filter(File.filename.ilike(f"%{q.strip()}%"))
        if limit:
            stmt = stmt.limit(max(1, limit))
        files = (await db.execute(stmt)).scalars().all()
        if not files:
            return []

        ids = [str(f.id) for f in files]
        in_use = await files_in_use(db, ids)
        tags: dict = {}
        for t in (await db.execute(select(FileTag).where(FileTag.file_id.in_(ids)))).scalars().all():
            tags.setdefault(str(t.file_id), []).append(t)
        schemas: dict = {}
        for sc in (await db.execute(select(SheetSchema).where(SheetSchema.file_id.in_(ids)))).scalars().all():
            schemas.setdefault(str(sc.file_id), []).append(sc)

        for file in files:
            fid = str(file.id)
            file.can_delete = fid not in in_use
            file.tags = tags.get(fid, [])
            file.schemas = schemas.get(fid, [])
        return files

    async def get_files_by_report(self, db: AsyncSession, report_id: str, organization: Organization, current_user: User):
        from sqlalchemy.orm import lazyload

        from app.models.report_data_source_association import report_data_source_association
        from app.services.file_access_service import user_can_view_report

        stmt = select(Report).options(lazyload("*")).filter(
            Report.id == report_id, Report.organization_id == organization.id,
        )
        result = await db.execute(stmt)
        report = result.scalar_one_or_none()
        # A report's files are its conversation's attachments, so they follow
        # the conversation's sharing. 404 rather than 403 so private report
        # ids don't leak.
        if not report or not await user_can_view_report(db, current_user, organization, report):
            raise HTTPException(status_code=404, detail="Report not found")

        # Query files with completion_id from the association table
        stmt = (
            select(File, report_file_association.c.completion_id)
            .join(report_file_association, File.id == report_file_association.c.file_id)
            .where(report_file_association.c.report_id == report_id)
        )
        result = await db.execute(stmt)
        rows = result.all()

        # File ids inherited from any of the report's data sources. We
        # treat any overlap as inherited — collisions with user-uploaded
        # files are vanishingly unlikely in practice.
        inherited_stmt = (
            select(data_source_file_association.c.file_id)
            .join(
                report_data_source_association,
                data_source_file_association.c.data_source_id ==
                report_data_source_association.c.data_source_id,
            )
            .where(report_data_source_association.c.report_id == report_id)
        )
        inherited_res = await db.execute(inherited_stmt)
        inherited_ids = {str(r[0]) for r in inherited_res.all()}

        # Build response with completion_id and inheritance flag included
        files_with_completion = []
        for file, completion_id in rows:
            file_dict = FileSchema.from_orm(file).dict()
            file_dict['completion_id'] = str(completion_id) if completion_id else None
            file_dict['from_data_source'] = is_agent_owned_file(file, inherited_ids)
            files_with_completion.append(FileSchemaWithCompletionId(**file_dict))

        return files_with_completion

    async def get_files_by_data_source(
        self,
        db: AsyncSession,
        data_source_id: str,
        organization: Organization,
    ) -> list[AgentFileSchema]:
        ds_stmt = select(DataSource).filter(
            DataSource.id == data_source_id,
            DataSource.organization_id == organization.id,
        )
        ds_result = await db.execute(ds_stmt)
        data_source = ds_result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        files_stmt = (
            select(File)
            .join(data_source_file_association, File.id == data_source_file_association.c.file_id)
            .where(data_source_file_association.c.data_source_id == data_source_id)
        )
        files_res = await db.execute(files_stmt)
        files = files_res.scalars().all()
        return [AgentFileSchema.from_orm(f) for f in files]

    async def remove_file_from_data_source(
        self,
        db: AsyncSession,
        file_id: str,
        data_source_id: str,
        organization: Organization,
        current_user: User,
    ):
        ds_stmt = select(DataSource).filter(
            DataSource.id == data_source_id,
            DataSource.organization_id == organization.id,
        )
        ds_result = await db.execute(ds_stmt)
        data_source = ds_result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        assoc_stmt = select(data_source_file_association).filter_by(
            data_source_id=data_source_id, file_id=file_id
        )
        assoc_result = await db.execute(assoc_stmt)
        if not assoc_result.first():
            raise HTTPException(status_code=404, detail="File is not associated with this data source")

        await db.execute(
            data_source_file_association.delete().where(
                (data_source_file_association.c.data_source_id == data_source_id) &
                (data_source_file_association.c.file_id == file_id)
            )
        )
        await db.commit()
        return True

    # ==========================================================================
    # DEPRECATED: LLM-based schema extraction methods
    # These methods are no longer called during file upload.
    # We now use raw preview generation instead (see generate_file_preview).
    # Kept for backward compatibility and potential manual re-processing.
    # ==========================================================================
    
    async def _create_sheet_schemas_legacy(self, db: AsyncSession, file: File, model):
        """
        DEPRECATED: LLM-based Excel schema extraction.
        
        This method uses LLM to extract structured schema from Excel files.
        It is no longer called during upload - we now use raw previews instead.
        Kept for backward compatibility if manual schema extraction is needed.
        """
        import warnings
        warnings.warn(
            "_create_sheet_schemas_legacy is deprecated. Use generate_file_preview instead.",
            DeprecationWarning,
            stacklevel=2
        )
        await storage.aensure_local(file.path)
        
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
        import xlrd
        from app.ai.agents.excel import ExcelAgent
        
        sheet_names = []
        workbook = None

        if file.content_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            try:
                workbook = load_workbook(filename=file.path, read_only=True)
                sheet_names = workbook.sheetnames
            except InvalidFileException as e:
                raise HTTPException(status_code=400, detail=f"Failed to process .xlsx file: {e}")
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Error processing Excel file: {e}")
        
        elif file.content_type == "application/vnd.ms-excel":
            try:
                workbook = xlrd.open_workbook(filename=file.path)
                sheet_names = workbook.sheet_names()
            except xlrd.XLRDError as e:
                raise HTTPException(status_code=400, detail=f"Failed to process .xls file: {e}")
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Error processing Excel file: {e}")

        if not sheet_names:
            return 0

        try:
            processed_sheets_count = 0
            for index, sheet_name in enumerate(sheet_names):
                ea = ExcelAgent(file, model)
                # Offload — `get_schema` ultimately calls sync
                # `LLM.inference` which can't run its usage-limit check
                # from an active event loop without a wired `loop`.
                schema = await asyncio.to_thread(ea.get_schema, index)

                if schema and "sheet_name" in schema:
                    sc = SheetSchema(
                        sheet_name=schema["sheet_name"],
                        sheet_index=index,
                        schema=schema,
                        file_id=file.id
                    )
                    db.add(sc)
                    processed_sheets_count += 1

            if processed_sheets_count > 0:
                await db.commit()
            return processed_sheets_count
        
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Error processing sheet schemas: {e}")

        finally:
            if hasattr(workbook, 'close') and callable(workbook.close):
                workbook.close()

    async def _process_pdf_legacy(self, db: AsyncSession, file: File, model):
        """
        DEPRECATED: LLM-based PDF tag extraction.
        
        This method uses LLM to extract semantic tags from PDF files.
        It is no longer called during upload - we now use raw text preview instead.
        Kept for backward compatibility if manual tag extraction is needed.
        """
        import warnings
        warnings.warn(
            "_process_pdf_legacy is deprecated. Use generate_file_preview instead.",
            DeprecationWarning,
            stacklevel=2
        )
        await storage.aensure_local(file.path)
        
        import tiktoken
        from app.ai.agents.doc.doc import DocAgent
        
        da = DocAgent(file, model)
        content = da.get_content()

        tags = []   
        tokenizer = tiktoken.get_encoding("cl100k_base")

        tokens = tokenizer.encode(content)
        chunk_size = 100000
        overlap = 300

        for i in range(0, len(tokens), chunk_size - overlap):
            chunk = tokenizer.decode(tokens[i:i+chunk_size])
            # Offload to a thread — `get_tags_from_text` calls sync
            # `LLM.inference`, whose pre-call usage-limit check raises
            # when invoked from a running event loop with no `loop` set.
            new_tags = await asyncio.to_thread(da.get_tags_from_text, chunk, tags)
            tags.extend(new_tags)
        
        file_tags = []
        
        for tag in tags:
            file_tag = FileTag(
                key=tag["tag"],
                value=tag["value"],
                file_id=file.id
            )
            file_tags.append(file_tag)
        
        for file_tag in file_tags:
            db.add(file_tag)
        await db.commit()
        
        return tags


    async def create_or_get_report_file_association(self, db: AsyncSession, report_id: str, file_id: str):
        # 1. Fetch Report and File
        report_stmt = select(Report).where(Report.id == report_id)
        report_result = await db.execute(report_stmt)
        report = report_result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail=f"Report not found: {report_id}")

        file_stmt = select(File).where(File.id == file_id)
        file_result = await db.execute(file_stmt)
        file = file_result.scalar_one_or_none()
        if not file:
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}")

        # 2. Check if association already exists (more efficient check)
        # Assuming 'files' is the relationship attribute on the Report model
        # Adjust if the relationship is defined differently
        association_exists_stmt = select(exists().where(
            report_file_association.c.report_id == report_id,
            report_file_association.c.file_id == file_id
        ))
        association_exists = await db.scalar(association_exists_stmt)

        # 3. If not associated, create the association by appending
        if not association_exists:
            try:
                # Append the file to the report's collection. SQLAlchemy handles the insert.
                # Ensure the relationship is correctly defined in your models
                # (e.g., on Report: files = relationship("File", secondary=report_file_association, backref="reports"))
                # If the relationship is defined on the File model instead (e.g., file.reports.append(report)), use that.
                report.files.append(file) 
                db.add(report) # Add the modified report to the session if needed
                await db.commit()
                await db.refresh(report) # Refresh report to potentially load the updated relationship
                logger.info(f"Association created between Report {report_id} and File {file_id}")
                return True # Indicate association was created
            except Exception as e:
                await db.rollback()
                logger.info(f"Error creating association: {e}") # Log the specific error
                # Consider raising a specific exception or HTTPException
                raise HTTPException(status_code=500, detail=f"Failed to create association: {e}")
        else:
            logger.info(f"Association already exists between Report {report_id} and File {file_id}")
            return False # Indicate association already existed
        

async def files_in_use(db: AsyncSession, file_ids: list) -> set:
    """Ids among ``file_ids`` that a dashboard owns (a resource binding or a
    published release). These are never deleted by hand or by retention."""
    from app.models.artifact_release import artifact_release_file_association
    from app.models.artifact_resource import ArtifactFileBinding

    ids = [str(i) for i in file_ids]
    if not ids:
        return set()
    bound = (await db.execute(
        select(ArtifactFileBinding.file_id).where(ArtifactFileBinding.file_id.in_(ids))
    )).all()
    released = (await db.execute(
        select(artifact_release_file_association.c.file_id)
        .where(artifact_release_file_association.c.file_id.in_(ids))
    )).all()
    return {str(r[0]) for r in bound} | {str(r[0]) for r in released}


async def purge_files(db: AsyncSession, files: list, *, discard_bytes=True) -> list:
    """Remove ``files`` for good — every link, tag and schema, the row, then
    the bytes — and commit. Callers decide which files may go. Returns the
    deleted ids."""
    from app.models.project import project_file_association

    if not files:
        return []
    ids = [str(f.id) for f in files]
    paths = [p for f in files for p in f.stored_paths]
    for table in (report_file_association, data_source_file_association, project_file_association):
        await db.execute(table.delete().where(table.c.file_id.in_(ids)))
    for model in (FileTag, SheetSchema):
        await db.execute(model.__table__.delete().where(model.file_id.in_(ids)))
    await db.execute(File.__table__.delete().where(File.id.in_(ids)))
    await db.commit()

    if discard_bytes:
        await discard_file_bytes(paths)
    return ids


async def discard_file_bytes(paths):
    # Bytes last, after the rows are gone: a failure here never leaves a row
    # that points at nothing. The bytes it could not remove are kept in
    # pending_blob_deletes and retried every night (retention/blobs.py), so a
    # deleted file does not stay in storage.
    from app.services.retention.blobs import discard_paths, remember_failed

    failed = await discard_paths(paths)
    for path, error in failed.items():
        logger.warning("file delete: could not remove %s: %s (will retry)", path, error)
    await remember_failed(failed)
