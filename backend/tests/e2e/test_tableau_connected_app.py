"""Tableau through a connected app (Direct Trust), end to end.

Contract under test:

* a shared connection runs every query as the one Tableau user saved on it;
* under "Require user authentication" the run-as user is bound to a member
  attribute: each signed-in member's queries reach Tableau as the Tableau
  user their ADMIN-SET attribute names, so Tableau's own permissions decide
  what they see;
* a member without the attribute is BLOCKED — never handed the service user;
* with no signed-in user (indexing) the saved service user is used;
* the app's secret is never returned by the API;
* a connection limited to projects stays inside them for every member, for
  the listing and for a query by id.

The Tableau server is `tests.unit.fake_tableau` on loopback (it verifies the
signed token for real); everything in the app runs for real, including the
connection test on create.
"""
import uuid

import pytest

from app.data_sources.clients import tableau_client as tc
from tests.e2e.test_member_identity import _blocked, _client_for, _h, org  # noqa: F401 - fixture
from tests.unit.fake_tableau import FakeTableau

CLIENT_ID = "bow-app"
SECRET_ID = "bow-secret-id"
SECRET = "bow-secret-" + "q" * 40
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
              "http_proxy", "https_proxy", "all_proxy", "no_proxy")


@pytest.fixture
def tableau(monkeypatch):
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    tc.reset_caches()
    fake = FakeTableau()
    fake.add_app(CLIENT_ID, SECRET_ID, SECRET)
    for user in ("svc-bow", "dana", "noa"):
        fake.add_user(user)
    fake.add_datasource("Superstore", "Sales")
    fake.add_datasource("Payroll", "Finance", viewers={"svc-bow", "dana"})
    fake.url = fake.start()
    yield fake
    fake.stop()
    tc.reset_caches()


def _create(test_client, org, tableau, *, bindings=None, auth_policy="system_only", run_as="svc-bow",
            config=None, **cred_changes):
    credentials = {"client_id": CLIENT_ID, "secret_id": SECRET_ID, "secret_value": SECRET, "run_as_user": run_as}
    credentials.update(cred_changes)
    body = {
        "name": f"tableau-{uuid.uuid4().hex[:6]}",
        "type": "tableau",
        "config": {"server_url": tableau.url, "auth_type": "connected_app", **(config or {})},
        "credentials": {k: v for k, v in credentials.items() if v is not None},
        "auth_policy": auth_policy,
    }
    if bindings is not None:
        body["member_bindings"] = bindings
    return test_client.post("/api/connections", json=body, headers=_h(org["admin"], org["id"]))


def _visible(client):
    return sorted(d["name"] for d in client.list_published_datasources())


@pytest.mark.e2e
def test_a_shared_connection_runs_as_the_saved_service_user(test_client, org, tableau):
    r = _create(test_client, org, tableau)
    assert r.status_code == 200, r.json()
    conn = r.json()
    member = org["invite"]({"tableau_user": "noa"})

    # Creating the connection tested it against the server, as the service user.
    assert {s["user"] for s in tableau.accepted_signins()} == {"svc-bow"}
    for user_id in (org["admin_user_id"], member["user_id"], None):
        assert _visible(_client_for(conn["id"], user_id)) == ["Payroll", "Superstore"]
    assert {s["user"] for s in tableau.accepted_signins()} == {"svc-bow"}

    detail = test_client.get(f"/api/connections/{conn['id']}", headers=_h(org["admin"], org["id"])).json()
    assert "secret_value" not in (detail.get("credentials_meta") or {})
    assert SECRET not in str(detail)


@pytest.mark.e2e
def test_a_connection_with_a_wrong_secret_is_not_created(test_client, org, tableau):
    r = _create(test_client, org, tableau, secret_value="wrong-" + "w" * 40)
    assert r.status_code >= 400, r.json()
    assert tableau.accepted_signins() == []


@pytest.mark.e2e
def test_per_user_auth_needs_the_run_as_user_mapped_to_a_member_attribute(test_client, org, tableau):
    r = _create(test_client, org, tableau, auth_policy="user_required")
    assert r.status_code == 400, r.json()
    assert r.json()["error_code"] == "member_identity.invalid"

    # A secret is not an identity field.
    r = _create(test_client, org, tableau, auth_policy="user_required", bindings={"secret_value": "tableau_user"})
    assert r.status_code == 400, r.json()

    r = _create(test_client, org, tableau, auth_policy="user_required", bindings={"run_as_user": "tableau_user"})
    assert r.status_code == 200, r.json()
    assert r.json()["allowed_user_auth_modes"] == ["member_mapped"]


@pytest.mark.e2e
def test_each_member_reaches_tableau_as_their_own_mapped_user(test_client, org, tableau):
    dana = org["invite"]({"tableau_user": "dana"})
    noa = org["invite"]({"tableau_user": "noa"})
    unmapped = org["invite"]()
    conn = _create(test_client, org, tableau, auth_policy="user_required",
                   bindings={"run_as_user": "tableau_user"}).json()

    # Tableau decides per user: noa may not see Payroll.
    assert _visible(_client_for(conn["id"], dana["user_id"])) == ["Payroll", "Superstore"]
    assert _visible(_client_for(conn["id"], noa["user_id"])) == ["Superstore"]
    signed_in = [s["user"] for s in tableau.accepted_signins()]
    assert "dana" in signed_in and "noa" in signed_in

    # No attribute: blocked, not handed the service user. Admins included.
    _blocked(conn["id"], unmapped["user_id"])
    _blocked(conn["id"], org["admin_user_id"])

    # Indexing has no signed-in user: the saved service user builds the catalog.
    assert _visible(_client_for(conn["id"], None)) == ["Payroll", "Superstore"]


@pytest.mark.e2e
def test_a_member_mapped_to_a_user_tableau_does_not_know_is_refused(test_client, org, tableau):
    ghost = org["invite"]({"tableau_user": "not-on-the-site"})
    conn = _create(test_client, org, tableau, auth_policy="user_required",
                   bindings={"run_as_user": "tableau_user"}).json()
    with pytest.raises(RuntimeError):
        _client_for(conn["id"], ghost["user_id"]).list_published_datasources()
    # Only the service user (the connection test, indexing) ever got a session.
    assert {s["user"] for s in tableau.accepted_signins()} <= {"svc-bow"}
    assert any(not s["ok"] for s in tableau.signins)


@pytest.mark.e2e
def test_a_connection_limited_to_projects_stays_inside_them_for_every_member(test_client, org, tableau):
    dana = org["invite"]({"tableau_user": "dana"})
    payroll = next(d["id"] for d in tableau.datasources if d["name"] == "Payroll")
    r = _create(test_client, org, tableau, auth_policy="user_required",
                bindings={"run_as_user": "tableau_user"}, config={"projects": "Sales"})
    assert r.status_code == 200, r.json()

    # dana may see Payroll in Tableau; this connection does not reach it.
    for user_id in (dana["user_id"], None):
        client = _client_for(r.json()["id"], user_id)
        assert _visible(client) == ["Superstore"]
        with pytest.raises(RuntimeError):
            client.execute_query(payroll, [{"fieldCaption": "Salary"}])
    assert not any(q["path"] == "/vds/query-datasource" for q in tableau.requests)


@pytest.mark.e2e
def test_a_connection_limited_to_a_project_that_does_not_exist_is_not_created(test_client, org, tableau):
    r = _create(test_client, org, tableau, config={"projects": "No such project"})
    assert r.status_code >= 400, r.json()
