"""Saving a column policy does not depend on the audit trail being writable.

Contract (PUT /api/connections/{id}/custom-queries/{cq}/cls): the policy is
stored first and audited second; an audit write that fails is logged and the
caller still gets the saved relation back, never a server error.
"""
import sqlite3
import uuid

import pytest


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def relation(tmp_path, test_client, create_user, login_user, whoami, create_connection):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org_id)
    db_path = tmp_path / f"shop_{uuid.uuid4().hex[:8]}.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount INTEGER, email TEXT)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", [(i, i * 10, f"c{i}@example.com") for i in range(1, 6)])
    con.commit()
    con.close()
    conn = create_connection(name=f"Shop {uuid.uuid4().hex[:6]}", type="sqlite",
                             config={"database": str(db_path)}, user_token=token, org_id=org_id)
    enabled = test_client.put("/api/organization/settings", headers=headers,
                              json={"config": {"enable_custom_queries": {"value": True}}})
    assert enabled.status_code == 200, enabled.text
    base = f"/api/connections/{conn['id']}/custom-queries"
    created = test_client.post(base, headers=headers, params={"wait": True},
                               json={"name": "orders_copy", "definition_sql": "SELECT * FROM orders"})
    assert created.status_code == 200, created.text
    return {"h": headers, "base": base, "id": created.json()["id"], "url": f"{base}/{created.json()['id']}"}


@pytest.mark.e2e
@pytest.mark.parametrize("restricted", [["email"], ["email", "amount"]])
def test_a_column_policy_is_saved_even_when_the_audit_write_fails(test_client, relation, monkeypatch, restricted):
    from app.ee.audit.service import audit_service

    async def _unwritable(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    # Failure injection at the audit store; everything else runs for real.
    monkeypatch.setattr(audit_service, "log", _unwritable)

    policy = {"restricted_columns": restricted, "grants": []}
    saved = test_client.put(f"{relation['url']}/cls", headers=relation["h"],
                            json={"cls_enabled": True, "cls_policy": policy})
    assert saved.status_code == 200, saved.text
    assert saved.json()["cls_enabled"] is True

    monkeypatch.undo()
    listed = test_client.get(relation["base"], headers=relation["h"])
    assert listed.status_code == 200, listed.text
    stored = next(q for q in listed.json() if q["id"] == relation["id"])
    assert stored["cls_enabled"] is True
    assert stored["cls_policy"]["restricted_columns"] == restricted
