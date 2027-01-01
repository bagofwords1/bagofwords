"""Conservative access lineage for monitoring snapshots and their containing reports."""
from sqlalchemy import select
from sqlalchemy.orm import lazyload

from app.core.console_access import training_history_scope as resolve_console_scope
from app.errors import AppError, ErrorCode
from app.models.organization import Organization
from app.models.report import Report


async def can_read(db, access, user, *, check_revision=True, owner_id=None):
    """Whether `user` may read content that holds monitoring data from `access`.

    - The organization's own gates apply to everyone, admins included
      (company-content withholding, email verification: resolve_console_scope).
    - Past those, a full admin always may: they can open every run the data
      came from, so the source conversations' later state (folder knowledge,
      revisions) is not re-checked for them.
    - `owner_id`, the author of the content being opened, always may: they saw
      these rows when they were read, and no longer managing an agent does not
      take their own work away. It gives them nothing new: a run reads run
      history with the scope they hold then (BowClient). Pass it only for the
      author of the stored content itself, never for whoever is asking.
    - Anyone else needs a console scope that covers every agent in the
      snapshot (`scope_ids`) - re-checked live, so a revoked grant revokes it.
    - For the person who last read these rows (the marker's `principal_id`)
      the source conversations changing later (new runs, folders moving,
      knowledge deleted) changes nothing: the revision checks below are
      skipped for them. Their scope is not.
    """
    if not access:
        return True
    if user is None:
        return False
    org = await db.get(Organization, access.get("organization_id"))
    if org is None:
        return False
    if access.get(TEXT_ONLY):
        # A release whose charts hold no monitoring rows (inherited_marker_applies):
        # past the organization's gates, its sharing decides who reads it.
        from app.core.console_access import passes_org_gates
        return await passes_org_gates(db, org, user)
    if owner_id and str(owner_id) == str(user.id):
        from app.core.console_access import passes_org_gates
        return await passes_org_gates(db, org, user)
    try:
        # The organization's gates first, for everyone: company-content
        # withholding, email verification, membership.
        scope = await resolve_console_scope(db, org, user)
    except Exception:
        return False
    from app.core.permission_resolver import resolve_permissions
    rights = await resolve_permissions(db, str(user.id), str(org.id))
    if rights.has_org_permission("full_admin_access"):
        return True
    if str(user.id) == str(access.get("principal_id") or ""):
        check_revision = False
    required = access.get("scope_ids")
    if not scope.is_org_wide and (required is None or not set(required).issubset(scope.data_source_ids)):
        return False
    if check_revision and not scope.is_org_wide:
        # Check the reports that contributed data, not unrelated organization activity.
        from app.services.diagnosis.service import _reports_in_scope
        reports = access.get("report_ids", [])
        visible = set((await db.execute(select(Report.id).where(Report.organization_id == org.id,
            Report.id.in_(reports), Report.id.in_(_reports_in_scope(scope.data_source_ids))))).scalars())
        if not set(reports).issubset(visible):
            return False
    if check_revision and access.get("report_ids"):
        from app.services.folder_monitoring import historic_folder_reports, can_open
        folders = await db.scalars(select(Report).options(lazyload("*")).where(
            Report.organization_id == org.id, Report.id.in_(access["report_ids"]),
            Report.id.in_(historic_folder_reports())))
        for report in folders:
            if not await can_open(db, report, user, org, scope.data_source_ids):
                return False
    return True


async def assert_read(db, access, user, *, check_revision=True, owner_id=None):
    if not await can_read(db, access, user, check_revision=check_revision, owner_id=owner_id):
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)


def merge_access(old, new):
    if not old:
        return dict(new)
    if old["organization_id"] != new["organization_id"]:
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)
    result = dict(new)
    a, b = old.get("scope_ids"), new.get("scope_ids")
    result["scope_ids"] = sorted(set(a) | set(b)) if a is not None and b is not None else None
    result["report_ids"] = sorted(set(old.get("report_ids", [])) | set(new.get("report_ids", [])))
    # Shareable (usage_sharing) only when every read behind it was; text
    # only while nothing merged into it read monitoring rows.
    for flag in ("shareable", TEXT_ONLY):
        if not (old.get(flag) and new.get(flag)):
            result.pop(flag, None)
    return result


async def protect_report(db, report_id, access):
    if not report_id:
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)
    report = (await db.execute(select(Report).options(lazyload("*")).where(Report.id == str(report_id)).with_for_update())).scalar_one()
    if str(report.organization_id) != access["organization_id"]:
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)
    from app.services.dashboard_legacy import is_link_taken_over
    artifact_public = report.artifact_visibility == "public" and not await is_link_taken_over(db, report.id)
    if artifact_public or report.conversation_visibility == "public":
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)
    report.bow_source_access = merge_access(report.bow_source_access, access)
    from app.models.query import Query
    from sqlalchemy import update
    await db.execute(update(Query).where(Query.report_id == str(report_id)).values(source_refs=[{"id": "builtin:bow", "version": 1}]))
    await db.commit()


async def protect_release(db, release, access):
    """protect_report for a published dashboard's release. A public dashboard
    may not hold monitoring data, as a public conversation may not. While it
    is being published or refreshed (phase 6: the refresh writes the shared
    rows), the access joins the release's and its copies are marked as
    monitoring sourced; flushed, not committed: the publish or refresh
    commits with the rest of its run. Otherwise a live release is frozen: a
    reader's run never changes who may read it (their rows go to their own
    result only)."""
    from app.models.artifact import Artifact
    from app.models.query import Query
    from sqlalchemy import update
    if release is None or str(release.organization_id) != access["organization_id"]:
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)
    artifact = await db.get(Artifact, str(release.artifact_id))
    if artifact is None or artifact.visibility == "public":
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)
    if release.status != "publishing" and not getattr(release, "refreshing", False):
        return
    from app.services.usage_sharing import note_read
    note_read(release, access)
    release.bow_source_access = merge_access(release.bow_source_access, access)
    await db.execute(update(Query).where(Query.artifact_release_id == str(release.id))
                     .values(source_refs=[{"id": "builtin:bow", "version": 1}]))
    await db.flush()


async def report_access(db, report_id):
    return await db.scalar(select(Report.bow_source_access).where(Report.id == str(report_id))) if report_id else None


async def can_read_report(db, report_id, user):
    """can_read for what a conversation holds, its author included."""
    row = (await db.execute(select(Report.bow_source_access, Report.user_id)
                            .where(Report.id == str(report_id)))).first() if report_id else None
    return row is None or await can_read(db, row.bow_source_access, user, owner_id=row.user_id)


async def assert_read_report(db, report_id, user):
    if not await can_read_report(db, report_id, user):
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)


async def step_access(db, step):
    from app.services.row_owner import step_report_id
    return await report_access(db, await step_report_id(db, step))


async def guard_route(db, user, kwargs, organization=None, permission=None, reads_conversation=False):
    """Resolve route IDs without loading artifacts; run before ordinary role shortcuts.

    Every route here is a conversation route: a query, step or visualization
    that belongs to no conversation (a published dashboard's copy, or an
    orphan) is not found on it.
    """
    from app.models.completion import Completion
    from app.models.query import Query
    from app.models.step import Step
    from app.models.widget import Widget
    from app.models.artifact import ArtifactVersion
    from app.models.visualization import Visualization
    from app.services.row_owner import query_owner, step_owner
    report_ids = set()
    if kwargs.get("report_id"):
        report_ids.add(str(kwargs["report_id"]))
    for key, model in (("completion_id", Completion), ("widget_id", Widget), ("artifact_id", ArtifactVersion)):
        if kwargs.get(key):
            rid = await db.scalar(select(model.report_id).where(model.id == str(kwargs[key])))
            if rid:
                report_ids.add(str(rid))
    for key, model, find, label in (("query_id", Query, query_owner, "Query"),
                                    ("step_id", Step, step_owner, "Step")):
        if kwargs.get(key):
            row_id = str(kwargs[key])
            owner = await find(db, row_id)
            if owner is not None and owner.report_id:
                report_ids.add(owner.report_id)
            elif owner is not None or await db.scalar(select(model.id).where(model.id == row_id)):
                # Exists, but belongs to no conversation. A missing id is left
                # to the route, which answers as it always has.
                raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, f"{label} not found")
    if kwargs.get("visualization_id"):
        row = (await db.execute(select(Visualization.report_id)
                                .where(Visualization.id == str(kwargs["visualization_id"])))).first()
        if row is not None and not row[0]:
            raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, "Visualization not found")
    # Saved queries (entities) are not gated here: who may see one follows the
    # entity rules (agents, workshop tier), never a monitoring marker. One that
    # reads monitoring data re-checks the RUNNER's access each time it runs
    # (install_entity_client) and shares no stored rows (entity_data_withheld).
    from app.services.folder_service import can_read_folder_output
    for rid in report_ids:
        # lazyload("*"): this runs on every request that names a report, and
        # Report declares lazy="selectin" on every relationship, so a plain
        # get hydrates the whole graph (widgets, queries, every step version).
        # The folder check reads scalar columns and loads its own folders. A
        # report loaded only for this check leaves the session again, so the
        # route's own db.get(Report, ...) still loads it the usual way.
        loaded_here = db.sync_session.identity_key(Report, rid) not in db.identity_map
        report = await db.get(Report, rid, options=[lazyload("*")])
        readable = report is None or await can_read_folder_output(
            db, report, user, author_reads=(reads_conversation or permission == "view_reports"))
        owner_id = getattr(report, "user_id", None) if report is not None else None
        if report is not None and loaded_here:
            db.expunge(report)
        if not readable:
            # Its author knows it exists: say why it can't be continued.
            mine = user is not None and owner_id and str(owner_id) == str(user.id)
            raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, (
                "This conversation used a folder, agent, file or instruction you no longer have full access to. "
                "Start a new conversation, or ask an admin to check your access.") if mine else None)
        if not await can_read(db, await report_access(db, rid), user, owner_id=owner_id):
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED)


async def visible_reports_clause(db, organization_id, user):
    """Additional SQL predicate, composed before counts/pagination in listings."""
    rows = (await db.execute(select(Report.id, Report.bow_source_access, Report.user_id)
        .where(Report.organization_id == str(organization_id), Report.bow_source_access.isnot(None)))).all()
    denied = [rid for rid, access, owner in rows
              if access and not await can_read(db, access, user, owner_id=owner)]
    from app.core.derived_access import visible_data_source_ids
    from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
    from app.models.report import folder_report_sources as sources
    from sqlalchemy import and_, or_
    rights = await resolve_permissions(db, user.id, organization_id)
    if FULL_ADMIN in rights.org_permissions:
        return Report.id.notin_(denied)
    visible = await visible_data_source_ids(db, user, await db.get(Organization, organization_id))
    folder_ids = [fid for (kind, fid), roles in rights.resource_permissions.items()
                  if kind == "folder" and "view" in roles]
    used = select(sources.c.report_id).where(sources.c.report_id == Report.id).exists()
    hidden_source = select(sources.c.report_id).where(sources.c.report_id == Report.id,
                                                       sources.c.agent_id.notin_(visible)).exists()
    from app.models.report import ReportAdditionalFolder
    hidden_folder = select(ReportAdditionalFolder.report_id).where(ReportAdditionalFolder.report_id == Report.id,
        ReportAdditionalFolder.folder_id.notin_(folder_ids)).exists()
    # The author always sees their own conversations (folder and agent access
    # changing later does not take them away); a monitoring marker they no
    # longer hold the scope for still does (`denied`).
    return and_(Report.id.notin_(denied), or_(
        Report.user_id == str(user.id),
        and_(~hidden_source, ~hidden_folder,
             or_(used, Report.agent_folder_id.is_(None), Report.agent_folder_id.in_(folder_ids)))))


def code_reads_bow(code) -> bool:
    """Whether saved code reads the built-in BOW (monitoring) client: it names
    it by its literal key, `ds_clients["bow"]` / `.get("bow")`.

    Closed both ways: a saved query's run is handed the BOW client only when
    this holds (install_entity_client), so code reaching the clients dict any
    other way never gets monitoring rows, and its stored rows are ordinary."""
    if not code:
        return False
    from app.services.client_keys import client_reach
    return "bow" in client_reach(code).keys


# On a release's marker: inherited from its conversation, and no chart of it
# may hold monitoring rows (inherited_marker_applies). The marker stays, so
# every gate that asks whether a release holds monitoring content -- a public
# link, the thumbnail, a refresh recording what it reads -- still sees one;
# only who may read it (can_read) follows the dashboard's sharing.
TEXT_ONLY = "text_only"


def code_may_read_monitoring(code) -> bool:
    """Whether a chart's code may hold monitoring rows: it reads the BOW
    client, reaches the data-source clients any way other than literal keys,
    or loads another step or saved query (literal or not). No code at all
    counts as may: nothing then says where its rows came from."""
    if not code or not code.strip():
        return True
    from app.services.client_keys import client_reach
    reach = client_reach(code)
    if reach.other or "bow" in reach.keys:
        return True
    return "load_step" in code or "load_entity" in code


def inherited_marker_applies(access, codes) -> bool:
    """Whether a release keeps the monitoring marker it copied from its
    conversation, given its charts' code.

    The conversation is marked once any of its runs read run history, and
    publishing used to copy that marker onto every dashboard made from it,
    whatever the dashboard's charts read -- so a sales dashboard from a
    conversation that once looked at usage was refused to everyone without
    monitoring scope. A release now keeps it only where a chart may hold
    monitoring rows (code_may_read_monitoring), or a chart recorded reading
    run history when it ran (`steps` kinds), or it has no chart at all (all
    its content is text written in the conversation). Otherwise the marker
    is kept flagged TEXT_ONLY.

    Accepted limit: text written in the conversation (a title, a number in a
    paragraph) is not checked; a dashboard whose charts read no monitoring
    is read by whoever its sharing names. It still never goes public or gets
    a thumbnail, as before."""
    if not access:
        return False
    codes = list(codes)
    if not codes:
        return True
    from app.services.usage_sharing import NO_HISTORY
    if any(kind != NO_HISTORY for kind in (access.get("steps") or {}).values()):
        return True
    return any(code_may_read_monitoring(code) for code in codes)


def entity_marker(entity):
    """The monitoring marker an older saved query still carries, where it
    still means something; None otherwise.

    Saved queries are no longer marked. An older one was marked with its
    whole conversation's access whatever its own code read (a query reading
    only an ordinary agent, saved from a conversation that had once read run
    history), which hid it from its own author. The marker is kept only where
    the stored rows can hold monitoring data: the code reads the BOW client,
    or loads another step or saved query (load_step / load_entity) whose rows
    may. There it gates the stored rows, never the query itself."""
    access = getattr(entity, "bow_source_access", None)
    if not access:
        return None
    code = getattr(entity, "code", None)
    if code_reads_bow(code):
        return access
    from app.ai.code_execution.loadables import extract_loadable_refs
    try:
        steps, entities = extract_loadable_refs(code or "")
    except Exception:
        return access
    return access if (steps or entities) else None


def entity_reads_bow(entity) -> bool:
    """A saved query whose rows are monitoring data: its code reaches the BOW
    client, or it carries a marker that still applies (entity_marker)."""
    return code_reads_bow(getattr(entity, "code", None)) or entity_marker(entity) is not None


async def install_entity_client(db, organization, user, entity, clients, *, code=None):
    """Give a saved query's run the BOW client, as the RUNNER.

    Nothing is cached or inherited: the runner's own console scope is resolved
    now (install_bow_client), so a run reads what the runner may read today and
    nobody's grant travels with the query. A run never marks a conversation:
    its rows go to the runner alone (no shared snapshot, entity_data_withheld).
    """
    if not code_reads_bow(code if code is not None else getattr(entity, "code", None)):
        return
    from app.data_sources.clients.bow_client import install_bow_client
    await install_bow_client(db, organization, user, None, clients, include_bow_history=True, record=False)


async def assert_shareable(db, report_id, public):
    if public and await report_access(db, report_id):
        raise AppError.forbidden(ErrorCode.ACCESS_DENIED)


async def visible_entities_clause(db, organization_id, user):
    """Kept for callers: a monitoring marker no longer hides a saved query.

    Who sees a saved query follows the entity rules alone (its agents and its
    workshop tier). The marker an older query may still carry only gates its
    stored rows (entity_data_withheld); running it re-checks the runner."""
    from sqlalchemy import true
    return true()
