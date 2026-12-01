from typing import List, Optional, Any
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import and_, delete, func, or_
from sqlalchemy.orm import aliased
from sqlalchemy.orm.util import identity_key

from app.models.instruction_reference import InstructionReference
from app.models.instruction import Instruction
from app.models.metadata_resource import MetadataResource
from app.models.datasource_table import DataSourceTable
from app.models.organization import Organization
from app.models.connection_tool import ConnectionTool
from app.models.data_source import DataSource
from app.models.metadata_indexing_job import MetadataIndexingJob

from app.schemas.instruction_reference_schema import (
    InstructionReferenceCreate,
    InstructionReferenceSchema,
)


class InstructionReferenceService:
    async def list_for_instruction(self, db: AsyncSession, instruction_id: str) -> List[InstructionReferenceSchema]:
        stmt = select(InstructionReference).where(
            and_(InstructionReference.instruction_id == instruction_id, InstructionReference.deleted_at.is_(None))
        )
        res = await db.execute(stmt)
        items = res.scalars().all()
        organization_id = (
            await db.execute(select(Instruction.organization_id).where(Instruction.id == instruction_id))
        ).scalar_one_or_none()

        # Populate referenced objects for each item
        populated_items = []
        for item in items:
            item_data = InstructionReferenceSchema.from_orm(item).model_dump()
            
            # Fetch and add the referenced object
            referenced_obj = await self._fetch_referenced_object(
                db, item.object_type, item.object_id, organization_id
            )
            if referenced_obj:
                if item.object_type == "metadata_resource":
                    from app.schemas.metadata_resource_schema import MetadataResourceSchema
                    item_data["object"] = MetadataResourceSchema.from_orm(referenced_obj).model_dump()
                elif item.object_type == "datasource_table":
                    from app.schemas.datasource_table_schema import DataSourceTableSchema
                    item_data["object"] = DataSourceTableSchema.from_orm(referenced_obj).model_dump()
                elif item.object_type == "instruction":
                    from app.schemas.instruction_schema import InstructionSchema
                    item_data["object"] = InstructionSchema.from_orm(referenced_obj).model_dump()
            
            populated_items.append(InstructionReferenceSchema(**item_data))
        
        return populated_items

    async def replace_for_instruction(
        self,
        db: AsyncSession,
        instruction_id: str,
        references: List[InstructionReferenceCreate],
        organization: Organization,
        data_source_ids: Optional[List[str]] = None,
        carry_into_scope: bool = False,
    ) -> List[InstructionReferenceSchema]:
        # Only a save that moves the instruction to new agents may re-point its
        # stored table references. Other callers pass a narrower scope than the
        # instruction's own (e.g. one agent's reliability repair on an
        # instruction shared with other agents), and re-pointing there would
        # move or drop the references those other agents rely on.
        if carry_into_scope:
            references = await self._carry_stored_tables_into_scope(
                db, instruction_id, references or [], organization, data_source_ids
            )

        # Delete existing references
        await db.execute(
            delete(InstructionReference).where(
                and_(InstructionReference.instruction_id == instruction_id)
            )
        )

        await db.flush()

        created: List[InstructionReference] = []
        for ref in references or []:
            validated_obj = await self._validate_reference(db, ref, organization, data_source_ids)
            
            # Get display text from the validated object if not provided
            display_text = ref.display_text
            if not display_text and validated_obj:
                if hasattr(validated_obj, 'name'):
                    display_text = validated_obj.name
                elif hasattr(validated_obj, 'title'):
                    display_text = validated_obj.title
                else:
                    display_text = f"{ref.object_type}_{ref.object_id}"
            
            model = InstructionReference(
                instruction_id=instruction_id,
                object_type=ref.object_type,
                object_id=ref.object_id,
                column_name=ref.column_name,
                relation_type=ref.relation_type,
                display_text=display_text,
            )
            db.add(model)
            created.append(model)

        await db.flush()
        # The bulk DELETE/INSERT above bypasses an Instruction already loaded in
        # this session: its `references` keep the old list, and with
        # expire_on_commit=False they stay stale past the commit too — so a PUT
        # response or version snapshot built from it carried the pre-update set.
        loaded = db.identity_map.get(identity_key(Instruction, str(instruction_id)))
        if loaded is not None:
            await db.refresh(loaded, ["references"])
        return [InstructionReferenceSchema.from_orm(m) for m in created]

    async def _carry_stored_tables_into_scope(
        self,
        db: AsyncSession,
        instruction_id: str,
        references: List[InstructionReferenceCreate],
        organization: Organization,
        data_source_ids: Optional[List[str]],
    ) -> List[InstructionReferenceCreate]:
        """Re-point the table references the instruction already holds at the
        agents it is being saved for.

        Each agent has its own row for a table of a shared connection, so a
        stored reference names one agent's row. When the scope moves to other
        agents, that reference follows the same connection table into the new
        scope, and is left out when no agent there has the table. A stored row
        with no connection table cannot be matched, and a reference the
        instruction does not hold yet is not this method's business: both are
        returned untouched, so validation still rejects them outside the scope.
        """
        if not data_source_ids or not references:
            return references

        stored_table_ids = set((await db.execute(
            select(InstructionReference.object_id).where(
                InstructionReference.instruction_id == instruction_id,
                InstructionReference.object_type == "datasource_table",
            )
        )).scalars().all())
        candidate_ids = [r.object_id for r in references
                         if r.object_type == "datasource_table" and r.object_id in stored_table_ids]
        if not candidate_ids:
            return references

        outside = {
            table.id: table for table in (await db.execute(
                _org_datasource_tables(organization.id).where(
                    DataSourceTable.id.in_(candidate_ids),
                    DataSourceTable.datasource_id.notin_(data_source_ids),
                    DataSourceTable.connection_table_id.isnot(None),
                )
            )).scalars().all()
        }
        if not outside:
            return references

        in_scope_by_connection_table = {}
        for table in (await db.execute(
            _org_datasource_tables(organization.id).where(
                DataSourceTable.datasource_id.in_(data_source_ids),
                DataSourceTable.connection_table_id.in_({t.connection_table_id for t in outside.values()}),
            ).order_by(DataSourceTable.is_active.desc(), DataSourceTable.datasource_id, DataSourceTable.id)
        )).scalars().all():
            in_scope_by_connection_table.setdefault(table.connection_table_id, table)

        carried: List[InstructionReferenceCreate] = []
        seen = set()
        for ref in references:
            table = outside.get(ref.object_id) if ref.object_type == "datasource_table" else None
            if table is not None:
                twin = in_scope_by_connection_table.get(table.connection_table_id)
                if twin is None:
                    continue
                ref = ref.model_copy(update={"object_id": twin.id})
            key = (ref.object_type, ref.object_id, ref.column_name)
            if key in seen:
                continue
            seen.add(key)
            carried.append(ref)
        return carried

    async def _validate_reference(
        self,
        db: AsyncSession,
        ref: InstructionReferenceCreate,
        organization: Organization,
        data_source_ids: Optional[List[str]] = None,
    ) -> Any:
        # Validate object exists and belongs to org where applicable
        if ref.object_type == "metadata_resource":
            q = _org_metadata_resources(organization.id).where(MetadataResource.id == ref.object_id)
            res = await db.execute(q)
            obj = res.scalar_one_or_none()
            if not obj:
                raise _invalid_reference("metadata_resource not found")
            
            # Validate data source constraint if specified
            if data_source_ids and obj.data_source_id not in data_source_ids:
                raise _invalid_reference(f"metadata_resource {ref.object_id} does not belong to the selected data sources")
            
            return obj
                
        elif ref.object_type == "datasource_table":
            q = _org_datasource_tables(organization.id).where(DataSourceTable.id == ref.object_id)
            res = await db.execute(q)
            obj = res.scalar_one_or_none()

            # Fallback: the UI doesn't always pass a real DataSourceTable.id —
            # the `object_id` can be a connection-table id or a bare table name
            # (with or without a `schema.` prefix), depending on the data source
            # / connection type. If the id lookup missed, resolve the table by
            # name within the instruction's data sources.
            if not obj and data_source_ids:
                # Candidate names to match: object_id and display_text, each
                # tolerating a `schema.table` -> `table` reduction.
                candidates = []
                for raw in (ref.object_id, ref.display_text):
                    if not raw:
                        continue
                    raw = str(raw).strip()
                    candidates.append(raw)
                    if "." in raw:
                        candidates.append(raw.rsplit(".", 1)[-1])
                # De-dup, lowercase for case-insensitive comparison.
                lowered = list({c.lower() for c in candidates if c})
                if lowered:
                    name_q = _org_datasource_tables(organization.id).where(
                        and_(
                            DataSourceTable.datasource_id.in_(data_source_ids),
                            func.lower(DataSourceTable.name).in_(lowered),
                        )
                    )
                    name_res = await db.execute(name_q)
                    obj = name_res.scalars().first()
                    if obj:
                        # Rewrite the reference so the persisted FK points at the
                        # real DataSourceTable.id.
                        ref.object_id = obj.id

            if not obj:
                raise _invalid_reference("datasource_table not found")

            # Validate data source constraint if specified
            if data_source_ids and obj.datasource_id not in data_source_ids:
                raise _invalid_reference(f"datasource_table {ref.object_id} does not belong to the selected data sources")

            return obj
        elif ref.object_type == "instruction":
            q = select(Instruction).where(
                and_(
                    Instruction.id == ref.object_id,
                    Instruction.organization_id == organization.id,
                    Instruction.deleted_at.is_(None),
                )
            )
            res = await db.execute(q)
            obj = res.scalar_one_or_none()
            if not obj:
                raise _invalid_reference("instruction not found")
            return obj
        elif ref.object_type == "connection_tool":
            from app.models.connection import Connection
            q = (
                select(ConnectionTool)
                .join(Connection, ConnectionTool.connection_id == Connection.id)
                .where(
                    and_(
                        ConnectionTool.id == ref.object_id,
                        Connection.organization_id == organization.id,
                        ConnectionTool.deleted_at.is_(None),
                    )
                )
            )
            res = await db.execute(q)
            obj = res.scalar_one_or_none()
            if not obj:
                raise _invalid_reference("connection_tool not found")
            return obj
        else:
            raise _invalid_reference("unsupported object_type")
    
    async def _fetch_referenced_object(
        self, db: AsyncSession, object_type: str, object_id: str, organization_id: Optional[str]
    ) -> Optional[Any]:
        """Fetch the referenced object by type and ID.

        The object must belong to ``organization_id`` (the organization of the
        instruction holding the reference); anything else reads as missing.
        """
        if not organization_id:
            return None
        try:
            if object_type == "metadata_resource":
                q = _org_metadata_resources(organization_id).where(MetadataResource.id == object_id)
                res = await db.execute(q)
                return res.scalar_one_or_none()
            elif object_type == "datasource_table":
                q = _org_datasource_tables(organization_id).where(DataSourceTable.id == object_id)
                res = await db.execute(q)
                return res.scalar_one_or_none()
            elif object_type == "instruction":
                q = select(Instruction).where(
                    Instruction.id == object_id, Instruction.organization_id == organization_id
                )
                res = await db.execute(q)
                return res.scalar_one_or_none()
            elif object_type == "connection_tool":
                from app.models.connection import Connection
                q = (
                    select(ConnectionTool)
                    .join(Connection, ConnectionTool.connection_id == Connection.id)
                    .where(ConnectionTool.id == object_id, Connection.organization_id == organization_id)
                )
                res = await db.execute(q)
                return res.scalar_one_or_none()
        except Exception:
            return None
        return None


def _invalid_reference(detail: str) -> HTTPException:
    # A reference that cannot be resolved inside the organization is a client
    # error, whether the id is unknown or belongs elsewhere.
    return HTTPException(status_code=400, detail=detail)


def _org_metadata_resources(organization_id: str):
    """Metadata resources of one organization.

    A resource belongs to its data source's organization. One indexed from an
    organization-level repository has no data source; it is then placed by
    its own organization, its owning instruction, or its indexing job.
    """
    owner = aliased(Instruction)
    return (
        select(MetadataResource)
        .outerjoin(DataSource, MetadataResource.data_source_id == DataSource.id)
        .outerjoin(owner, MetadataResource.instruction_id == owner.id)
        .outerjoin(MetadataIndexingJob, MetadataResource.metadata_indexing_job_id == MetadataIndexingJob.id)
        .where(
            or_(
                DataSource.organization_id == organization_id,
                and_(
                    MetadataResource.data_source_id.is_(None),
                    or_(
                        MetadataResource.organization_id == organization_id,
                        owner.organization_id == organization_id,
                        MetadataIndexingJob.organization_id == organization_id,
                    ),
                ),
            )
        )
    )


def _org_datasource_tables(organization_id: str):
    """Data source tables of one organization (through their data source)."""
    return (
        select(DataSourceTable)
        .join(DataSource, DataSourceTable.datasource_id == DataSource.id)
        .where(DataSource.organization_id == organization_id)
    )
