"""Resolve the warehouse employee from an organization's verified Entra membership."""
import hashlib
import json
import time
from uuid import UUID
from typing import Literal

from pydantic import model_validator

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import func, select, update

from app.data_sources.fabric_company_rls import CatalogName, CompanyPolicy, Expansion, PolicyMappingError, expand_policy
from app.models.membership import Membership
from app.models.oauth_account import OAuthAccount
from app.models.user import User


POLICY_CONNECTORS = {"ms_fabric", "postgresql", "mssql", "oracledb", "sqlite", "duckdb", "qvd"}
# Connectors whose tables are named without a schema (their indexed name).
FLAT_CONNECTORS = {"sqlite", "duckdb", "qvd"}

# What a bound reader's client must still point at: (client attribute, config
# key). A protected connection's destination is fixed while its rules are live.
_DESTINATION = {
    "sqlite": (("database", "database"),),
    "ms_fabric": (("server_hostname", "server_hostname"), ("database", "database")),
    "oracledb": (("host", "host"), ("port", "port"), ("service_name", "service_name")),
    "duckdb": (("uris_raw", "uris"),),
    "qvd": (("file_paths_raw", "file_paths"),),
}
_DEFAULT_DESTINATION = (("host", "host"), ("port", "port"), ("database", "database"))


def destination_changed(connection, client, config) -> bool:
    keys = _DESTINATION.get(connection.type.lower(), _DEFAULT_DESTINATION)
    def text(value):
        return "" if value is None else str(value)
    return any(text(getattr(client, attr, None)) != text(config.get(key)) for attr, key in keys)


class ConnectionCompanyPolicy(CompanyPolicy):
    inventory: tuple[CatalogName, ...] = ()
    tenant_id: UUID | None = None
    reader_source: Literal["entra", "verified_email"] = "entra"

    @model_validator(mode="after")
    def validate_tenant(self):
        if self.reader_source == "entra" and not self.tenant_id:
            raise ValueError("An Entra policy requires its tenant")
        return self


# Each worker keeps the last catalog it read per connection, keyed by a cheap
# fingerprint (table count and newest update), and the expansions built from
# it. A reader is bound for every query, so the full catalog is read only when
# it changed.
_CATALOGS: dict[str, tuple[tuple, dict]] = {}
_EXPANSIONS: dict[tuple, Expansion] = {}
_EXPANSION_LIMIT = 256


async def connection_catalog(db, connection_id) -> dict[str, tuple[str, ...]]:
    """Indexed tables of a connection and their column names."""
    return (await _catalog_entry(db, connection_id))[1]


async def _catalog_entry(db, connection_id):
    from app.models.connection_table import KIND_TABLE, ConnectionTable

    scope = (ConnectionTable.connection_id == str(connection_id), ConnectionTable.kind == KIND_TABLE,
             ConnectionTable.deleted_at.is_(None))
    count, newest = (await db.execute(
        select(func.count(ConnectionTable.id), func.max(ConnectionTable.updated_at)).where(*scope))).one()
    fingerprint = (int(count or 0), str(newest))
    cached = _CATALOGS.get(str(connection_id))
    if cached is not None and cached[0] == fingerprint:
        return cached
    rows = (await db.execute(select(ConnectionTable.name, ConnectionTable.columns).where(*scope))).all()
    catalog = {name: tuple(str(c["name"]) for c in columns or () if isinstance(c, dict) and c.get("name"))
               for name, columns in rows}
    _CATALOGS[str(connection_id)] = (fingerprint, catalog)
    return fingerprint, catalog


async def effective_policy(db, connection_id, connection_type, data) -> Expansion | None:
    """The policy as enforced: explicit rules plus the default rule resolved
    against the connection's indexed catalog. None when `data` is None."""
    if data is None:
        return None
    policy = data if isinstance(data, CompanyPolicy) else ConnectionCompanyPolicy.model_validate(data)
    if policy.default_rule is None:
        return Expansion(policy)
    fingerprint, catalog = await _catalog_entry(db, connection_id)
    # SQLite, DuckDB and QVD name tables without a schema and compare them without case.
    fold = str(connection_type).lower() in FLAT_CONNECTORS
    cache_key = (str(connection_id), fingerprint, policy_revision(policy.model_dump(mode="json"), None))
    hit = _EXPANSIONS.get(cache_key)
    if hit is not None:
        return hit
    expansion = expand_policy(policy, catalog, fold=fold, qualified=not fold)
    if len(_EXPANSIONS) >= _EXPANSION_LIMIT:
        _EXPANSIONS.pop(next(iter(_EXPANSIONS)))
    _EXPANSIONS[cache_key] = expansion
    return expansion


async def effective_rules(db, connection, data=None):
    """`connection`'s live policy (or `data`) with its default rule resolved."""
    if data is None:
        data = getattr(connection, "active_company_policy", None)
    expansion = await effective_policy(db, connection.id, connection.type, data)
    return expansion.policy if expansion is not None else None


def check_policy_names(policy, connector):
    names = [r.table for r in policy.tables] + list(policy.inventory)
    if policy.default_rule is not None:
        names += list(policy.default_rule.hidden)
    if policy.grants_table:
        names.append(policy.grants_table)
    if connector.lower() in FLAT_CONNECTORS:
        if any("." in name for name in names):
            raise ValueError("Use the indexed table name without a schema")
    elif any("." not in name for name in names):
        raise ValueError("Use schema-qualified table names for this connection")


async def employee_for(db, organization_id, user, policy: ConnectionCompanyPolicy) -> str:
    if user is None:
        raise ValueError("A verified employee identity is required")
    if policy.reader_source == "verified_email":
        login = await db.scalar(select(User.email).join(Membership, Membership.user_id == User.id).where(
            User.id == str(user.id), User.is_verified.is_(True), User.is_active.is_(True),
            Membership.organization_id == str(organization_id), Membership.deleted_at.is_(None)))
        if not login:
            raise ValueError("A verified workspace member is required")
        return str(TypeAdapter(EmailStr).validate_python(login)).lower()
    stmt = (
        select(OAuthAccount.entra_identity)
        .join(User, User.id == OAuthAccount.user_id)
        .join(Membership, Membership.user_id == User.id)
        .where(User.id == str(user.id), User.is_active.is_(True),
               Membership.organization_id == str(organization_id), Membership.deleted_at.is_(None),
               OAuthAccount.entra_identity["tenant_id"].as_string() == str(policy.tenant_id))
    )
    claims = (await db.scalars(stmt)).all()
    if len(claims) == 1 and (claims[0].get("employee_login_exp") or 0) > time.time():
        try:
            return str(TypeAdapter(EmailStr).validate_python(claims[0].get("employee_login"))).lower()
        except ValidationError:
            pass
    raise ValueError("A verified employee identity is required")


async def policy_identity(db, organization_id, user, policy):
    from app.services.rls_identity_service import resolve_identity
    employee = await employee_for(db, organization_id, user, policy)
    identity = await resolve_identity(db, user, organization_id)
    if identity.is_anonymous:
        raise ValueError("An active workspace member is required")
    identity.email = employee
    return employee, identity


def _require_saved_protected_client(connection, client):
    """The client must be a policy-capable reader built on the saved destination and system auth."""
    from app.data_sources.clients._protected_sql import ProtectedSql
    if not isinstance(client, ProtectedSql):
        # Imported only when needed: it loads the ODBC driver manager, which a
        # host serving only SQLite, DuckDB or QVD readers need not have.
        from app.data_sources.clients.ms_fabric_client import MsFabricClient
        if not isinstance(client, MsFabricClient):
            raise ValueError("Company-filtered connection unavailable")
    config = json.loads(connection.config) if isinstance(connection.config, str) else connection.config
    if connection.auth_policy != "system_only" or destination_changed(connection, client, config or {}):
        raise ValueError("Protected connection destination or authentication changed")


async def bind_company_reader(db, connection, client, viewer):
    """Called after credentials are resolved. A credential owner is never a default viewer."""
    policy_data = getattr(connection, "active_company_policy", None)
    if policy_data is None:
        return client
    _require_saved_protected_client(connection, client)
    policy = await effective_rules(db, connection, policy_data)
    employee, identity = await policy_identity(db, connection.organization_id, viewer, policy)
    client._policy_audit_scope = (str(connection.id), str(connection.organization_id), str(viewer.id))
    client.bind_company_reader(policy, employee, identity)
    return client


def bind_catalog_reader(connection, client):
    """Server-only: connectivity and catalog with the saved organization credentials, no viewer.

    For connection tests, shared schema refreshes and the status sweep. The
    shared catalog is unfiltered by design (columns are filtered per viewer when
    read); the reader refuses every data query, so no rows leave this path.
    """
    if getattr(connection, "active_company_policy", None) is None:
        return client
    _require_saved_protected_client(connection, client)
    client.bind_catalog_reader()
    return client


async def reader_columns(db, connection, user):
    policy = await effective_rules(db, connection)
    if not any(r.columns is not None for r in policy.tables):
        return {}
    try:
        employee, identity = await policy_identity(db, connection.organization_id, user, policy)
    except ValueError:
        return {r.table: set() for r in policy.tables}
    return {r.table: set(r.visible_columns(employee, identity)) for r in policy.tables if r.columns is not None}


async def visible_company_tables(db, connection):
    """Tables readers may see while rules are live, or None when there are no rules."""
    policy = await effective_rules(db, connection)
    if policy is None:
        return None
    return {rule.table for rule in policy.tables}


def policy_revision(draft, live):
    encoded = json.dumps([draft, live], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


class PolicyProblems(Exception):
    """Tables the policy can't protect as written. Safe to show the administrator:
    messages carry only identifiers from their mapping and catalog."""

    def __init__(self, problems: list[dict]):
        self.problems = problems
        shown = "; ".join(p["message"] for p in problems[:5])
        more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
        self.message = shown + more
        super().__init__(self.message)

    def content(self):
        return {"detail": self.message, "problems": self.problems}


def coverage_counts(expansion: Expansion) -> dict:
    counts = {"rule": 0, "default": 0, "all_rows": 0, "hidden": 0, "excluded": 0, "conflict": 0, "lookup": 0, "none": 0}
    for status in expansion.status.values():
        counts[status] = counts.get(status, 0) + 1
    return counts


async def check_row_exemptions(db, organization_id, policy) -> None:
    """Every exception must name a member, group or role of this workspace.

    Enforcement already fails closed on an id that matches nobody, so this is
    for the administrator: a typo or a principal from another workspace should
    be caught when publishing, not discovered when someone still sees filtered
    rows. Raises PolicyMappingError (safe to show; it names no values).
    """
    from app.models.group import Group
    from app.models.role import Role

    wanted: dict[str, set[str]] = {}
    for exemption in getattr(policy, "row_exemptions", ()):
        wanted.setdefault(exemption.principal_type, set()).add(exemption.principal_id)
    if not wanted:
        return
    org = str(organization_id)
    found: dict[str, set[str]] = {}
    if wanted.get("user"):
        found["user"] = {str(v) for v in (await db.scalars(select(Membership.user_id).join(User, User.id == Membership.user_id).where(
            Membership.organization_id == org, Membership.deleted_at.is_(None),
            Membership.user_id.in_(sorted(wanted["user"]))))).all()}
    if wanted.get("group"):
        found["group"] = {str(v) for v in (await db.scalars(select(Group.id).where(
            Group.organization_id == org, Group.deleted_at.is_(None), Group.id.in_(sorted(wanted["group"]))))).all()}
    if wanted.get("role"):
        found["role"] = {str(v) for v in (await db.scalars(select(Role.id).where(
            (Role.organization_id == org) | Role.organization_id.is_(None), Role.deleted_at.is_(None),
            Role.id.in_(sorted(wanted["role"]))))).all()}
    labels = {"user": "member", "group": "group", "role": "role"}
    for kind, ids in wanted.items():
        missing = ids - found.get(kind, set())
        if missing:
            raise PolicyMappingError(
                f"{len(missing)} {labels[kind]}{'s' if len(missing) > 1 else ''} in the row-filter exceptions "
                "no longer exist in this workspace. Remove them and publish again.")


async def policy_problems(db, connection, policy, actor) -> tuple[Expansion, list[dict]]:
    """Resolve `policy` against the catalog and check every resulting table on the
    live warehouse. Problems with the grant table, the reader identity or the
    connection raise; problems with protected tables are returned, one per table."""
    import asyncio

    from app.services.connection_service import ConnectionService

    check_policy_names(policy, connection.type)
    await check_row_exemptions(db, connection.organization_id, policy)
    await employee_for(db, connection.organization_id, actor, policy)
    expansion = await effective_policy(db, connection.id, connection.type, policy)
    client = await ConnectionService().construct_client(db, connection, actor)
    found: dict[str, str] = {}
    await asyncio.to_thread(client.validate_company_policy, expansion.policy, found)
    explicit = {r.table for r in policy.tables}
    problems = [{"table": table, "message": message, "origin": "rule" if table in explicit else "default"}
                for table, message in sorted(found.items())]
    # A default the catalog can't apply safely (names, clashing grant values) is
    # also something to fix before publishing.
    problems += [{"table": table, "origin": "default",
                  "message": f"The default rule can't protect {table}: give it its own rule or hide it."}
                 for table, status in sorted(expansion.status.items()) if status == "conflict" and table not in found]
    return expansion, problems


def _guarded_state(connection):
    return json.dumps([connection.company_policy, connection.active_company_policy,
                       connection.config, connection.auth_policy, connection.type], sort_keys=True, default=str)


async def activate_company_policy(db, organization, connection_id, expected, actor, *, revision=None):
    """Validate the policy on the live warehouse, then publish it in one transaction."""
    from fastapi import HTTPException
    from app.ee.audit.service import audit_service
    from app.models.connection import Connection

    connection = await db.scalar(select(Connection).where(
        Connection.id == connection_id, Connection.organization_id == organization.id,
        Connection.deleted_at.is_(None),
    ).with_for_update().execution_options(populate_existing=True))
    if connection is None or connection.type.lower() not in POLICY_CONNECTORS:
        raise HTTPException(404, "Fabric connection unavailable")
    payload = expected.model_dump(mode="json")
    # What validation is checked against; compared again before the write.
    validated_state = _guarded_state(connection)
    if revision is not None:
        if revision != policy_revision(connection.company_policy, connection.active_company_policy):
            raise HTTPException(409, "The access rules changed. Reopen the editor before saving.")
    elif not connection.company_policy or expected != ConnectionCompanyPolicy.model_validate(connection.company_policy):
        raise HTTPException(409, "Reload the saved mapping before activation")
    if connection.auth_policy != "system_only":
        raise HTTPException(409, "A system-credential Fabric connection is required")
    try:
        expansion, problems = await policy_problems(db, connection, expected, actor)
    except PolicyMappingError as exc:
        raise HTTPException(400, str(exc)) from None
    except ValueError:
        raise HTTPException(400, "Verify the mapped tables and columns, their key types, and the configured member identity.") from None
    if problems:
        raise PolicyProblems(problems)

    # Validation talks to the warehouse, so recheck the guarded fields instead of
    # a timestamp: comparing updated_at proved unreliable (SQLite rejected the
    # first publish on every unchanged connection).
    fresh = await db.scalar(select(Connection).where(
        Connection.id == connection_id, Connection.deleted_at.is_(None),
    ).execution_options(populate_existing=True))
    if fresh is None or _guarded_state(fresh) != validated_state:
        raise HTTPException(409, "The connection changed during validation")
    activated = await db.execute(update(Connection).where(
        Connection.id == connection_id, Connection.deleted_at.is_(None),
    ).values(company_policy=payload, active_company_policy=payload))
    if activated.rowcount != 1:
        raise HTTPException(409, "The connection changed during validation")
    # Rules apply to new runs only: publishing never withholds saved reports.
    await audit_service.log(db, organization_id=str(organization.id), user_id=str(actor.id),
                            action="connection.company_policy.activated", resource_type="connection",
                            resource_id=str(connection.id),
                            details={"table_count": len(expansion.policy.tables), "rule_count": len(expected.tables),
                                     "default_rule": expected.default_rule is not None,
                                     "row_exemptions": [e.model_dump(mode="json") for e in expected.row_exemptions]},
                            commit=False)
    await db.commit()


async def deactivate_company_policy(db, organization, connection_id, actor, *, revision):
    """Stop enforcing the live rules and keep them as the draft so they can be republished."""
    from fastapi import HTTPException
    from app.ee.audit.service import audit_service
    from app.models.connection import Connection

    connection = await db.scalar(select(Connection).where(
        Connection.id == connection_id, Connection.organization_id == organization.id,
        Connection.deleted_at.is_(None),
    ).with_for_update().execution_options(populate_existing=True))
    if connection is None or connection.type.lower() not in POLICY_CONNECTORS:
        raise HTTPException(404, "Connection unavailable")
    if revision != policy_revision(connection.company_policy, connection.active_company_policy):
        raise HTTPException(409, "The access rules changed. Reopen the editor before saving.")
    live = connection.active_company_policy
    if live is None:
        return
    updated = await db.execute(update(Connection).where(
        Connection.id == connection_id, Connection.deleted_at.is_(None),
    ).values(company_policy=connection.company_policy or live, active_company_policy=None))
    if updated.rowcount != 1:
        raise HTTPException(409, "The connection changed while turning rules off")
    await audit_service.log(db, organization_id=str(organization.id), user_id=str(actor.id),
                            action="connection.company_policy.deactivated", resource_type="connection",
                            resource_id=str(connection.id), details={"table_count": len(live.get("tables") or [])},
                            commit=False)
    await db.commit()
