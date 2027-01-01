"""
Demo Data Source Service

Handles listing and installing demo data sources.
"""

from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.models.data_source import DataSource
from app.models.user import User
from app.models.organization import Organization
from app.schemas.demo_data_source_schema import (
    DEMO_DATA_SOURCES,
    DemoDataSourceDefinition,
    DemoDataSourceListItem,
    DemoDataSourceInstallResponse,
    get_demo_data_source,
    list_demo_data_sources as list_demo_definitions,
)

import json
import logging

from app.core.telemetry import telemetry

logger = logging.getLogger(__name__)


# Marker key stored in config to identify demo data sources
DEMO_ID_KEY = "demo_id"


from app.core.permission_resolver import user_can_access_data_source
from app.services.folder_service import require_folder_manager


class DemoDataSourceService:

    async def list_demo_data_sources(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
    ) -> List[DemoDataSourceListItem]:
        """
        List all available demo data sources with their installation status.
        """
        # Get all demo definitions
        demos = list_demo_definitions()

        # Check which ones are already installed for this organization
        installed_demos = await self._get_installed_demos(db, organization.id)

        result = []
        for demo in demos:
            installed_ds = installed_demos.get(demo.id)
            if installed_ds and not await user_can_access_data_source(db, current_user.id, organization.id, installed_ds):
                installed_ds = None
            result.append(
                DemoDataSourceListItem(
                    id=demo.id,
                    name=demo.name,
                    description=demo.description,
                    type=demo.type,
                    installed=installed_ds is not None,
                    installed_data_source_id=installed_ds.id if installed_ds else None,
                )
            )

        return result

    async def install_demo_data_source(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        demo_id: str,
        folder_id: str | None = None,
    ) -> DemoDataSourceInstallResponse:
        """
        Install a demo data source for the organization.
        
        If already installed, returns the existing data source.
        """
        # Get demo definition
        demo = get_demo_data_source(demo_id)
        if not demo:
            return DemoDataSourceInstallResponse(
                success=False,
                message=f"Demo data source '{demo_id}' not found",
            )

        if folder_id is not None:
            await require_folder_manager(db, organization.id, current_user.id, folder_id)
        # Check if already installed
        existing = await self._get_installed_demo(db, organization.id, demo_id)
        if existing:
            if not await user_can_access_data_source(db, current_user.id, organization.id, existing):
                return DemoDataSourceInstallResponse(success=False, message="Demo unavailable")
            return DemoDataSourceInstallResponse(
                success=True,
                message=f"Demo data source '{demo.name}' is already installed",
                data_source_id=existing.id,
                already_installed=True,
            )

        # A failure below rolls back, which expires these: keep the plain ids.
        organization_id, user_id = str(organization.id), str(current_user.id)
        # Create the data source
        try:
            data_source = await self._create_demo_data_source(
                db=db,
                organization=organization,
                current_user=current_user,
                demo=demo,
                folder_id=folder_id,
            )

            # Telemetry: track demo data source creation (consistent with regular data sources)
            try:
                await telemetry.capture(
                    "data_source_created",
                    {
                        "data_source_id": str(data_source.id),
                        "type": f"{demo.type}-demo",
                        "is_public": data_source.is_public,
                        "auth_policy": "system_only",
                        "use_llm_sync": False,
                        "from_existing_connection": False,
                    },
                    user_id=current_user.id,
                    org_id=organization.id,
                )
            except Exception:
                pass  # Never fail the request due to telemetry

            return DemoDataSourceInstallResponse(
                success=True,
                message=f"Successfully installed '{demo.name}'",
                data_source_id=data_source.id,
                already_installed=False,
            )

        except Exception as e:
            await db.rollback()
            # Two installs at once: the other one took the name first.
            installed = await self._get_installed_demo(db, organization_id, demo_id)
            if installed and await user_can_access_data_source(db, user_id, organization_id, installed):
                return DemoDataSourceInstallResponse(
                    success=True,
                    message=f"Demo data source '{demo.name}' is already installed",
                    data_source_id=installed.id,
                    already_installed=True,
                )
            logger.error("Failed to install demo data source %s", demo_id, exc_info=e)
            return DemoDataSourceInstallResponse(
                success=False,
                message=f"Could not install '{demo.name}'. Please try again.",
            )

    async def _leftover_connection(self, db: AsyncSession, organization_id: str, demo: DemoDataSourceDefinition):
        """The connection a deleted agent of this demo left behind (deleting an
        agent keeps its connections), still pointing at the demo's own file.
        None is linked to an agent: the demo would count as installed."""
        from app.models.connection import Connection
        connections = (await db.execute(
            select(Connection)
            .where(Connection.organization_id == organization_id, Connection.type == demo.type)
            .order_by(Connection.created_at)
        )).scalars().all()
        for connection in connections:
            config = connection.config if isinstance(connection.config, dict) else json.loads(connection.config or "{}")
            if config.get(DEMO_ID_KEY) == demo.id and all(config.get(k) == v for k, v in demo.config.items()):
                return connection
        return None

    async def _create_demo_data_source(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        demo: DemoDataSourceDefinition,
        folder_id: str | None = None,
    ) -> DataSource:
        """
        Create a data source from a demo definition.
        
        This bypasses the normal registry dev_only check since demos
        are explicitly whitelisted.
        """
        # Build config with demo_id marker
        config = demo.config.copy()
        config[DEMO_ID_KEY] = demo.id

        # The Connection first: the one an earlier install left, or a new one.
        from app.models.connection import Connection
        from app.services.demo_data.installer import unique_name
        connection = await self._leftover_connection(db, str(organization.id), demo)
        if connection is not None:
            connection.is_active = True
        else:
            connection = Connection(
                name=await unique_name(db, Connection, organization.id, demo.connection_name or demo.name),
                type=demo.type,
                config=json.dumps(config),
                organization_id=str(organization.id),
                is_active=True,
                auth_policy="system_only",
            )

            # Encrypt credentials on connection (even if empty, for consistency)
            if demo.credentials:
                connection.encrypt_credentials(demo.credentials)

            db.add(connection)
            await db.flush()

        name = await unique_name(db, DataSource, organization.id, demo.name)
        if name != demo.name and await self._get_installed_demo(db, organization.id, demo.id):
            # Not someone's own agent of that name but this demo, installed by
            # another request since the caller checked: never a second copy.
            raise RuntimeError(f"demo {demo.id} was installed meanwhile")

        # Create the data source (Domain)
        data_source = DataSource(
            name=name,
            organization_id=organization.id,
            is_public=folder_id is None,
            folder_id=folder_id,
            is_active=True,  # Explicitly set active
            use_llm_sync=False,
            owner_user_id=current_user.id,
            description=demo.description,
            conversation_starters=demo.conversation_starters if demo.conversation_starters else None,
        )

        db.add(data_source)
        await db.flush()
        
        # Associate data source with connection via junction table
        from app.models.domain_connection import domain_connection
        await db.execute(
            domain_connection.insert().values(
                data_source_id=data_source.id,
                connection_id=connection.id
            )
        )
        
        await db.commit()
        
        # Reload with connections eagerly loaded
        from sqlalchemy.orm import selectinload
        result = await db.execute(
            select(DataSource)
            .where(DataSource.id == data_source.id)
            .options(selectinload(DataSource.connections))
        )
        data_source = result.scalar_one()

        logger.info(
            f"Created demo data source: {demo.name} (id={data_source.id}) "
            f"for org={organization.id}"
        )

        # Add the creator as a member with full manage rights. Mirror the
        # real create paths (DataSourceService.create_data_source) via the
        # shared helper so the creator gets BOTH the legacy membership and
        # the RBAC `manage` grant. Hand-rolling only the legacy membership
        # (as this did before) left a non-admin installer able to see the
        # demo in their list yet failing every `manage` resource check on
        # it. _create_memberships commits internally.
        from app.services.data_source_service import DataSourceService
        await DataSourceService()._create_memberships(
            db, data_source, [current_user.id], permissions=["manage"]
        )

        # Load and save tables from the data source
        await self._load_tables(db, data_source, organization, current_user)

        # Test connection to set proper status
        await self._test_connection(db, data_source, organization, current_user)

        # Create instructions for this data source
        await self._create_instructions(db, data_source, organization, current_user, demo)

        return data_source

    async def _test_connection(
        self,
        db: AsyncSession,
        data_source: DataSource,
        organization: Organization,
        current_user: User,
    ):
        """
        Test the connection to ensure proper status is set.
        """
        from app.services.data_source_service import DataSourceService
        
        try:
            ds_service = DataSourceService()
            result = await ds_service.test_data_source_connection(
                db=db,
                data_source_id=data_source.id,
                organization=organization,
                current_user=current_user,
            )
            logger.info(f"Connection test for demo data source {data_source.name}: {result}")
        except Exception as e:
            logger.warning(f"Failed to test connection for demo data source {data_source.name}: {e}")

    async def _create_instructions(
        self,
        db: AsyncSession,
        data_source: DataSource,
        organization: Organization,
        current_user: User,
        demo: DemoDataSourceDefinition,
    ):
        """
        Create instructions for the demo data source.
        """
        if not demo.instructions:
            return

        from app.services.instruction_service import InstructionService
        from app.schemas.instruction_schema import InstructionCreate

        try:
            instruction_service = InstructionService()
            
            # === Build System Integration ===
            # Create a single build for all demo instructions
            demo_build = None
            try:
                from app.services.build_service import BuildService
                build_service = BuildService()
                demo_build = await build_service.get_or_create_draft_build(
                    db,
                    organization.id,
                    source='user',
                    user_id=current_user.id
                )
                logger.debug(f"Created demo build {demo_build.id} for data source {data_source.name}")
            except Exception as build_error:
                logger.warning(f"Failed to create demo build: {build_error}")
            
            created_count = 0
            for instruction_text in demo.instructions:
                # Scope each demo instruction to THIS newly created data source.
                # (Do NOT pass force_global — these must stay associated with the
                # demo agent, not leak in as global/all-agent instructions.)
                instruction_data = InstructionCreate(
                    text=instruction_text,
                    data_source_ids=[data_source.id],
                    category="general",
                )

                created = await instruction_service.create_instruction(
                    db=db,
                    instruction_data=instruction_data,
                    current_user=current_user,
                    organization=organization,
                    build=demo_build,  # Use shared build
                    auto_finalize=False,  # Don't finalize yet
                )

                # Safety net: guarantee the association exists even if a future
                # build/version flow change ever drops it.
                try:
                    if created is not None and not any(str(ds.id) == str(data_source.id) for ds in (created.data_sources or [])):
                        await instruction_service._associate_data_sources(db, created, [data_source.id])
                except Exception as assoc_error:
                    logger.warning(f"Failed to ensure demo instruction association: {assoc_error}")
                created_count += 1
            
            # === Finalize Build ===
            if demo_build and created_count > 0:
                try:
                    await build_service.submit_build(db, demo_build.id)
                    await build_service.approve_build(db, demo_build.id, approved_by_user_id=current_user.id)
                    await build_service.promote_build(db, demo_build.id)
                    logger.info(f"Finalized demo build {demo_build.id} with {created_count} instructions")
                except Exception as finalize_error:
                    logger.warning(f"Failed to finalize demo build: {finalize_error}")
            
            logger.info(f"Created {len(demo.instructions)} instructions for demo data source: {data_source.name}")
        except Exception as e:
            # Log but don't fail - the data source is still created
            logger.warning(f"Failed to create instructions for demo data source {data_source.name}: {e}")

    async def _load_tables(
        self,
        db: AsyncSession,
        data_source: DataSource,
        organization: Organization,
        current_user: User,
    ):
        """
        Load tables from the demo data source connection.

        Uses ConnectionService.refresh_schema to create ConnectionTable records,
        then syncs them to DataSourceTable records. This ensures demo connections
        can be linked to other domains later.
        """
        from app.services.connection_service import ConnectionService
        from app.services.data_source_service import DataSourceService

        try:
            if not data_source.connections:
                logger.warning(f"Demo data source {data_source.name} has no connections")
                return

            connection = data_source.connections[0]

            # Step 1: Refresh schema to create ConnectionTable records
            conn_service = ConnectionService()
            await conn_service.refresh_schema(
                db=db,
                connection=connection,
                current_user=current_user,
            )
            logger.info(f"Created ConnectionTable records for demo connection: {connection.name}")

            # Step 2: Sync ConnectionTable records to DataSourceTable records
            ds_service = DataSourceService()
            await ds_service.sync_domain_tables_from_connection(
                db=db,
                data_source=data_source,
                connection=connection,
                max_auto_select=9999,  # Activate all tables for demos
            )
            # refresh_schema already synced this agent's tables (inactive, as for
            # any existing agent), so the sync above saw existing rows and kept
            # them off. A demo is useful only with every table on.
            from sqlalchemy import update
            from app.models.datasource_table import DataSourceTable
            await db.execute(
                update(DataSourceTable)
                .where(DataSourceTable.datasource_id == data_source.id)
                .values(is_active=True)
            )
            await db.commit()
            logger.info(f"Loaded tables for demo data source: {data_source.name}")
        except Exception as e:
            # Log but don't fail - the data source is still created
            logger.warning(f"Failed to load tables for demo data source {data_source.name}: {e}")

    async def _get_installed_demos(
        self,
        db: AsyncSession,
        organization_id: str,
    ) -> dict[str, DataSource]:
        """
        Get all installed demo data sources for an organization.
        
        Returns a dict mapping demo_id -> DataSource.
        """
        from sqlalchemy.orm import selectinload, lazyload

        # Query all data sources for this org with their connections.
        # lazyload("*") suppresses DataSource's model-level lazy="selectin"
        # cascade — the demo lookup only needs each connection's config to
        # find the demo_id marker.
        stmt = select(DataSource).where(
            DataSource.organization_id == organization_id
        ).options(
            lazyload("*"),
            selectinload(DataSource.connections).options(lazyload("*")),
        )
        result = await db.execute(stmt)
        data_sources = result.scalars().all()

        # Filter to those that have a demo_id in their config (from any connection)
        installed = {}
        for ds in data_sources:
            if not ds.connections:
                continue
            # Check ALL connections for demo_id marker (not just the first one)
            demo_id = None
            for conn in ds.connections:
                config = conn.config if isinstance(conn.config, dict) else json.loads(conn.config or "{}")
                demo_id = config.get(DEMO_ID_KEY)
                if demo_id:
                    break  # Found a demo connection
            if demo_id and demo_id in DEMO_DATA_SOURCES:
                installed[demo_id] = ds

        return installed

    async def _get_installed_demo(
        self,
        db: AsyncSession,
        organization_id: str,
        demo_id: str,
    ) -> Optional[DataSource]:
        """
        Check if a specific demo is already installed.
        """
        installed = await self._get_installed_demos(db, organization_id)
        return installed.get(demo_id)
