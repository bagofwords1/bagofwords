"""Changing an instruction's agents must not fail on the table references the
instruction already has.

A table belongs to one agent, so two agents on the same connection hold two
rows for the same physical table. A client that saves a new scope together with
the stored references (the Knowledge Explorer does) sends ids that belong to
the old agents.
"""
import asyncio
import uuid
from pathlib import Path

import pytest
from sqlalchemy import update

from app.dependencies import async_session_maker
from app.models.datasource_table import DataSourceTable

CHINOOK = Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite"

pytestmark = pytest.mark.skipif(not CHINOOK.exists(), reason=f"missing {CHINOOK}")


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _sqlite_connection(test_client, token, org_id):
    r = test_client.post(
        "/api/connections",
        json={"name": f"wh-{uuid.uuid4().hex[:6]}", "type": "sqlite", "config": {"database": str(CHINOOK)},
              "credentials": {}, "auth_policy": "system_only"},
        headers=_h(token, org_id),
    )
    assert r.status_code == 200, r.json()
    return r.json()["id"]


def _agent(test_client, token, org_id, connection_ids):
    r = test_client.post(
        "/api/data_sources",
        json={"name": f"agent-{uuid.uuid4().hex[:6]}", "connection_ids": connection_ids},
        headers=_h(token, org_id),
    )
    assert r.status_code == 200, r.json()
    return r.json()["id"]


def _tables_by_connection_table(test_client, headers, ds_id):
    """{(connection_id, connection_table_id): datasource_table_id} for the agent."""
    r = test_client.get(f"/api/data_sources/{ds_id}/full_schema", headers=headers,
                        params={"page": 1, "page_size": 500})
    assert r.status_code == 200, r.json()
    body = r.json()
    tables = body["tables"]
    assert tables and len(tables) == body["total_tables"]
    assert all(t["connection_id"] and t["connection_table_id"] for t in tables)
    return {(t["connection_id"], t["connection_table_id"]): t["id"] for t in tables}


@pytest.fixture
def agents(test_client, create_user, login_user, whoami, wait_for_connection_indexing):
    """Agent `wide` on a shared and a private connection; agents `narrow` and
    `other` on the shared one only."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = _h(token, org_id)
    shared = _sqlite_connection(test_client, token, org_id)
    private = _sqlite_connection(test_client, token, org_id)
    wide = _agent(test_client, token, org_id, [shared, private])
    narrow = _agent(test_client, token, org_id, [shared])
    other = _agent(test_client, token, org_id, [shared])
    for conn_id in (shared, private):
        wait_for_connection_indexing(connection_id=conn_id, user_token=token, org_id=org_id)
    return {
        "headers": headers, "shared": shared, "private": private,
        "wide": wide, "narrow": narrow, "other": other,
        "wide_tables": _tables_by_connection_table(test_client, headers, wide),
        "narrow_tables": _tables_by_connection_table(test_client, headers, narrow),
        "other_tables": _tables_by_connection_table(test_client, headers, other),
    }


def _pick(tables, connection_id, index):
    keys = sorted(k for k in tables if k[0] == connection_id)
    assert keys, f"agent has no tables on connection {connection_id}"
    return keys[index]


def _create(test_client, env, table_ids):
    r = test_client.post("/api/instructions", headers=env["headers"], json={
        "text": "join rule", "status": "published", "category": "general",
        "data_source_ids": [env["wide"]],
        "references": [{"object_type": "datasource_table", "object_id": t} for t in table_ids],
    })
    assert r.status_code == 200, r.json()
    return r.json()


def _stored_references(test_client, env, instruction_id):
    r = test_client.get(f"/api/instructions/{instruction_id}", headers=env["headers"])
    assert r.status_code == 200, r.json()
    return [{"object_type": ref["object_type"], "object_id": ref["object_id"]}
            for ref in r.json()["references"]]


def _table_reference_ids(body):
    return sorted(ref["object_id"] for ref in body["references"] if ref["object_type"] == "datasource_table")


@pytest.mark.e2e
@pytest.mark.parametrize("index", [0, -1])
def test_scope_change_keeps_a_stored_reference_on_the_same_table(index, test_client, agents):
    env = agents
    key = _pick(env["wide_tables"], env["shared"], index)
    instruction = _create(test_client, env, [env["wide_tables"][key]])

    r = test_client.put(f"/api/instructions/{instruction['id']}", headers=env["headers"], json={
        "data_source_ids": [env["narrow"]],
        "references": _stored_references(test_client, env, instruction["id"]),
    })

    assert r.status_code == 200, r.json()
    assert [ds["id"] for ds in r.json()["data_sources"]] == [env["narrow"]]
    assert _table_reference_ids(r.json()) == [env["narrow_tables"][key]]


@pytest.mark.e2e
def test_scope_change_to_several_agents_keeps_one_reference_on_the_same_table(test_client, agents):
    env = agents
    key = _pick(env["wide_tables"], env["shared"], 0)
    instruction = _create(test_client, env, [env["wide_tables"][key]])

    r = test_client.put(f"/api/instructions/{instruction['id']}", headers=env["headers"], json={
        "data_source_ids": [env["narrow"], env["other"]],
        "references": _stored_references(test_client, env, instruction["id"]),
    })

    assert r.status_code == 200, r.json()
    assert sorted(ds["id"] for ds in r.json()["data_sources"]) == sorted([env["narrow"], env["other"]])
    kept = _table_reference_ids(r.json())
    assert len(kept) == 1 and kept[0] in {env["narrow_tables"][key], env["other_tables"][key]}


@pytest.mark.e2e
def test_scope_change_drops_a_stored_reference_the_new_scope_cannot_reach(test_client, agents):
    env = agents
    shared_key = _pick(env["wide_tables"], env["shared"], 0)
    private_key = _pick(env["wide_tables"], env["private"], 0)
    instruction = _create(test_client, env, [env["wide_tables"][shared_key], env["wide_tables"][private_key]])

    r = test_client.put(f"/api/instructions/{instruction['id']}", headers=env["headers"], json={
        "data_source_ids": [env["narrow"]],
        "references": _stored_references(test_client, env, instruction["id"]),
    })

    assert r.status_code == 200, r.json()
    assert _table_reference_ids(r.json()) == [env["narrow_tables"][shared_key]]


@pytest.mark.e2e
def test_scope_change_does_not_duplicate_a_reference_already_in_the_new_scope(test_client, agents):
    env = agents
    key = _pick(env["wide_tables"], env["shared"], 0)
    instruction = _create(test_client, env, [env["wide_tables"][key]])
    stored = _stored_references(test_client, env, instruction["id"])

    r = test_client.put(f"/api/instructions/{instruction['id']}", headers=env["headers"], json={
        "data_source_ids": [env["narrow"]],
        "references": stored + [{"object_type": "datasource_table", "object_id": env["narrow_tables"][key]}],
    })

    assert r.status_code == 200, r.json()
    assert _table_reference_ids(r.json()) == [env["narrow_tables"][key]]


@pytest.mark.e2e
def test_a_new_reference_outside_the_scope_is_still_rejected(test_client, agents):
    env = agents
    key = _pick(env["wide_tables"], env["shared"], 0)
    other_key = _pick(env["wide_tables"], env["shared"], -1)
    assert key != other_key
    instruction = _create(test_client, env, [env["wide_tables"][key]])

    r = test_client.put(f"/api/instructions/{instruction['id']}", headers=env["headers"], json={
        "data_source_ids": [env["narrow"]],
        "references": [{"object_type": "datasource_table", "object_id": env["wide_tables"][other_key]}],
    })

    assert r.status_code == 400, r.json()
    kept = test_client.get(f"/api/instructions/{instruction['id']}", headers=env["headers"]).json()
    assert [ds["id"] for ds in kept["data_sources"]] == [env["wide"]]
    assert _table_reference_ids(kept) == [env["wide_tables"][key]]


@pytest.mark.e2e
def test_a_stored_reference_that_cannot_be_matched_is_still_rejected(test_client, agents):
    env = agents
    key = _pick(env["wide_tables"], env["shared"], 0)
    table_id = env["wide_tables"][key]
    instruction = _create(test_client, env, [table_id])

    # A table row with no connection table comes from the legacy table sync and
    # from user-discovered tables; no API call detaches an indexed row.
    async def _detach():
        async with async_session_maker() as db:
            await db.execute(update(DataSourceTable).where(DataSourceTable.id == table_id)
                             .values(connection_table_id=None))
            await db.commit()
    asyncio.run(_detach())

    r = test_client.put(f"/api/instructions/{instruction['id']}", headers=env["headers"], json={
        "data_source_ids": [env["narrow"]],
        "references": [{"object_type": "datasource_table", "object_id": table_id}],
    })

    assert r.status_code == 400, r.json()
    kept = test_client.get(f"/api/instructions/{instruction['id']}", headers=env["headers"]).json()
    assert [ds["id"] for ds in kept["data_sources"]] == [env["wide"]]
    assert _table_reference_ids(kept) == [table_id]


@pytest.mark.e2e
def test_a_narrower_scope_than_the_instructions_own_does_not_move_its_references(test_client, agents):
    """Callers other than a scope change (the reliability repair re-validates an
    agent's instructions with that one agent as the scope) must not re-point or
    drop references that the instruction's other agents rely on."""
    from fastapi import HTTPException

    from app.models.organization import Organization
    from app.schemas.instruction_reference_schema import InstructionReferenceCreate
    from app.services.instruction_reference_service import InstructionReferenceService

    env = agents
    shared_key = _pick(env["wide_tables"], env["shared"], 0)
    private_key = _pick(env["wide_tables"], env["private"], 0)
    table_ids = [env["wide_tables"][shared_key], env["wide_tables"][private_key]]
    r = test_client.post("/api/instructions", headers=env["headers"], json={
        "text": "join rule", "status": "published", "category": "general",
        "data_source_ids": [env["wide"], env["narrow"]],
        "references": [{"object_type": "datasource_table", "object_id": t} for t in table_ids],
    })
    assert r.status_code == 200, r.json()
    instruction_id = r.json()["id"]
    stored = _stored_references(test_client, env, instruction_id)

    async def _revalidate_for_narrow():
        async with async_session_maker() as db:
            org = await db.get(Organization, env["headers"]["X-Organization-Id"])
            try:
                await InstructionReferenceService().replace_for_instruction(
                    db, instruction_id, [InstructionReferenceCreate(**s) for s in stored], org,
                    data_source_ids=[env["narrow"]],
                )
            except HTTPException as exc:
                await db.rollback()
                return exc.status_code
            await db.commit()
            return None
    assert asyncio.run(_revalidate_for_narrow()) == 400

    kept = test_client.get(f"/api/instructions/{instruction_id}", headers=env["headers"]).json()
    assert _table_reference_ids(kept) == sorted(table_ids)
