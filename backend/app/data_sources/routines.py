"""Stored procedures and functions, indexed as part of a SQL source's schema.

A routine is business logic that lives in the database. It is indexed through
the normal `get_schemas()` path, as a `Table` marked
``metadata_json["type"] == "routine"`` (the same way Snowflake semantic views
and Power BI measures ride the schema catalog). Everything built for tables
then applies to routines unchanged: per-agent activation, describe_tables,
YAML include rules, instructions attached to a table, per-user overlays and
pruning on reindex.

What makes a routine different from a table:

* It is not a relation. A procedure cannot be SELECTed from, and the read-only
  SQL guard refuses EXEC / CALL. A function can still be called inside a
  SELECT. The schema context says so, so the agent reads a procedure's source
  and reproduces its logic in a query instead of trying to run it.
* Its parameters are stored as columns (``metadata.role == "parameter"``), so
  the UI's column view and the schema renderer show the signature.
* Its source is stored, capped, in ``metadata_json["routine"]["definition"]``,
  like Power BI stores a measure's DAX. The main schema context shows only the
  signature; describe_tables shows the source.

Overloads (Postgres allows several functions with one name; MySQL allows a
procedure and a function with one name) collapse into ONE entry: the catalog
is keyed by name, and the agent reads all variants together. A routine whose
name equals a table's name (legal in Postgres) is renamed ``name()`` so the
two never merge.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, List, Optional

from app.ai.prompt_formatters import Table, TableColumn

logger = logging.getLogger(__name__)

ROUTINE_TYPE = "routine"
# A long procedure can run to hundreds of KB. The cap keeps the catalog row,
# the schema API payload and a describe_tables result bounded; the head of a
# procedure (signature, comments, main query) is what the agent needs.
MAX_DEFINITION_CHARS = 20_000

PROCEDURE = "procedure"
FUNCTION = "function"
# An Oracle package that declares only types / constants: nothing to call.
PACKAGE = "package"

# Why a routine's source is missing (routine block "unavailable_reason").
NOT_VISIBLE = "not_visible"   # the account lacks the privilege to read it
WRAPPED = "wrapped"           # obfuscated by the database; no grant reveals it


def is_routine(obj: Any) -> bool:
    """True for a routine entry: a Table/row object or its metadata_json dict."""
    meta = obj if isinstance(obj, dict) else getattr(obj, "metadata_json", None)
    return isinstance(meta, dict) and meta.get("type") == ROUTINE_TYPE


def routine_meta(obj: Any) -> dict:
    """The ``routine`` block of a routine entry ({} for anything else)."""
    meta = obj if isinstance(obj, dict) else getattr(obj, "metadata_json", None)
    if not is_routine(meta):
        return {}
    block = meta.get("routine")
    return block if isinstance(block, dict) else {}


def routine_kind(obj: Any) -> Optional[str]:
    """'procedure' | 'function' | 'package' for a routine entry, else None."""
    if not is_routine(obj):
        return None
    return routine_meta(obj).get("kind") or PROCEDURE


@dataclass
class RoutineVariant:
    """One catalog row: a single procedure or function (one overload)."""

    schema: Optional[str]
    name: str
    kind: str                                   # 'procedure' | 'function' | 'package'
    params: List[dict] = field(default_factory=list)   # [{name, dtype, mode}]
    arguments: Optional[str] = None             # engine-printed arg list, if any
    returns: Optional[str] = None
    language: Optional[str] = None
    description: Optional[str] = None
    definition: Optional[str] = None
    definition_available: bool = True
    # A subprogram inside a container entry (an Oracle package member): the
    # entry is the package, the signature names the member.
    member: Optional[str] = None
    # The source was cut before MAX_DEFINITION_CHARS (e.g. a line cap).
    definition_truncated: bool = False
    # Set with definition_available=False: NOT_VISIBLE or WRAPPED.
    unavailable_reason: Optional[str] = None

    def signature(self, qualified_name: str) -> str:
        if self.member:
            qualified_name = f"{qualified_name}.{self.member}"
        if self.arguments is not None:
            inside = self.arguments.strip()
        else:
            parts = []
            for p in self.params:
                seg = " ".join(x for x in (p.get("name"), p.get("dtype")) if x)
                mode = (p.get("mode") or "").upper()
                if mode and mode != "IN":
                    seg = f"{mode} {seg}".strip()
                if seg:
                    parts.append(seg)
            inside = ", ".join(parts)
        sig = f"{self.kind} {qualified_name}({inside})"
        if self.returns:
            sig += f" returns {self.returns}"
        return sig


def build_routine_tables(variants: Iterable[RoutineVariant], table_names: Iterable[str],
                         name_fn: Callable[[Optional[str], str], str]) -> List[Table]:
    """Group catalog rows into one schema entry per routine name.

    `name_fn(schema, name)` must match how the client names its tables
    (``schema.name`` for Postgres / SQL Server, bare for MySQL), so routines
    sort and filter next to the tables they belong with.
    """
    taken = set(table_names)
    grouped: dict = {}
    for v in variants:
        grouped.setdefault(name_fn(v.schema, v.name), []).append(v)

    out: List[Table] = []
    for qualified, group in grouped.items():
        first = group[0]
        name = qualified if qualified not in taken else f"{qualified}()"
        kinds = {v.kind for v in group}
        if kinds == {FUNCTION}:
            kind = FUNCTION
        elif kinds == {PACKAGE}:
            kind = PACKAGE
        else:
            kind = PROCEDURE
        # Package members are different subprograms, not overloads of one:
        # their parameters are keyed by member and no entry-level return type
        # is picked from whichever member sorts first.
        container = any(v.member for v in group)

        readable = [v for v in group if v.definition_available and v.definition]
        definition = "\n\n".join(v.definition.strip() for v in readable) or None
        truncated = any(v.definition_truncated for v in readable)
        if definition and len(definition) > MAX_DEFINITION_CHARS:
            definition = definition[:MAX_DEFINITION_CHARS]
            truncated = True

        # Parameters as columns: shown in the UI's column view and the schema
        # context. With overloads, the union (first variant's order wins);
        # in a package, MEMBER.PARAM so unrelated members never merge.
        columns: List[TableColumn] = []
        seen = set()
        for v in group:
            for p in v.params:
                pname = p.get("name")
                if pname and v.member:
                    pname = f"{v.member}.{pname}"
                if not pname or pname in seen:
                    continue
                seen.add(pname)
                meta = {"role": "parameter"}
                if p.get("mode"):
                    meta["mode"] = str(p["mode"]).upper()
                columns.append(TableColumn(name=pname, dtype=p.get("dtype"), metadata=meta))

        block = {
            "kind": kind,
            # The engine's own name, even when the entry was renamed `name()`.
            # A declarations-only package has nothing to call, so no signature.
            "signatures": [v.signature(qualified) for v in group if v.kind != PACKAGE],
            "definition_available": any(v.definition_available for v in group),
        }
        for key in ("language", "returns"):
            if key == "returns" and container:
                continue
            val = getattr(first, key)
            if val:
                block[key] = val
        if not block["definition_available"]:
            reason = next((v.unavailable_reason for v in group if v.unavailable_reason), None)
            if reason:
                block["unavailable_reason"] = reason
        if definition:
            block["definition"] = definition
        if truncated:
            block["definition_truncated"] = True
        if len(group) > 1:
            block["overloads"] = len(group)

        meta_json = {"type": ROUTINE_TYPE, "routine": block}
        if first.schema:
            meta_json["schema"] = first.schema
        out.append(Table(
            name=name,
            description=next((v.description for v in group if v.description), None),
            columns=columns,
            pks=[],
            fks=[],
            metadata_json=meta_json,
        ))
    return out


def with_routines(tables: List[Table], discover: Callable[[], List[Table]], *, source: str,
                  client: Any = None, enabled: bool = True) -> List[Table]:
    """Append discovered routines to `tables`.

    Opt-in: `enabled` is the connection's "Index stored procedures &
    functions" setting (``index_routines``). Off means no routine query runs
    at all, and routines indexed earlier are pruned on the next reindex like
    any other entry that is gone.

    Routine discovery is additive: a failure (missing catalog permission, an
    engine version without the catalog view, a timeout) is logged and the
    tables are returned unchanged, so it can never cost a source its table
    index. The failure is also recorded on `client` (see
    `DataSourceClient.unindexed_entry_types`), so the reindex keeps the
    routines indexed on an earlier run, with their agent selection, instead
    of pruning them as dropped.

    No tables means no routines either. Table discovery reports failure by
    returning [] (several clients swallow the error), and refresh_schema
    treats an empty result as "nothing to sync". A result holding only
    routines would instead read as "every table was dropped" and an
    authoritative reindex would prune the whole table catalog.
    """
    from app.data_sources.clients.progress import IndexingCancelled, discovery_phase

    if client is not None:
        client._unindexed_entry_types = set()
    if not enabled or not tables:
        return tables
    discovery_phase("reading_routines")
    try:
        routines = discover() or []
    except IndexingCancelled:
        raise
    except Exception as exc:
        logger.warning("%s: routine discovery failed, indexing tables only: %s", source, exc)
        if client is not None:
            client._unindexed_entry_types = {ROUTINE_TYPE}
        return tables
    return list(tables or []) + routines


# ---------------------------------------------------------------------------
# Catalog queries per engine. Each returns RoutineVariant rows; the client
# passes them to build_routine_tables with its own naming.
# ---------------------------------------------------------------------------

def postgres_variants(conn, schemas: Optional[List[str]]) -> List[RoutineVariant]:
    """Functions and procedures from pg_proc.

    Excluded: system schemas, aggregates / window functions (prokind 'a'/'w',
    which pg_get_functiondef cannot print), and functions an extension owns —
    pgcrypto, postgis and friends install hundreds that are nobody's
    business logic.
    """
    from sqlalchemy import text

    params: dict = {}
    where = [
        "n.nspname NOT IN ('pg_catalog', 'information_schema')",
        "n.nspname NOT LIKE 'pg_toast%'",
        "n.nspname NOT LIKE 'pg_temp%'",
        "p.prokind IN ('f', 'p')",
        "NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass "
        "AND d.objid = p.oid AND d.deptype = 'e')",
    ]
    if schemas:
        keys = []
        for i, s in enumerate(schemas):
            params[f"s{i}"] = s
            keys.append(f":s{i}")
        where.append(f"n.nspname IN ({', '.join(keys)})")
    rows = conn.execute(text(f"""
        SELECT n.nspname, p.proname, p.prokind, l.lanname,
               pg_get_function_arguments(p.oid) AS arguments,
               pg_get_function_result(p.oid) AS returns,
               obj_description(p.oid, 'pg_proc') AS comment,
               pg_get_functiondef(p.oid) AS definition,
               p.proargnames, p.proargmodes,
               ARRAY(SELECT format_type(t, NULL)
                     FROM unnest(coalesce(p.proallargtypes, p.proargtypes::oid[])) AS t) AS argtypes
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        JOIN pg_language l ON l.oid = p.prolang
        WHERE {' AND '.join(where)}
        ORDER BY n.nspname, p.proname, p.oid
    """), params).fetchall()

    mode_names = {"i": "IN", "o": "OUT", "b": "INOUT", "v": "VARIADIC", "t": "TABLE"}
    out: List[RoutineVariant] = []
    for (schema, name, prokind, lang, arguments, returns, comment, definition,
         argnames, argmodes, argtypes) in rows:
        plist = []
        for i, dtype in enumerate(argtypes or []):
            mode = mode_names.get((argmodes or [])[i], "IN") if argmodes else "IN"
            if mode == "TABLE":
                continue  # a RETURNS TABLE column, not a parameter
            pname = (argnames or [])[i] if argnames and i < len(argnames) else None
            plist.append({"name": pname or f"${i + 1}", "dtype": dtype, "mode": mode})
        is_func = prokind == "f"
        out.append(RoutineVariant(
            schema=schema, name=name,
            kind=FUNCTION if is_func else PROCEDURE,
            params=plist,
            arguments=arguments or "",
            returns=(returns or None) if is_func else None,
            language=lang,
            description=comment,
            definition=definition,
            # pg_get_functiondef needs no privilege beyond seeing the catalog.
            definition_available=definition is not None,
        ))
    return out


def _mssql_type(type_name: Optional[str], max_length, precision, scale) -> Optional[str]:
    if not type_name:
        return None
    t = type_name.lower()
    if t in ("varchar", "char", "varbinary", "binary"):
        return f"{t}({'max' if max_length == -1 else max_length})"
    if t in ("nvarchar", "nchar"):
        return f"{t}({'max' if max_length == -1 else (max_length or 0) // 2})"
    if t in ("decimal", "numeric"):
        return f"{t}({precision},{scale})"
    return t


def mssql_variants(conn, schemas: Optional[List[str]]) -> List[RoutineVariant]:
    """Procedures and functions from sys.objects / sys.sql_modules.

    Joined by object_id, never by OBJECT_ID('schema.name'), so names with
    spaces, dots or brackets resolve. `definition` is NULL when the account
    can see the object but lacks VIEW DEFINITION; that is recorded as
    definition_available=False rather than as an empty routine.
    """
    from sqlalchemy import text

    params: dict = {}
    where = ["o.type IN ('P', 'PC', 'FN', 'IF', 'TF', 'FS', 'FT')", "o.is_ms_shipped = 0"]
    if schemas:
        keys = []
        for i, s in enumerate(schemas):
            params[f"s{i}"] = s
            keys.append(f":s{i}")
        where.append(f"s.name IN ({', '.join(keys)})")
    where_sql = " AND ".join(where)
    routines = conn.execute(text(f"""
        SELECT o.object_id, s.name, o.name, o.type,
               m.definition,
               CAST(ep.value AS NVARCHAR(MAX)) AS comment
        FROM sys.objects o
        JOIN sys.schemas s ON s.schema_id = o.schema_id
        LEFT JOIN sys.sql_modules m ON m.object_id = o.object_id
        LEFT JOIN sys.extended_properties ep
               ON ep.class = 1 AND ep.major_id = o.object_id
              AND ep.minor_id = 0 AND ep.name = 'MS_Description'
        WHERE {where_sql}
        ORDER BY s.name, o.name
    """), params).fetchall()
    prm = conn.execute(text(f"""
        SELECT p.object_id, p.parameter_id, p.name, TYPE_NAME(p.user_type_id),
               p.max_length, p.precision, p.scale, p.is_output
        FROM sys.parameters p
        JOIN sys.objects o ON o.object_id = p.object_id
        JOIN sys.schemas s ON s.schema_id = o.schema_id
        WHERE {where_sql}
        ORDER BY p.object_id, p.parameter_id
    """), params).fetchall()

    by_obj: dict = {}
    returns: dict = {}
    for obj_id, pid, pname, tname, max_len, prec, scale, is_out in prm:
        dtype = _mssql_type(tname, max_len, prec, scale)
        if pid == 0:  # a scalar function's return value
            returns[obj_id] = dtype
            continue
        by_obj.setdefault(obj_id, []).append(
            {"name": pname, "dtype": dtype, "mode": "OUT" if is_out else "IN"})

    out: List[RoutineVariant] = []
    for obj_id, schema, name, otype, definition, comment in routines:
        otype = (otype or "").strip()
        is_func = otype in ("FN", "IF", "TF", "FS", "FT")
        ret = returns.get(obj_id)
        if is_func and not ret and otype in ("IF", "TF", "FT"):
            ret = "table"
        clr = otype in ("PC", "FS", "FT")
        out.append(RoutineVariant(
            schema=schema, name=name,
            kind=FUNCTION if is_func else PROCEDURE,
            params=by_obj.get(obj_id, []),
            returns=ret if is_func else None,
            language="CLR" if clr else "T-SQL",
            description=comment,
            definition=definition,
            # CLR routines have no T-SQL source to show, whatever the grants.
            definition_available=definition is not None,
        ))
    return out


def mysql_variants(conn, database: str) -> List[RoutineVariant]:
    """Procedures and functions from information_schema (MySQL and MariaDB).

    ROUTINE_DEFINITION is the body only, and NULL for an account that is not
    the routine's definer and lacks SHOW_ROUTINE; the latter is recorded as
    definition_available=False. Parameters are keyed by (type, name) because
    a procedure and a function may share a name.
    """
    from sqlalchemy import text

    routines = conn.execute(text("""
        SELECT ROUTINE_NAME, ROUTINE_TYPE, DTD_IDENTIFIER, ROUTINE_DEFINITION, ROUTINE_COMMENT
        FROM information_schema.ROUTINES
        WHERE ROUTINE_SCHEMA = :db
        ORDER BY ROUTINE_NAME, ROUTINE_TYPE
    """), {"db": database}).fetchall()
    prm = conn.execute(text("""
        SELECT SPECIFIC_NAME, ROUTINE_TYPE, PARAMETER_NAME, DTD_IDENTIFIER, PARAMETER_MODE, ORDINAL_POSITION
        FROM information_schema.PARAMETERS
        WHERE SPECIFIC_SCHEMA = :db
        ORDER BY SPECIFIC_NAME, ROUTINE_TYPE, ORDINAL_POSITION
    """), {"db": database}).fetchall()

    by_key: dict = {}
    for spec, rtype, pname, dtype, mode, ordinal in prm:
        if not pname or int(ordinal or 0) == 0:
            continue  # ordinal 0 is a function's return value
        by_key.setdefault((str(rtype).upper(), spec), []).append(
            {"name": pname, "dtype": dtype, "mode": mode or "IN"})

    out: List[RoutineVariant] = []
    for name, rtype, dtd, body, comment in routines:
        rtype = str(rtype).upper()
        is_func = rtype == "FUNCTION"
        plist = by_key.get((rtype, name), [])
        variant = RoutineVariant(
            schema=None, name=name,
            kind=FUNCTION if is_func else PROCEDURE,
            params=plist,
            returns=(dtd or None) if is_func else None,
            language="SQL",
            description=comment or None,
            definition_available=body is not None,
        )
        if body is not None:
            # Only the body is stored; prepend the header so the source reads
            # as the routine it is.
            rest = variant.signature(name).split(" ", 1)[1].replace(" returns ", " RETURNS ")
            variant.definition = f"CREATE {variant.kind.upper()} {rest}\n{body}"
        out.append(variant)
    return out


# ALL_SOURCE returns a routine one line per row. A package body can run to tens
# of thousands of lines; MAX_DEFINITION_CHARS keeps only the head anyway, so
# reading further is wasted transfer. Applied to spec and body separately.
ORACLE_MAX_SOURCE_LINES = 500

# The whole first line of a wrapped unit: "<type> <name> wrapped", e.g.
# "PACKAGE BODY billing wrapped". Matching the full shape keeps a readable
# unit whose name, parameter or trailing comment holds the word ("PROCEDURE
# wrapped_orders(wrapped NUMBER) AS -- wrapped") from reading as wrapped.
_ORACLE_WRAPPED = re.compile(
    r'^\s*(?:PROCEDURE|FUNCTION|PACKAGE(?:\s+BODY)?|TYPE(?:\s+BODY)?)\s+'
    r'(?:"[^"]+"|[\w$#]+)(?:\s*\.\s*(?:"[^"]+"|[\w$#]+))?\s+wrapped\s*$',
    re.I,
)


def _overload_order(overload: Optional[str]) -> int:
    """ALL_ARGUMENTS.OVERLOAD is VARCHAR2 ('1', '2', ... '10')."""
    return int(overload) if overload and str(overload).isdigit() else 0


def _oracle_dtype(data_type: Optional[str], type_owner: Optional[str], type_name: Optional[str],
                  type_subname: Optional[str]) -> Optional[str]:
    """Readable type of an ALL_ARGUMENTS row: the declared user type
    (OWNER.PKG.T_REC, OWNER.T_ROW) when there is one, else the base type."""
    if type_name:
        parts = [p for p in (type_owner, type_name, type_subname) if p]
        return ".".join(parts)
    return data_type or None


def oracle_variants(conn, owner_where: str, params: dict,
                    login_user: Optional[str] = None) -> List[RoutineVariant]:
    """Standalone procedures / functions and packages from the ALL_* views.

    `owner_where` is the client's owner filter (``owner IN (:o0, ...)`` or
    ``owner = :owner``) with its bind `params`, the same scope the tables use.
    `login_user` (upper case) tells a package that has no body apart from one
    whose body this account cannot see: ALL_OBJECTS lists a PACKAGE BODY only
    to an account allowed to read it.

    A PACKAGE is one entry: its public subprograms become variants (one
    signature each, overloads included) and its source is the spec followed
    by the body. Oracle stores no comment on a routine, so none is read.

    Each dictionary view is read in its own owner-filtered statement and
    merged here, never joined: on 10g/11g the optimizer cannot push the owner
    filter through a join of ALL_* views (see OracledbClient._get_tables_enriched).

    Source visibility follows Oracle's rules: an account that only holds
    EXECUTE sees a standalone routine's source and a package's spec, not the
    package body; wrapped (obfuscated) source is unreadable to everyone. An
    unreadable routine is flagged definition_available=False, not dropped.
    """
    from sqlalchemy import text

    objects = conn.execute(text(f"""
        SELECT owner, object_name, object_type
        FROM all_objects
        WHERE {owner_where} AND object_type IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY')
        ORDER BY owner, object_name
    """), params).fetchall()
    bodies = {(o, n) for o, n, t in objects if (t or "").upper() == "PACKAGE BODY"}
    objects = [r for r in objects if (r[2] or "").upper() != "PACKAGE BODY"]
    if not objects:
        return []

    # Public subprograms of each package (ALL_PROCEDURES lists the spec only).
    members: dict = {}
    for owner, pkg, proc in conn.execute(text(f"""
        SELECT owner, object_name, procedure_name
        FROM all_procedures
        WHERE {owner_where} AND procedure_name IS NOT NULL
    """), params).fetchall():
        members.setdefault((owner, pkg), set()).add(proc)

    # Arguments, keyed by (owner, package or None, subprogram, overload).
    args: dict = {}
    returns: dict = {}
    for (owner, pkg, obj, overload, arg_name, position, data_type, in_out,
         type_owner, type_name, type_subname) in conn.execute(text(f"""
        SELECT owner, package_name, object_name, overload, argument_name, position,
               data_type, in_out, type_owner, type_name, type_subname
        FROM all_arguments
        WHERE {owner_where} AND data_level = 0
        ORDER BY owner, package_name, object_name, overload, position
    """), params).fetchall():
        key = (owner, pkg, obj, overload)
        args.setdefault(key, [])  # a subprogram that exists, even with no arguments
        dtype = _oracle_dtype(data_type, type_owner, type_name, type_subname)
        if int(position or 0) == 0:
            returns[key] = dtype  # a function's return value
            continue
        if not arg_name:
            continue  # the placeholder row some versions emit for a no-argument subprogram
        mode = (in_out or "IN").upper().replace("/", " ")  # 'IN/OUT' -> 'IN OUT'
        args[key].append({"name": arg_name, "dtype": dtype, "mode": mode})

    source: dict = {}
    for owner, name, stype, line in conn.execute(text(f"""
        SELECT owner, name, type, text
        FROM all_source
        WHERE {owner_where} AND type IN ('PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY')
          AND line <= {ORACLE_MAX_SOURCE_LINES + 1}
        ORDER BY owner, name, type, line
    """), params).fetchall():
        source.setdefault((owner, name, stype), []).append(line or "")

    def _source(owner, name, stype):
        """(text, truncated, reason): text None with reason NOT_VISIBLE or WRAPPED."""
        lines = source.get((owner, name, stype))
        if not lines:
            return None, False, NOT_VISIBLE
        truncated = len(lines) > ORACLE_MAX_SOURCE_LINES
        body = "".join(lines[:ORACLE_MAX_SOURCE_LINES]).strip()
        if not body:
            return None, False, NOT_VISIBLE
        # A wrapped unit's first line is its wrap header; the rest is ciphertext.
        if _ORACLE_WRAPPED.search(body.split("\n", 1)[0]):
            return None, False, WRAPPED
        return f"CREATE OR REPLACE {body}", truncated, None

    # Subprogram keys per (owner, package or None), so each object looks up
    # its own arguments instead of scanning them all.
    keys_by_unit: dict = {}
    for k in args:
        keys_by_unit.setdefault((k[0], k[1]), []).append(k)

    out: List[RoutineVariant] = []
    for owner, name, otype in objects:
        otype = (otype or "").upper()
        if otype in ("PROCEDURE", "FUNCTION"):
            definition, truncated, reason = _source(owner, name, otype)
            # Standalone routines have no overloads: OVERLOAD is NULL.
            key = (owner, None, name, None)
            is_func = otype == "FUNCTION"
            out.append(RoutineVariant(
                schema=owner, name=name,
                kind=FUNCTION if is_func else PROCEDURE,
                params=args.get(key, []),
                returns=returns.get(key) if is_func else None,
                language="PL/SQL",
                definition=definition,
                definition_available=definition is not None,
                definition_truncated=truncated,
                unavailable_reason=reason,
            ))
            continue

        # PACKAGE: spec + body as one source, one variant per public subprogram.
        spec, spec_truncated, spec_reason = _source(owner, name, "PACKAGE")
        definition = spec
        truncated = spec_truncated
        if spec:
            if (owner, name) in bodies:
                body, body_truncated, body_reason = _source(owner, name, "PACKAGE BODY")
                truncated = truncated or body_truncated
                if body:
                    definition += f"\n\n{body}"
                elif body_reason == WRAPPED:
                    definition += "\n\n-- Package body is wrapped (obfuscated): Oracle shows its source to no account."
                else:
                    definition += "\n\n-- Package body not readable by this account."
            elif login_user and owner != login_user:
                # Not listed: either there is no body, or this account may not see it.
                definition += "\n\n-- Package body, if any, is not visible to this account."
            # else: this account owns the package, so it has no body (spec only).
        keys = sorted(keys_by_unit.get((owner, name), ()), key=lambda k: (k[2], _overload_order(k[3])))
        named = {k[2] for k in keys}
        # A no-argument subprogram may have no ALL_ARGUMENTS row at all.
        keys += [(owner, name, proc, None) for proc in sorted(members.get((owner, name), set()) - named)]
        if not keys:
            keys = [(owner, name, None, None)]  # declares types / constants only: nothing to call
        for i, key in enumerate(keys):
            is_func = key in returns
            out.append(RoutineVariant(
                schema=owner, name=name,
                kind=PACKAGE if key[2] is None else (FUNCTION if is_func else PROCEDURE),
                params=args.get(key, []),
                returns=returns.get(key) if is_func else None,
                language="PL/SQL",
                # Carried once; build_routine_tables joins the readable ones.
                definition=definition if i == 0 else None,
                definition_available=definition is not None,
                definition_truncated=truncated if i == 0 else False,
                unavailable_reason=None if definition is not None else spec_reason,
                member=key[2],
            ))
    return out
