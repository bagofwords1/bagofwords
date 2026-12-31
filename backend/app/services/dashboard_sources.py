"""What a published dashboard reads: the tables, columns and files behind each
of its queries, for Monitoring > Dashboards (full admins only; the routes check).

Nothing is worked out from the SQL here. A Publish already recorded, on the
release's own copies of the queries:

* the tables and columns each one read (``TableUsageEvent``, dashboard_usage);
* the statements it ran (``Step.run_queries``);
* the files its code was given (``Step.source_files``, step_files): the ones
  the agent named (``certain``), else everything the conversation held, any of
  which the code may read.

What was not recorded is said to be unknown, never shown as "reads nothing":
a slide deck is frozen and runs nothing, a dashboard that runs per viewer
stores no run, and older dashboards were published before any of this existed.

A table is the same source whichever agent reads it: it is told apart by its
connection and name. One gone from the agent's catalog has no connection left,
so it is told apart by the agent instead.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, func, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactRelease
from app.models.artifact_release import artifact_release_data_source_association as on_release
from app.models.connection import Connection
from app.models.connection_table import ConnectionTable
from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.models.file import File
from app.models.query import Query
from app.models.step import Step
from app.models.table_usage_event import TableUsageEvent
from app.models.user import User

RECORDED, PARTIAL, NOT_RECORDED = "recorded", "partial", "not_recorded"
# Why what a query reads is not known.
SLIDES = "slides"              # a published deck is frozen: its queries do not run
PER_VIEWER = "per_viewer"      # the queries run for each viewer, never at Publish
FAILED = "failed"              # it failed at Publish and kept its earlier rows
VIEWER_INPUT = "viewer_input"  # it waits for a value only the viewer can give
SAVED_QUERY = "saved_query"    # it reads a saved query, whose own run is not the dashboard's
OLDER = "older"                # published before this was recorded

_CHUNK = 500  # ids per IN list
# The generated function names both as arguments: twice means the body uses it.
_READS_FILES = "%excel\\_files%excel\\_files%"
_USES_CLIENTS = "%ds\\_clients%ds\\_clients%"
_LOADS_SAVED = "%load\\_entity(%"


@dataclass(frozen=True)
class Read:
    """One query of a live release reading one source."""
    release_id: str
    step_id: str
    key: str
    kind: str                      # table | file
    name: str
    columns: tuple[str, ...] = ()
    certain: bool = True           # False: a file the query was given, not one it names
    data_source_id: str | None = None
    connection_name: str | None = None
    connection_type: str | None = None
    origin: str | None = None      # a file's File.source_kind
    available: bool = True         # still in the catalog / still stored


@dataclass(frozen=True)
class _Step:
    id: str
    release_id: str
    title: str
    has_code: bool
    ran: bool                      # at Publish, and what it ran was kept
    uses_clients: bool
    reads_files: bool
    loads_saved: bool              # reads a saved query (load_entity)
    source_files: dict | None


def _chunks(ids):
    ids = list(ids)
    return (ids[i:i + _CHUNK] for i in range(0, len(ids), _CHUNK))


async def _steps(db, release_ids) -> list[_Step]:
    """The queries of these releases, in the order the dashboard has them.
    Without their code or rows, which are large."""
    out = []
    for ids in _chunks(release_ids):
        out += [_Step(str(r.id), str(r.release_id), r.query_title or r.title or "", bool(r.has_code), bool(r.ran),
                      bool(r.uses_clients), bool(r.reads_files), bool(r.loads_saved), r.source_files)
                for r in (await db.execute(
                    select(Step.id, Query.artifact_release_id.label("release_id"),
                           Query.title.label("query_title"), Step.title, Step.source_files,
                           (func.coalesce(Step.code, "") != "").label("has_code"),
                           Step.run_queries.isnot(None).label("ran"),
                           Step.code.like(_USES_CLIENTS, escape="\\").label("uses_clients"),
                           Step.code.like(_READS_FILES, escape="\\").label("reads_files"),
                           Step.code.like(_LOADS_SAVED, escape="\\").label("loads_saved"))
                    .join(Query, Query.default_step_id == Step.id)
                    .where(Query.artifact_release_id.in_(ids), Query.deleted_at.is_(None))
                    .order_by(Query.created_at, Query.id))).all()]
    return out


async def _table_reads(db, steps: list[_Step]) -> list[Read]:
    release_of = {s.id: s.release_id for s in steps}
    out = []
    for ids in _chunks(release_of):
        rows = (await db.execute(
            select(TableUsageEvent.step_id, TableUsageEvent.table_fqn, TableUsageEvent.columns,
                   TableUsageEvent.data_source_id, DataSourceTable.name, Connection.id.label("connection_id"),
                   Connection.name.label("connection_name"), Connection.type.label("connection_type"))
            .outerjoin(DataSourceTable, and_(DataSourceTable.id == TableUsageEvent.datasource_table_id,
                                             DataSourceTable.deleted_at.is_(None)))
            .outerjoin(ConnectionTable, ConnectionTable.id == DataSourceTable.connection_table_id)
            .outerjoin(Connection, Connection.id == ConnectionTable.connection_id)
            .where(TableUsageEvent.step_id.in_(ids), TableUsageEvent.report_id.is_(None))
            .order_by(TableUsageEvent.table_fqn, TableUsageEvent.id)
        )).all()
        for r in rows:
            fqn = (r.table_fqn or "").lower()
            out.append(Read(
                release_of[str(r.step_id)], str(r.step_id), f"table:{r.connection_id or r.data_source_id}:{fqn}",
                "table", r.name or fqn, columns=tuple(str(c) for c in r.columns or []),
                data_source_id=str(r.data_source_id) if r.data_source_id else None,
                connection_name=r.connection_name, connection_type=r.connection_type, available=r.name is not None))
    return out


async def _file_reads(db, steps: list[_Step]) -> list[Read]:
    given = [(s, [str(i) for i in s.source_files.get("ids") or []], bool(s.source_files.get("only")))
             for s in steps if s.reads_files and s.source_files]
    files = {}
    for ids in _chunks({i for _, found, _ in given for i in found}):
        files.update({str(r.id): r for r in (await db.execute(
            select(File.id, File.filename, File.source_kind, Connection.name.label("connection_name"),
                   Connection.type.label("connection_type"))
            .outerjoin(Connection, Connection.id == File.source_connection_id)
            .where(File.id.in_(ids), File.deleted_at.is_(None)))).all()})
    out = []
    for step, ids, certain in given:
        for file_id in dict.fromkeys(ids):
            f = files.get(file_id)
            out.append(Read(step.release_id, step.id, f"file:{file_id}", "file", f.filename if f else "",
                            certain=certain, origin=f.source_kind if f else None,
                            connection_name=f.connection_name if f else None,
                            connection_type=f.connection_type if f else None, available=f is not None))
    return out


async def _reads(db, steps: list[_Step]) -> list[Read]:
    return await _table_reads(db, steps) + await _file_reads(db, steps)


def _known(step: _Step, tables: set[str]) -> bool:
    """Whether what this query reads was recorded. A query that never reaches a
    client reads no table, whether or not a Publish ran it."""
    tables_known = step.ran or step.id in tables or (step.has_code and not step.uses_clients)
    return tables_known and not step.loads_saved and (not step.reads_files or bool(step.source_files))


def _status(known: list[bool]) -> str:
    return RECORDED if all(known) else PARTIAL if any(known) else NOT_RECORDED


async def summaries(db, release_ids) -> dict[str, dict]:
    """{release id: {"status", "tables", "files"}}: what a row of the list says."""
    steps = await _steps(db, release_ids)
    reads = await _reads(db, steps)
    tables = {r.step_id for r in reads if r.kind == "table"}
    known: dict[str, list[bool]] = {str(i): [] for i in release_ids}
    for step in steps:
        known[step.release_id].append(_known(step, tables))
    keys: dict[str, dict[str, set]] = {i: {"table": set(), "file": set()} for i in known}
    for read in reads:
        keys[read.release_id][read.kind].add(read.key)
    return {i: {"status": _status(flags), "tables": len(keys[i]["table"]), "files": len(keys[i]["file"])}
            for i, flags in known.items()}


async def agents(db, release_ids) -> dict[str, list[dict]]:
    """{release id: its agents}, by name. The admin sees every agent of a
    dashboard named, also one the agents page does not list for them."""
    from app.services.dashboard_list import agent_details

    pairs = []
    for ids in _chunks(release_ids):
        pairs += (await db.execute(
            select(on_release.c.artifact_release_id, on_release.c.data_source_id)
            .join(DataSource, DataSource.id == on_release.c.data_source_id)
            .where(on_release.c.artifact_release_id.in_(ids), DataSource.deleted_at.is_(None)))).all()
    details = await agent_details(db, {str(d) for _, d in pairs}) if pairs else {}
    out: dict[str, list[dict]] = {str(i): [] for i in release_ids}
    for release_id, ds_id in pairs:
        if str(ds_id) in details:
            out[str(release_id)].append(details[str(ds_id)])
    return {i: sorted(found, key=lambda a: ((a["name"] or "").lower(), a["id"])) for i, found in out.items()}


async def _readers(db, where: list, keys) -> dict[str, set[str]]:
    """{source key: the live releases, of the dashboards `where` keeps, that
    read it}. Narrowed in SQL to the queries that can read one of them."""
    keys = set(keys)
    live = select(Artifact.published_release_id).where(*where)
    copies = select(Query.artifact_release_id).join(Step, Step.id == Query.default_step_id).where(
        Query.artifact_release_id.in_(live), Query.deleted_at.is_(None))
    found: dict[str, set[str]] = {key: set() for key in keys}

    async def collect(condition, read):
        releases = {str(i) for i in (await db.execute(condition.distinct())).scalars().all()}
        for r in await read(db, await _steps(db, releases)):
            if r.key in found:
                found[r.key].add(r.release_id)

    names = {key.split(":", 2)[2] for key in keys if key.startswith("table:") and key.count(":") >= 2}
    if names:
        await collect(copies.join(TableUsageEvent, TableUsageEvent.step_id == Step.id).where(
            TableUsageEvent.report_id.is_(None), func.lower(TableUsageEvent.table_fqn).in_(names)), _table_reads)
    if any(key.startswith("file:") for key in keys):
        await collect(copies.where(Step.source_files.isnot(None), Step.code.like(_READS_FILES, escape="\\")), _file_reads)
    return found


async def releases_reading(db, where: list, key: str) -> list[str]:
    """The live releases, of the dashboards `where` keeps, that read a source."""
    return sorted((await _readers(db, where, [key]))[key])


def _source(read: Read, dashboards: int) -> dict:
    return {"key": read.key, "kind": read.kind, "name": read.name, "connection_name": read.connection_name,
            "connection_type": read.connection_type, "origin": read.origin, "available": read.available,
            "dashboards": dashboards}


async def list_sources(db, where: list, *, search: str | None = None, limit: int = 50) -> dict:
    """What the dashboards `where` keeps read, most used first: the choices of
    the Source filter."""
    live = (await db.execute(select(Artifact.published_release_id).select_from(Artifact).where(*where))).scalars().all()
    reads = await _reads(db, await _steps(db, [str(i) for i in live if i]))
    found: dict[str, Read] = {}
    releases: dict[str, set[str]] = {}
    needle = (search or "").strip().lower()
    for read in reads:
        if needle and needle not in read.name.lower() and needle not in (read.connection_name or "").lower():
            continue
        found.setdefault(read.key, read)
        releases.setdefault(read.key, set()).add(read.release_id)
    # A deleted file has no name to choose it by.
    items = sorted((r for r in found.values() if r.name),
                   key=lambda r: (-len(releases[r.key]), r.name.lower(), r.key))
    return {"items": [_source(r, len(releases[r.key])) for r in items[:limit]], "total_items": len(items)}


async def _unknown(db, artifact: Artifact, release, unknown: list[_Step], agent_ids) -> tuple[dict, dict]:
    """({step id: why what it reads is not known}, {step id: the saved queries
    it reads, by title})."""
    from app.ai.code_execution.loadables import extract_loadable_refs
    from app.ai.code_execution.query_params import missing_required_inputs
    from app.schemas.param_schema import parse_param_specs
    from app.services.entity_former_names import resolve_entity_ref

    failed = {f.get("step") for f in release.step_failures or [] if f.get("kept")}
    rows = {str(r.id): r for r in (await db.execute(
        select(Step.id, Step.title, Step.code, Step.applied_params, Query.parameters)
        .join(Query, Query.default_step_id == Step.id).where(Step.id.in_([s.id for s in unknown])))).all()}
    reasons, saved = {}, {}
    for step in unknown:
        row = rows[step.id]
        if step.loads_saved:
            names = []
            for ref in extract_loadable_refs(row.code or "")[1]:
                entity = await resolve_entity_ref(db, str(artifact.organization_id), ref, agent_ids=agent_ids)
                names.append((entity.title if entity is not None else None) or ref)
            saved[step.id] = list(dict.fromkeys(names))
        if artifact.mode == "slides":
            reasons[step.id] = SLIDES
        elif release.viewer_layout is not None:
            reasons[step.id] = PER_VIEWER
        elif row.title in failed or row.id in failed:
            reasons[step.id] = FAILED
        elif missing_required_inputs(parse_param_specs(row.parameters), row.applied_params):
            reasons[step.id] = VIEWER_INPUT
        elif step.loads_saved and (step.ran or not step.uses_clients):
            reasons[step.id] = SAVED_QUERY
        else:
            reasons[step.id] = OLDER
    return reasons, saved


async def dashboard_sources(db, artifact: Artifact, where: list) -> dict:
    """The live release of one dashboard, query by query. `where` keeps the
    dashboards "used by N dashboards" counts among."""
    release = (await db.execute(
        select(ArtifactRelease.id, ArtifactRelease.published_at, ArtifactRelease.step_failures,
               ArtifactRelease.viewer_layout, User.name, User.email)
        .outerjoin(User, User.id == ArtifactRelease.published_by)
        .where(ArtifactRelease.id == artifact.published_release_id))).one()
    release_id = str(release.id)
    steps = await _steps(db, [release_id])
    reads = await _reads(db, steps)
    statements = dict((await db.execute(
        select(Step.id, Step.run_queries).where(Step.id.in_([s.id for s in steps])))).all()) if steps else {}
    release_agents = (await agents(db, [release_id]))[release_id]
    names = {a["id"]: a["name"] for a in release_agents}

    # This dashboard always counts, also when the agent filter leaves it out.
    used_by = {key: len({release_id, *found}) for key, found in
               (await _readers(db, where, {r.key for r in reads})).items()}
    tables = {r.step_id for r in reads if r.kind == "table"}
    by_step: dict[str, list[Read]] = {s.id: [] for s in steps}
    for read in reads:
        by_step[read.step_id].append(read)
    unknown = [s for s in steps if not _known(s, tables)]
    reasons, saved = await _unknown(db, artifact, release, unknown, set(names)) if unknown else ({}, {})
    return {
        "id": str(artifact.id), "published_at": release.published_at,
        "published_by": release.name or release.email, "agents": release_agents,
        "status": _status([s.id not in reasons for s in steps]),
        "queries": [{
            "id": s.id, "title": s.title, "reason": reasons.get(s.id),
            "agents": sorted({names[r.data_source_id] for r in by_step[s.id] if r.data_source_id in names}),
            "sources": [{**_source(r, used_by[r.key]), "columns": list(r.columns), "certain": r.certain}
                        for r in by_step[s.id]],
            "saved_queries": saved.get(s.id, []),
            "statements": [str(q) for q in statements.get(s.id) or []],
        } for s in steps],
    }
