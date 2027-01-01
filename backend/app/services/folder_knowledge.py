"""Access to knowledge attached to an exact folder."""

from fastapi import HTTPException
from sqlalchemy import or_, select

from app.core.permission_resolver import resolve_permissions
from app.models.folder import Folder, folder_eval_suites, folder_files, folder_instructions
from app.models.instruction import Instruction, instruction_data_source_association
from app.models.file import File
from app.models.eval import TestSuite


RESOURCES = {
    "instructions": (Instruction, folder_instructions, folder_instructions.c.instruction_id, "manage_instructions"),
    "files": (File, folder_files, folder_files.c.file_id, "manage_files"),
    "evals": (TestSuite, folder_eval_suites, folder_eval_suites.c.suite_id, "manage_evals"),
}


async def require_capability(db, org, user, folder_id, capability):
    folder = await db.scalar(
        select(Folder.id).where(Folder.id == folder_id, Folder.organization_id == org.id, Folder.deleted_at.is_(None))
    )
    rights = await resolve_permissions(db, user.id, org.id)
    if not folder or not rights.has_resource_permission("folder", folder_id, capability):
        raise HTTPException(403, "Folder unavailable")
    return rights


def instruction_scope(agent_ids, folder_id=None):
    """Use the current live placement as an upper bound even for historical builds."""
    ds = instruction_data_source_association
    has_ds = select(ds.c.instruction_id).where(ds.c.instruction_id == Instruction.id).exists()
    clauses = [(Instruction.scope_mode == "global") & ~has_ds]
    if agent_ids is None:
        clauses.append(has_ds)
    elif agent_ids:
        clauses.append(
            select(ds.c.instruction_id)
            .where(ds.c.instruction_id == Instruction.id, ds.c.data_source_id.in_(agent_ids))
            .exists()
        )
    if folder_id:
        clauses.append(
            select(folder_instructions.c.folder_id)
            .where(folder_instructions.c.instruction_id == Instruction.id, folder_instructions.c.folder_id.in_([folder_id] if isinstance(folder_id, str) else folder_id))
            .exists()
        )
    return or_(*clauses)


async def report_folder_files(db, org, user, report):
    from app.models.report import report_folder_ids
    files = {}
    for fid in report_folder_ids(report):
        files.update({f.id: f for f in await folder_file_library(db, org, user, fid)})
    return list(files.values())


async def folder_file_library(db, org, user, folder_id):
    if not folder_id or not user:
        return []
    rights = await resolve_permissions(db, user.id, org.id)
    if not rights.has_resource_permission("folder", folder_id, "view"):
        return []
    from app.services.file_access_service import visible_files_clause

    visible = await visible_files_clause(db, user, org)
    return list(
        await db.scalars(
            select(File)
            .join(folder_files, folder_files.c.file_id == File.id)
            .where(
                folder_files.c.folder_id == folder_id,
                File.organization_id == org.id,
                File.deleted_at.is_(None),
                File.source_kind == "upload",
                visible,
            )
        )
    )


async def require_suite_placement_edit(db, organization_id, user, suite_id):
    placements = list(await db.scalars(select(folder_eval_suites.c.folder_id).where(
        folder_eval_suites.c.suite_id == suite_id)))
    if placements:
        rights = await resolve_permissions(db, user.id, organization_id)
        if any(not rights.has_resource_permission("folder", fid, "manage_evals") for fid in placements):
            raise HTTPException(403, "Suite unavailable")


async def instruction_folder_ids(db, instruction_id):
    return list(
        await db.scalars(
            select(folder_instructions.c.folder_id)
            .where(folder_instructions.c.instruction_id == instruction_id)
            .order_by(folder_instructions.c.folder_id)
        )
    )


async def readable_folder_rules(db, org, user, folder_id, ids=None):
    from app.ai.context.builders.instruction_context_builder import InstructionContextBuilder

    query = select(folder_instructions.c.instruction_id).where(folder_instructions.c.folder_id == folder_id)
    if ids is not None:
        query = query.where(folder_instructions.c.instruction_id.in_(ids))
    attached = list(await db.scalars(query))
    builder = InstructionContextBuilder(db, org, user, data_source_ids=[], folder_id=folder_id)
    return await builder.load_instructions_by_ids(attached, load_mode_filter=None)


async def record_knowledge_scope(db, report, org, user):
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    from app.models.report import folder_report_knowledge

    from app.models.report import report_folder_ids
    for fid in report_folder_ids(report):
        files = await folder_file_library(db, org, user, fid)
        rules = await readable_folder_rules(db, org, user, fid)
        sources = [("folder", fid)] + [("files", f.id) for f in files] + [("instructions", r.id) for r in rules]
        sources += [("revision", r.version_id) for r in rules if r.version_id]
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        await db.execute(
            insert(folder_report_knowledge)
            .values([dict(report_id=report.id, folder_id=fid, kind=k, item_id=i) for k, i in sources])
            .on_conflict_do_nothing()
        )


async def can_read_knowledge_scope(db, report, org, user, rights, *, archived=frozenset(),
                                   rows=None, selected=None, cache=None):
    """Whether ``user`` may still read every folder file and rule ``report``
    was answered with.

    A caller checking many reports at once (monitoring) passes each report's
    recorded ``rows`` and ``selected`` folders, loaded for all of them in one
    query, and one ``cache`` shared across the reports. Every lookup below
    answers item by item, so it is cached per folder or per item: a folder's
    files and rules are read once per folder, an instruction revision or a
    table once, however many reports recorded them. The answers are the same
    either way."""
    if rights.has_org_permission("full_admin_access"):
        # A full admin reads every folder, file and rule; a knowledge item
        # deleted since (a missing file or revision) is not a reason to lock
        # them out of a conversation that used it.
        return True
    from app.models.report import folder_report_knowledge as history

    if rows is None:
        rows = (
            await db.execute(
                select(history.c.folder_id, history.c.kind, history.c.item_id).where(history.c.report_id == report.id)
            )
        ).all()
    if selected is None:
        from app.models.report import report_folder_ids
        selected = set(report_folder_ids(report))
    cache = {} if cache is None else cache

    async def once(key, load):
        if key not in cache:
            cache[key] = await load()
        return cache[key]

    for fid in {row.folder_id for row in rows}:
        curating = (report.mode == "training" and report.user_id == user.id and fid in selected
                    and rights.has_resource_permission("folder", fid, "manage_instructions"))
        if fid not in archived and not curating and not rights.has_resource_permission("folder", fid, "view"):
            return False
        required_files = {r.item_id for r in rows if r.folder_id == fid and r.kind == "files"}
        if fid not in archived and required_files and not required_files <= await once(
                ("files", fid), lambda: _ids(folder_file_library(db, org, user, fid))):
            return False
        required_rules = {r.item_id for r in rows if r.folder_id == fid and r.kind == "instructions"}
        if required_rules:
            if fid not in archived:
                # Every readable rule attached to the folder, then the ones
                # this report needs: the same as asking for just those ids.
                readable = await once(("rules", fid), lambda: _ids(readable_folder_rules(db, org, user, fid)))
                missing = required_rules - readable
                # A rule this reader can't load is only a reason to refuse while
                # it still applies in the folder (published, on, attached): then
                # it is hidden from *them*. One since detached, turned off or
                # deleted is gone for everyone; the recorded revisions below
                # still decide whether its content may be shown. Refusing on it
                # would lock every reader — the owner too — out of the report.
                if missing and missing & await once(("applying", fid), lambda: _applying_in_folder(db, fid)):
                    return False
            required_versions = {r.item_id for r in rows if r.folder_id == fid and r.kind == "revision"}
            if required_versions:
                versions = cache.setdefault("versions", {})
                unseen = list(required_versions - versions.keys())
                if unseen:
                    found = {v.id: v for v in await db.scalars(_versions(unseen))}
                    versions.update({vid: found.get(vid) for vid in unseen})
                # A revision counts only as one of the rules the report used.
                source_versions = [
                    versions[vid] for vid in required_versions
                    if versions[vid] is not None and versions[vid].instruction_id in required_rules
                ]
                if len(source_versions) != len(required_versions):
                    return False
                table_ids = {
                    str(ref["object_id"])
                    for v in source_versions
                    for ref in v.references_json or []
                    if isinstance(ref, dict) and ref.get("object_type") == "datasource_table" and ref.get("object_id")
                }
                if table_ids:
                    from app.ai.context.builders.instruction_context_builder import InstructionContextBuilder

                    # Accessibility is per table: ask only about tables not
                    # seen yet and remember which ones were refused.
                    tables = cache.setdefault("tables", {})
                    unseen = table_ids - tables.keys()
                    if unseen:
                        refused = await InstructionContextBuilder(db, org, user)._get_user_inaccessible_table_ids(unseen)
                        tables.update({t: t in refused for t in unseen})
                    # The rule a run loads by (_filter_instructions_by_table_
                    # accessibility): one reachable table is enough. Asking for
                    # all of them locked authors out after their first question.
                    for v in source_versions:
                        refs = {
                            str(ref["object_id"])
                            for ref in v.references_json or []
                            if isinstance(ref, dict) and ref.get("object_type") == "datasource_table" and ref.get("object_id")
                        }
                        if refs and all(tables[t] for t in refs):
                            return False
    return True


async def preload_knowledge(db, org, user, rows, cache):
    """Fill ``cache`` for ``can_read_knowledge_scope`` with every recorded
    revision in ``rows`` (from many reports) and the tables they reference,
    in a few queries, so checking each report afterwards asks for nothing new.
    """
    versions = cache.setdefault("versions", {})
    wanted = list({r.item_id for r in rows if r.kind == "revision"} - versions.keys())
    for i in range(0, len(wanted), 500):
        chunk = wanted[i:i + 500]
        found = {v.id: v for v in await db.scalars(_versions(chunk))}
        versions.update({vid: found.get(vid) for vid in chunk})
    tables = cache.setdefault("tables", {})
    table_ids = {
        str(ref["object_id"])
        for v in versions.values() if v is not None
        for ref in v.references_json or []
        if isinstance(ref, dict) and ref.get("object_type") == "datasource_table" and ref.get("object_id")
    } - tables.keys()
    if table_ids:
        from app.ai.context.builders.instruction_context_builder import InstructionContextBuilder

        builder, table_ids = InstructionContextBuilder(db, org, user), sorted(table_ids)
        for i in range(0, len(table_ids), 500):
            chunk = set(table_ids[i:i + 500])
            refused = await builder._get_user_inaccessible_table_ids(chunk)
            tables.update({t: t in refused for t in chunk})


def _versions(ids):
    """Recorded revisions by id, with only what the access check reads."""
    from sqlalchemy.orm import load_only
    from app.models.instruction_version import InstructionVersion

    return select(InstructionVersion).options(load_only(
        InstructionVersion.id, InstructionVersion.instruction_id, InstructionVersion.references_json,
    )).where(InstructionVersion.id.in_(ids))


async def _ids(rows):
    return {r.id for r in await rows}


async def _applying_in_folder(db, folder_id):
    """Ids of the rules that still apply in the folder: attached, published
    and not turned off."""
    return set(await db.scalars(_applying(folder_id)))


async def _is_org_folder(db, org, folder_id):
    return await db.scalar(
        select(Folder.id).where(
            Folder.id == str(folder_id), Folder.organization_id == org.id, Folder.deleted_at.is_(None)
        )
    ) is not None


def _applying(folder_id):
    return (
        select(Instruction.id)
        .join(folder_instructions, folder_instructions.c.instruction_id == Instruction.id)
        .where(
            folder_instructions.c.folder_id == folder_id,
            Instruction.deleted_at.is_(None),
            Instruction.status == "published",
            or_(Instruction.load_mode.is_(None), Instruction.load_mode != "disabled"),
        )
    )


async def visible_instruction_folders(db, org, user):
    rights = await resolve_permissions(db, user.id, org.id)
    ids = select(Folder.id).where(Folder.organization_id == org.id, Folder.deleted_at.is_(None))
    if not rights.has_org_permission("full_admin_access"):
        ids = ids.where(
            Folder.id.in_(
                [
                    fid
                    for (kind, fid), perms in rights.resource_permissions.items()
                    if kind == "folder" and perms & {"view", "manage_instructions"}
                ]
            )
        )
    return Instruction.id.in_(
        select(folder_instructions.c.instruction_id).where(folder_instructions.c.folder_id.in_(ids))
    )


async def authoring_targets(db, org, user, report, capability, destination, folder_id, agent_ids):
    """Resolve an explicit write destination independently of the discovery roster."""
    from app.models.report import report_folder_ids
    selected = report_folder_ids(report)
    active = selected[0] if len(selected) == 1 else None
    if not selected and not destination and not folder_id and not agent_ids:
        return None  # Existing non-folder authoring contract.
    destination = destination or ("folder" if folder_id else "agents" if agent_ids else None)
    target_folder = folder_id if report is None or folder_id in selected else active
    # `target_folder` falls back to the report's active folder when the caller's
    # `folder_id` hint isn't a selected folder. Trust that fallback only when the
    # hint names no real folder (e.g. a model that passes the folder NAME instead
    # of its id); an explicit id of a *different* folder is refused, never
    # silently redirected. require_capability still authorizes the resolved folder.
    if destination == "folder" and target_folder and not agent_ids and (
        folder_id in (None, target_folder) or not await _is_org_folder(db, org, folder_id)
    ):
        await require_capability(db, org, user, target_folder, capability)
        return target_folder, []
    rights = await resolve_permissions(db, user.id, org.id)
    if destination == "global" and not folder_id and not agent_ids and rights.has_org_permission(capability):
        return None, []
    if destination == "agents" and agent_ids and not folder_id:
        from app.ai.tools.implementations.agent_focus_common import resolve_run_agents
        if report is None:
            from app.models.data_source import DataSource
            allowed = set(await db.scalars(select(DataSource.id).where(DataSource.id.in_(agent_ids),
                DataSource.organization_id == org.id, DataSource.deleted_at.is_(None))))
        else:
            allowed = {a.id for a in await resolve_run_agents(db, org, user, report)}
        if all(a in allowed and rights.has_resource_permission("data_source", a, capability) for a in agent_ids):
            return None, list(dict.fromkeys(agent_ids))
    raise HTTPException(403, "Choose an authorized destination: selected folder, specific agents, or organization. Ask the user if unclear.")


async def require_knowledge_authority(db, user, org, kind, item):
    if kind == "instructions":
        from app.services.instruction_authority import require_instruction_authority

        await require_instruction_authority(db, user, org, item)
    elif kind == "files":
        rights = await resolve_permissions(db, user.id, org.id)
        if item.source_kind != "upload" or (
            item.user_id != user.id and not rights.has_org_permission("full_admin_access")
        ):
            raise HTTPException(403, "File unavailable")
    else:
        from app.routes.test import _require_suite_authority

        if item.data_source_id:
            from app.core.permissions_decorator import check_resource_permissions
            await check_resource_permissions(db, user.id, org.id, "data_source", [item.data_source_id], "manage_evals")
        await _require_suite_authority(db, user, org, item.id)
