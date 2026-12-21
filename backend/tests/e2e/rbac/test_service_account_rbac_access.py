"""
Service-account access to the RBAC router (app/routes/rbac.py).

Invariants:
  - Reads are gated by the principal's permissions, not by its kind: a
    service account whose role holds ``view_members`` can list roles, role
    assignments, groups, group members and resource grants, exactly like a
    human with that role (the same roles are already returned by
    GET /organizations/{id}/members).
  - A service account whose role lacks ``view_members`` is refused those reads.
  - Every RBAC write (any non-GET route on the router) is refused to a service
    account regardless of its role — the self-escalation guard. Iterating the
    router's routes means a write route added later is covered automatically.
  - Human admins are unaffected on both reads and writes.
"""
import re
import uuid

import pytest
from fastapi.routing import APIRoute

from app.routes.rbac import router as rbac_router
from tests.fixtures.http import auth_headers as _hdr


SA_WRITE_DETAIL = "Service accounts cannot manage identities, roles, or keys"


def _uniq(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


def _system_role_id(test_client, token, org_id, name):
    resp = test_client.get(f"/api/organizations/{org_id}/roles", headers=_hdr(token, org_id))
    assert resp.status_code == 200, resp.json()
    return next(r["id"] for r in resp.json() if r["name"] == name and r.get("is_system"))


def _sa_key(test_client, admin_token, org_id, role_id):
    sa = test_client.post("/api/service_accounts", json={"name": _uniq("sa"), "role_id": role_id},
                          headers=_hdr(admin_token, org_id))
    assert sa.status_code == 200, sa.text
    key = test_client.post(f"/api/service_accounts/{sa.json()['id']}/keys", json={"name": "k"},
                           headers=_hdr(admin_token, org_id))
    assert key.status_code == 200, key.text
    return key.json()["key"]


@pytest.fixture
def cast(enterprise_license, bootstrap_admin, invite_user_to_org, create_group, create_role, test_client):
    """Org with a human admin, a human member in a group, and service accounts
    holding: the system admin role, the system member role, a custom role with
    only ``view_members``, and a custom role without ``view_members``."""
    admin = bootstrap_admin()
    org_id, token = admin["org_id"], admin["token"]
    member = invite_user_to_org(org_id=org_id, admin_token=token)
    group = create_group(name=_uniq("grp"), user_token=token, org_id=org_id)
    assert group.status_code == 200, group.json()
    group_id = group.json()["id"]
    added = test_client.post(f"/api/organizations/{org_id}/groups/{group_id}/members",
                             json={"user_id": member["user_id"]},
                             headers=_hdr(token, org_id))
    assert added.status_code == 201, added.json()
    viewer_role = create_role(name=_uniq("viewer"), permissions=["view_members"], user_token=token, org_id=org_id)
    assert viewer_role.status_code == 200, viewer_role.json()
    # API access only: a programmatic principal that holds no member-directory read.
    blind_role = create_role(name=_uniq("blind"), permissions=["access_api"], user_token=token, org_id=org_id)
    assert blind_role.status_code == 200, blind_role.json()
    return {
        "org_id": org_id,
        "admin_token": token,
        "member_token": member["token"],
        "group_id": group_id,
        "member_user_id": member["user_id"],
        "admin_sa": _sa_key(test_client, token, org_id, _system_role_id(test_client, token, org_id, "admin")),
        "member_sa": _sa_key(test_client, token, org_id, _system_role_id(test_client, token, org_id, "member")),
        "viewer_sa": _sa_key(test_client, token, org_id, viewer_role.json()["id"]),
        "blind_sa": _sa_key(test_client, token, org_id, blind_role.json()["id"]),
    }


def _list_paths(org):
    """Org-wide RBAC list reads, all gated on ``view_members`` alone."""
    return [
        f"/api/organizations/{org}/roles",
        f"/api/organizations/{org}/role-assignments",
        f"/api/organizations/{org}/groups",
        f"/api/organizations/{org}/resource-grants",
    ]


def _read_paths(c):
    # Group membership also requires managing the group (or manage_members).
    return _list_paths(c["org_id"]) + [f"/api/organizations/{c['org_id']}/groups/{c['group_id']}/members"]


def _ids(rows):
    return {r.get("id") or r.get("user_id") for r in rows}


def _write_routes():
    """Every non-GET route the RBAC router exposes, as (method, path template)."""
    out = []
    for route in rbac_router.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"}):
            out.append((method, route.path))
    return out


WRITE_ROUTES = _write_routes()


def _fill(path, org_id):
    """Substitute path params: the real org, a random id for everything else."""
    path = path.replace("{organization_id}", org_id)
    return "/api" + re.sub(r"\{[^}]+\}", lambda _: str(uuid.uuid4()), path)


def test_write_route_inventory_is_not_empty():
    # Guards the parametrization below from silently collecting nothing.
    methods = {m for m, _ in WRITE_ROUTES}
    assert {"POST", "PUT", "DELETE"} <= methods
    assert len(WRITE_ROUTES) >= 10


# ── reads ────────────────────────────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("sa,human", [("admin_sa", "admin_token"), ("member_sa", "member_token")])
def test_service_account_reads_match_a_human_with_the_same_role(cast, test_client, sa, human):
    """Reads are gated by the role, not by the principal kind: an SA sees exactly
    what a human holding the same system role sees, route by route."""
    c = cast
    for path in _read_paths(c):
        h = test_client.get(path, headers=_hdr(c[human], c["org_id"]))
        s = test_client.get(path, headers=_hdr(c[sa], c["org_id"]))
        assert s.status_code == h.status_code, (path, s.json(), h.json())
        if h.status_code == 200:
            assert _ids(s.json()) == _ids(h.json()), path


@pytest.mark.e2e
def test_admin_service_account_can_read_every_rbac_list(cast, test_client):
    c = cast
    for path in _read_paths(c):
        resp = test_client.get(path, headers=_hdr(c["admin_sa"], c["org_id"]))
        assert resp.status_code == 200, (path, resp.json())
    roles = test_client.get(f"/api/organizations/{c['org_id']}/roles", headers=_hdr(c["admin_sa"], c["org_id"])).json()
    assert {"admin", "member"} <= {r["name"] for r in roles}
    assignments = test_client.get(f"/api/organizations/{c['org_id']}/role-assignments",
                                  headers=_hdr(c["admin_sa"], c["org_id"])).json()
    assert c["member_user_id"] in {a["principal_id"] for a in assignments}
    members = test_client.get(f"/api/organizations/{c['org_id']}/groups/{c['group_id']}/members",
                              headers=_hdr(c["admin_sa"], c["org_id"])).json()
    assert c["member_user_id"] in {m["user_id"] for m in members}


@pytest.mark.e2e
@pytest.mark.parametrize("who", ["admin_sa", "member_sa", "viewer_sa"])
def test_service_account_with_view_members_can_list_rbac(cast, test_client, who):
    c = cast
    for path in _list_paths(c["org_id"]):
        resp = test_client.get(path, headers=_hdr(c[who], c["org_id"]))
        assert resp.status_code == 200, (path, resp.json())


@pytest.mark.e2e
def test_service_account_without_view_members_cannot_read_rbac(cast, test_client):
    c = cast
    for path in _read_paths(c):
        resp = test_client.get(path, headers=_hdr(c["blind_sa"], c["org_id"]))
        assert resp.status_code == 403, (path, resp.json())


@pytest.mark.e2e
def test_service_account_can_read_permissions_registry(cast, test_client):
    c = cast
    resp = test_client.get("/api/permissions/registry", headers=_hdr(c["admin_sa"], c["org_id"]))
    assert resp.status_code == 200, resp.json()
    assert resp.json()["categories"]


# ── writes ───────────────────────────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("method,path", WRITE_ROUTES, ids=[f"{m} {p}" for m, p in WRITE_ROUTES])
@pytest.mark.parametrize("who", ["admin_sa", "member_sa"])
def test_service_account_cannot_write_rbac(cast, test_client, method, path, who):
    c = cast
    resp = test_client.request(method, _fill(path, c["org_id"]), json={},
                               headers=_hdr(c[who], c["org_id"]))
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"] == SA_WRITE_DETAIL


@pytest.mark.e2e
def test_service_account_write_is_refused_with_a_valid_body(cast, test_client):
    """The refusal is the guard, not a body/404 side effect: a well-formed
    request that a human admin could make is still refused and leaves no row."""
    c = cast
    org = c["org_id"]
    name = _uniq("sa-made")
    resp = test_client.post(f"/api/organizations/{org}/groups", json={"name": name},
                            headers=_hdr(c["admin_sa"], org))
    assert resp.status_code == 403, resp.json()
    assert resp.json()["detail"] == SA_WRITE_DETAIL
    groups = test_client.get(f"/api/organizations/{org}/groups", headers=_hdr(c["admin_token"], org)).json()
    assert name not in {g["name"] for g in groups}

    resp = test_client.delete(f"/api/organizations/{org}/groups/{c['group_id']}/members/{c['member_user_id']}",
                              headers=_hdr(c["admin_sa"], org))
    assert resp.status_code == 403, resp.json()
    members = test_client.get(f"/api/organizations/{org}/groups/{c['group_id']}/members",
                              headers=_hdr(c["admin_token"], org)).json()
    assert c["member_user_id"] in {m["user_id"] for m in members}


# ── human admin unchanged ────────────────────────────────────────────────

@pytest.mark.e2e
def test_human_admin_can_still_read_and_write_rbac(cast, test_client):
    c = cast
    org, token = c["org_id"], c["admin_token"]
    for path in _read_paths(c):
        resp = test_client.get(path, headers=_hdr(token, org))
        assert resp.status_code == 200, (path, resp.json())
    created = test_client.post(f"/api/organizations/{org}/groups", json={"name": _uniq("grp")},
                               headers=_hdr(token, org))
    assert created.status_code == 200, created.json()
    deleted = test_client.delete(f"/api/organizations/{org}/groups/{created.json()['id']}",
                                 headers=_hdr(token, org))
    assert deleted.status_code == 204, deleted.text
