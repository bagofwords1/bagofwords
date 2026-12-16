"""A member's saved credentials decide the member's own sign-in and nothing else.

The Kerberos-capable connectors (SQL Server, Neo4j, Trino / Starburst) take the
server's own identity (`use_kerberos` with the service keytab) and the identity
it acts for (`kerberos_impersonate`) as plain client arguments. A credential row
is written by its member — on save and on edit — so every path from that row to
a client has to hold the same line:

- a row contributes only the fields of the sign-in method the member chose;
- Kerberos SSO is derived from the member's verified directory identity each
  time, never read back from a row;
- where a connection offers both SSO and a typed login, a member who saved a
  login runs as that login, and their status says so.

Service-layer tests against a real database, as in
test_kerberos_sso_member_overlay.py: the directory is the only thing replaced.
"""
import asyncio
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.dependencies import async_session_maker
from app.ee.ldap.connection import LDAPConnectionManager
from app.models.connection import Connection
from app.models.data_source import DataSource
from app.models.domain_connection import domain_connection
from app.models.organization import Organization
from app.models.user import User
from app.models.user_data_source_credentials import UserDataSourceCredentials
from app.schemas.user_data_source_credentials_schema import (
    UserDataSourceCredentialsCreate,
    UserDataSourceCredentialsUpdate,
)
from app.services.connection_service import ConnectionService
from app.services.data_source_service import DataSourceService
from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
from app.settings.bow_config import LDAPConfig
from app.settings.config import settings

# Fields that select an identity the member does not own.
BORROWED = {"use_kerberos", "kerberos_impersonate", "kerberos_expected_sid", "kerberos_principal"}

CONNECTORS = {
    # type: (config, the member's own login as {mode: fields})
    "starburst": ({"host": "localhost", "port": 1, "protocol": "https", "catalog": "lake"},
                  {"userpass": {"user": "mallory", "password": "her-own"}}),
    "trino": ({"host": "localhost", "port": 1, "protocol": "https", "catalog": "lake"},
              {"kerberos_password": {"kerberos_principal": "mallory@CORP.EXAMPLE.COM", "kerberos_password": "her-own"}}),
    "MSSQL": ({"host": "localhost", "port": 1, "database": "dwh"},
              {"userpass": {"user": "mallory", "password": "her-own"}}),
    "neo4j": ({"uri": "bolt://localhost:1"},
              {"userpass": {"username": "mallory", "password": "her-own"}}),
}


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def directory(monkeypatch):
    """Substitute only the directory; policy, resolution and the DB stay real."""
    config = LDAPConfig(enabled=True, url="ldaps://ad.corp.example.com",
                        admission_group_dn="cn=members,dc=corp,dc=example,dc=com",
                        kerberos_realm="CORP.EXAMPLE.COM")
    monkeypatch.setattr(settings.bow_config, "ldap", config)
    objects = {}
    monkeypatch.setattr(LDAPConnectionManager, "read_identity", lambda self, dn: objects[dn].copy())
    return objects


@pytest.fixture(autouse=True)
def no_outbound_connections(monkeypatch):
    """Saving a credential refreshes the member's catalog best-effort, which
    opens a driver connection to the source. There is no source here, and what
    a driver does with an unreachable host (retries, timeouts) is not under test."""
    async def skipped(self, *args, **kwargs):
        return None

    monkeypatch.setattr(DataSourceService, "get_user_data_source_schema", skipped)


async def _seed(directory, conn_type, *, system_auth=None, modes=None):
    """A user_required connection with one agent and three people: a member
    with a verified directory identity, one without, and the victim."""
    suffix = uuid.uuid4().hex[:8]
    config, _ = CONNECTORS[conn_type]
    async with async_session_maker() as db:
        org = Organization(name=f"Identity Org {suffix}")
        db.add(org)
        await db.flush()
        settings.bow_config.ldap.organization_id = str(org.id)
        provider = LDAPConnectionManager(settings.bow_config.ldap).provider_id

        def person(label):
            return User(name=label, email=f"{label}-{suffix}@corp.example.com", hashed_password="x",
                        is_active=True, is_superuser=False, is_verified=True)

        linked, unlinked, victim, owner = person("linked"), person("unlinked"), person("victim"), person("owner")
        # Verified directory bindings are seeded directly: there is no live
        # directory here, and sign-in itself is covered through the HTTP API.
        for number, user in ((1, linked), (2, victim)):
            guid = str(uuid.uuid4())
            dn = f"cn={guid},dc=corp,dc=example,dc=com"
            identity = {"provider": provider, "guid": guid, "dn": dn,
                        "sid_hex": "0101000000000005" + number.to_bytes(4, "little").hex(),
                        "principal": f"{user.name}-{suffix}@CORP.EXAMPLE.COM",
                        "organization_id": str(org.id)}
            user.ldap_identity = identity
            user.ldap_subject = provider + ":" + guid
            directory[dn] = identity
        db.add_all([linked, unlinked, victim, owner])
        await db.flush()

        conn = Connection(organization_id=org.id, name=f"{conn_type} {suffix}", type=conn_type,
                          config={**config, **({"auth_type": system_auth} if system_auth else {})},
                          auth_policy="user_required", allowed_user_auth_modes=modes)
        conn.encrypt_credentials({"use_kerberos": True} if system_auth == "kerberos" else {})
        db.add(conn)
        await db.flush()
        ds = DataSource(name=f"Agent {suffix}", organization_id=org.id, is_active=True, owner_user_id=owner.id)
        db.add(ds)
        await db.flush()
        await db.execute(domain_connection.insert().values(data_source_id=ds.id, connection_id=conn.id))
        await db.commit()
        return {"ds": ds.id, "conn": conn.id, "linked": linked.id, "unlinked": unlinked.id, "victim": victim.id,
                "linked_principal": linked.ldap_identity["principal"], "linked_sid": linked.ldap_identity["sid_hex"],
                "victim_principal": victim.ldap_identity["principal"], "victim_sid": victim.ldap_identity["sid_hex"]}


async def _load(db, ids, user_key):
    ds = (await db.execute(select(DataSource).options(selectinload(DataSource.connections))
                           .where(DataSource.id == ids["ds"]))).scalar_one()
    return ds, ds.connections[0], await db.get(User, ids[user_key])


async def _save(ids, user_key, mode, credentials):
    async with async_session_maker() as db:
        ds, _, user = await _load(db, ids, user_key)
        return await UserDataSourceCredentialsService().upsert_my_credentials(
            db, ds, user, UserDataSourceCredentialsCreate(auth_mode=mode, credentials=credentials))


async def _edit(ids, user_key, **changes):
    async with async_session_maker() as db:
        ds, _, user = await _load(db, ids, user_key)
        return await UserDataSourceCredentialsService().patch_my_credentials(
            db, ds, user, UserDataSourceCredentialsUpdate(**changes))


async def _resolve_everywhere(ids, user_key) -> list[dict]:
    """The credentials each resolver hands a client for this member."""
    async with async_session_maker() as db:
        ds, conn, user = await _load(db, ids, user_key)
        service = DataSourceService()
        return [
            await service.resolve_credentials(db, ds, user),
            await service.resolve_credentials_for_connection(db, conn, ds, user),
        ]


async def _status(ids, user_key):
    async with async_session_maker() as db:
        ds, conn, user = await _load(db, ids, user_key)
        return await UserDataSourceCredentialsService().build_user_status_for_connection(db, conn, user, data_source=ds)


def _borrowing(ids) -> dict:
    return {"use_kerberos": True, "kerberos_impersonate": ids["victim_principal"],
            "kerberos_expected_sid": ids["victim_sid"]}


# ---------- a row contributes the chosen method's fields only ---------- #


@pytest.mark.e2e
@pytest.mark.parametrize("conn_type", sorted(CONNECTORS))
def test_identity_fields_added_on_save_or_edit_never_reach_the_client(directory, conn_type):
    ids = _run(_seed(directory, conn_type))
    (mode, own), = CONNECTORS[conn_type][1].items()

    _run(_save(ids, "unlinked", mode, {**own, **_borrowing(ids)}))
    after_save = _run(_resolve_everywhere(ids, "unlinked"))
    _run(_edit(ids, "unlinked", credentials={**own, **_borrowing(ids)}))
    after_edit = _run(_resolve_everywhere(ids, "unlinked"))
    _run(_edit(ids, "unlinked", auth_mode=mode, credentials={**own, **_borrowing(ids)}))
    after_mode_edit = _run(_resolve_everywhere(ids, "unlinked"))

    for resolved in after_save + after_edit + after_mode_edit:
        # Their own login still works...
        assert {k: resolved.get(k) for k in own} == own
        # ...and nothing in it selects the keytab identity or another person.
        borrowed = {k: v for k, v in resolved.items() if k in BORROWED - set(own) and v}
        assert borrowed == {}


@pytest.mark.e2e
@pytest.mark.parametrize("conn_type", sorted(CONNECTORS))
def test_identity_fields_already_in_a_stored_row_are_not_honoured(directory, conn_type):
    ids = _run(_seed(directory, conn_type))
    (mode, own), = CONNECTORS[conn_type][1].items()

    async def plant():
        # Written straight to the table: a row from before edits were
        # reduced to the method's own fields, which no API produces now.
        async with async_session_maker() as db:
            ds, _, user = await _load(db, ids, "unlinked")
            row = UserDataSourceCredentials(data_source_id=str(ds.id), user_id=str(user.id),
                                            organization_id=str(ds.organization_id), auth_mode=mode,
                                            is_active=True, is_primary=True)
            row.encrypt_credentials({**own, **_borrowing(ids)})
            db.add(row)
            await db.commit()

    _run(plant())

    for resolved in _run(_resolve_everywhere(ids, "unlinked")):
        assert {k: resolved.get(k) for k in own} == own
        assert not resolved.get("kerberos_impersonate") and not resolved.get("use_kerberos")


# ---------- Kerberos SSO is derived, never read back ---------- #


@pytest.mark.e2e
@pytest.mark.parametrize("conn_type", ["starburst", "MSSQL"])
def test_sso_always_resolves_to_the_members_own_directory_identity(directory, conn_type):
    ids = _run(_seed(directory, conn_type, system_auth="kerberos", modes=["kerberos_delegated"]))

    _run(_save(ids, "linked", "kerberos_delegated", {"use_kerberos": True, **_borrowing(ids)}))
    _run(_edit(ids, "linked", credentials={"use_kerberos": True, **_borrowing(ids)}))

    for resolved in _run(_resolve_everywhere(ids, "linked")):
        assert resolved["kerberos_impersonate"] == ids["linked_principal"]
        assert resolved["kerberos_expected_sid"] == ids["linked_sid"]


@pytest.mark.e2e
@pytest.mark.parametrize("conn_type", ["starburst", "MSSQL"])
def test_sso_cannot_be_chosen_where_the_connection_does_not_offer_it(directory, conn_type):
    ids = _run(_seed(directory, conn_type))  # members bring their own login

    with pytest.raises(HTTPException) as refused:
        _run(_save(ids, "linked", "kerberos_delegated", {"use_kerberos": True}))

    assert refused.value.status_code == 400


@pytest.mark.e2e
def test_an_sso_marker_left_on_a_connection_that_stopped_offering_sso_is_refused(directory):
    ids = _run(_seed(directory, "starburst", system_auth="kerberos", modes=["kerberos_delegated"]))
    _run(_save(ids, "linked", "kerberos_delegated", {"use_kerberos": True}))

    async def stop_offering_sso():
        async with async_session_maker() as db:
            conn = await db.get(Connection, ids["conn"])
            conn.allowed_user_auth_modes = ["kerberos_password"]
            await db.commit()

    _run(stop_offering_sso())

    # The marker must not fall through to the keytab identity.
    with pytest.raises(Exception) as refused:
        _run(_resolve_everywhere(ids, "linked"))
    assert getattr(refused.value, "status_code", None) == 403


# ---------- SSO and a typed login on one connection ---------- #


@pytest.mark.e2e
@pytest.mark.parametrize("conn_type", ["starburst", "trino"])
def test_keytab_connection_offers_sso_with_a_typed_login_for_those_it_cannot_cover(directory, conn_type):
    from app.services.connection_service import default_user_auth_modes

    modes = default_user_auth_modes(conn_type, {"auth_type": "kerberos"}, {})
    ids = _run(_seed(directory, conn_type, system_auth="kerberos", modes=modes))
    typed = {"kerberos_principal": "unlinked@CORP.EXAMPLE.COM", "kerberos_password": "typed-secret"}

    # A member the directory vouches for needs nothing saved.
    linked_status = _run(_status(ids, "linked"))
    assert (linked_status.effective_auth, linked_status.auth_mode) == ("user", "kerberos_delegated")
    assert all(r["kerberos_impersonate"] == ids["linked_principal"] for r in _run(_resolve_everywhere(ids, "linked")))

    # A member it does not is not connected until they save a login of their own.
    assert _run(_status(ids, "unlinked")).effective_auth == "none"
    _run(_save(ids, "unlinked", "kerberos_password", typed))
    status = _run(_status(ids, "unlinked"))
    assert (status.has_user_credentials, status.effective_auth, status.auth_mode) == (True, "user", "kerberos_password")
    assert _run(_resolve_everywhere(ids, "unlinked")) == [typed, typed]

    # A saved login wins over delegation for a member who has both.
    _run(_save(ids, "linked", "kerberos_password", typed))
    assert _run(_status(ids, "linked")).auth_mode == "kerberos_password"
    assert _run(_resolve_everywhere(ids, "linked")) == [typed, typed]

    # Other methods are not offered on this connection.
    with pytest.raises(HTTPException) as refused:
        _run(_save(ids, "unlinked", "userpass", {"user": "u", "password": "p"}))
    assert refused.value.status_code == 400


@pytest.mark.e2e
def test_connection_level_resolution_for_a_member_without_a_row_is_delegation(directory):
    ids = _run(_seed(directory, "starburst", system_auth="kerberos",
                     modes=["kerberos_delegated", "kerberos_password"]))

    async def resolve(user_key):
        async with async_session_maker() as db:
            _, conn, user = await _load(db, ids, user_key)
            return await ConnectionService().resolve_credentials(db, conn, user)

    creds = _run(resolve("linked"))
    assert (creds["kerberos_impersonate"], creds["kerberos_expected_sid"]) == (ids["linked_principal"], ids["linked_sid"])
    with pytest.raises(Exception) as refused:
        _run(resolve("unlinked"))
    assert getattr(refused.value, "status_code", None) == 403
