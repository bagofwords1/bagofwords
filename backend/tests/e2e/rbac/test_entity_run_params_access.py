"""Who may run a saved entity with parameter VALUES.

A values run never rewrites the shared snapshot, so it needs only what
reading the entity needs: the entity visible to the caller and access to
its data sources. Refreshing the shared snapshot (a run WITHOUT values)
keeps the stronger authoring gate: a plain Run by anyone below it gets
their own result with the defaults (`run_scope: "personal"`) and leaves
the snapshot alone, while a run that also edits the definition is refused.

Run:
    cd backend && uv run pytest tests/e2e/rbac/test_entity_run_params_access.py -v
"""
import uuid

import pytest
from tests.fixtures.http import auth_headers as _hdr


CODE = """
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame({"year": [params.get("year")], "clients": [len(ds_clients)]})
"""
YEAR_SPEC = {"name": "year", "type": "number", "source": "input", "default": None, "required": False}


def _entity(test_client, token, org_id, ds_ids):
    resp = test_client.post(
        "/api/entities/global",
        json={
            "type": "model", "title": "Sales by year", "slug": f"sales-{uuid.uuid4().hex[:8]}",
            "code": CODE, "data": {}, "status": "published",
            "parameters": [YEAR_SPEC], "data_source_ids": ds_ids,
        },
        headers=_hdr(token, org_id),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    ds_public = sqlite_data_source(name="pub_agent", user_token=admin["token"], org_id=org_id, is_public=True)
    ds_private = sqlite_data_source(name="prv_agent", user_token=admin["token"], org_id=org_id)
    member = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    return {"org_id": org_id, "admin": admin, "member": member, "ds_public": ds_public, "ds_private": ds_private}


def _snapshot(test_client, world, ent):
    resp = test_client.get(f"/api/entities/{ent['id']}", headers=_hdr(world["admin"]["token"], world["org_id"]))
    assert resp.status_code == 200, resp.text
    return resp.json().get("last_refreshed_at"), resp.json().get("data")


def _assert_plain_run_is_personal(test_client, world, ent, h):
    before = _snapshot(test_client, world, ent)
    run = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=h)
    assert run.status_code == 200, run.text
    assert run.json()["run_scope"] == "personal"
    assert run.json()["data"]["rows"], "the caller gets their own result"
    assert _snapshot(test_client, world, ent) == before, "the shared snapshot is untouched"


@pytest.mark.e2e
def test_member_with_access_can_run_values_but_not_rewrite_the_snapshot(test_client, world):
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [world["ds_public"]["id"]])
    h = _hdr(world["member"]["token"], world["org_id"])

    values = test_client.post(f"/api/entities/{ent['id']}/run", json={"params": {"year": 2022}}, headers=h)
    assert values.status_code == 200, values.text
    assert values.json()["data"]["rows"][0]["year"] == 2022
    assert values.json()["data"]["rows"][0]["clients"] >= 1, "member's own credentials built the clients"

    _assert_plain_run_is_personal(test_client, world, ent, h)

    edit = test_client.post(f"/api/entities/{ent['id']}/run", json={"title": "Renamed"}, headers=h)
    assert edit.status_code == 403, edit.text


def _grant_through_folder(test_client, world, ds_id):
    """Put the agent in a folder and share the folder (Viewer) with the member:
    the member reaches the agent only through the folder."""
    a = _hdr(world["admin"]["token"], world["org_id"])
    folder = test_client.post("/api/folders", json={"name": f"f-{uuid.uuid4().hex[:6]}"}, headers=a)
    assert folder.status_code == 200, folder.text
    fid = folder.json()["id"]
    placed = test_client.put(f"/api/folders/items/agent/{ds_id}/placement", json={"parent_id": fid}, headers=a)
    assert placed.status_code == 200, placed.text
    shared = test_client.put(
        f"/api/folders/{fid}/share",
        json={"principal_type": "user", "principal_id": world["member"]["user_id"], "role": "Viewer"},
        headers=a,
    )
    assert shared.status_code == 200, shared.text


@pytest.mark.e2e
@pytest.mark.parametrize("access", ["public_agent", "folder_viewer"])
def test_run_with_every_field_empty_is_the_callers_own_run(test_client, world, access):
    """Every parameter left at its (empty) default: the body carries no values,
    which is a plain Run. A member who may not rewrite the shared result gets
    their own run with the defaults - however they reach the agent - instead of
    a permission error, and the shared result is untouched."""
    ds = world["ds_public"] if access == "public_agent" else world["ds_private"]
    if access == "folder_viewer":
        _grant_through_folder(test_client, world, ds["id"])
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [ds["id"]])
    h = _hdr(world["member"]["token"], world["org_id"])

    before = _snapshot(test_client, world, ent)
    run = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=h)
    assert run.status_code == 200, run.text
    assert run.json()["run_scope"] == "personal"
    rows = run.json()["data"]["rows"]
    assert len(rows) == 1 and rows[0]["year"] is None, "every parameter at its default"
    assert _snapshot(test_client, world, ent) == before


@pytest.mark.e2e
def test_member_without_access_cannot_run_values(test_client, world):
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [world["ds_private"]["id"]])
    h = _hdr(world["member"]["token"], world["org_id"])
    resp = test_client.post(f"/api/entities/{ent['id']}/run", json={"params": {"year": 2022}}, headers=h)
    assert resp.status_code in (403, 404), resp.text


@pytest.mark.e2e
def test_admin_runs_values_and_refreshes(test_client, world):
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [world["ds_public"]["id"]])
    h = _hdr(world["admin"]["token"], world["org_id"])
    values = test_client.post(f"/api/entities/{ent['id']}/run", json={"params": {"year": 2021}}, headers=h)
    assert values.status_code == 200
    assert values.json()["run_scope"] == "personal"

    before = _snapshot(test_client, world, ent)
    refresh = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=h)
    assert refresh.status_code == 200, refresh.text
    assert refresh.json()["run_scope"] == "shared"
    after = _snapshot(test_client, world, ent)
    assert after[0] and after[0] != before[0], "the shared snapshot was refreshed"
    assert after[1]["rows"], "the shared snapshot holds the run's rows"


@pytest.mark.e2e
def test_dsless_snapshot_refresh_stays_an_admin_capability(test_client, world):
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [])
    h = _hdr(world["member"]["token"], world["org_id"])
    _assert_plain_run_is_personal(test_client, world, ent, h)
    assert test_client.post(f"/api/entities/{ent['id']}/run", json={"title": "Renamed"}, headers=h).status_code == 403
    assert test_client.post(f"/api/entities/{ent['id']}/run", json={"params": {"year": 2020}}, headers=h).status_code == 200


# ── Who a plain Run writes the shared result for ─────────────────────────
# Only org admins, org `manage_entities` holders, and a `manage` grant on
# every agent the query reads. Everyone else who can read the query gets their
# own run with the defaults - the query's owner and a narrower
# `create_entities` grant included.

@pytest.fixture
def principals(test_client, world, invite_user_to_org, grant_resource, create_role, assign_role):
    org_id, admin_token = world["org_id"], world["admin"]["token"]

    def member_with(grants=(), org_perms=()):
        m = invite_user_to_org(org_id=org_id, admin_token=admin_token)
        for ds_key, perms in grants:
            r = grant_resource(
                resource_type="data_source", resource_id=world[ds_key]["id"], principal_type="user",
                principal_id=m["user_id"], permissions=list(perms), user_token=admin_token, org_id=org_id,
            )
            assert r.status_code in (200, 201), r.text
        if org_perms:
            role = create_role(name=f"r-{uuid.uuid4().hex[:6]}", permissions=list(org_perms),
                               user_token=admin_token, org_id=org_id)
            assert role.status_code == 200, role.text
            r = assign_role(role_id=role.json()["id"], principal_type="user", principal_id=m["user_id"],
                            user_token=admin_token, org_id=org_id)
            assert r.status_code in (200, 201), r.text
        return m

    return member_with


def _member_query(test_client, world, *, code=CODE, parameters=None, approved=False):
    """A query the plain member authored on the public agent (they do not
    manage it): their draft, or - with approved=True - suggested and approved
    by the admin, i.e. shared with everyone."""
    h = _hdr(world["member"]["token"], world["org_id"])
    created = test_client.post("/api/entities", json={
        "type": "model", "title": f"Mine {uuid.uuid4().hex[:6]}", "code": code, "data": {}, "status": "published",
        "parameters": [YEAR_SPEC] if parameters is None else parameters,
        "data_source_ids": [world["ds_public"]["id"]],
    }, headers=h)
    assert created.status_code == 200, created.text
    ent = created.json()
    assert ent["owner_id"] == world["member"]["user_id"]
    if approved:
        if ent.get("global_status") != "suggested":
            assert test_client.post(f"/api/entities/{ent['id']}/suggest", headers=h).status_code == 200
        r = test_client.post(f"/api/entities/{ent['id']}/approve", headers=_hdr(world["admin"]["token"], world["org_id"]))
        assert r.status_code == 200, r.text
        assert r.json()["global_status"] == "approved"
        ent = r.json()
    return ent


def _plain_run_scope(test_client, world, ent, token):
    before = _snapshot(test_client, world, ent)
    run = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=_hdr(token, world["org_id"]))
    assert run.status_code == 200, run.text
    after = _snapshot(test_client, world, ent)
    scope = run.json()["run_scope"]
    if scope == "personal":
        assert after == before, "a personal run never writes the shared snapshot"
    else:
        assert after[0] != before[0] and after[1]["rows"], "a shared run refreshes the snapshot"
    return scope


@pytest.mark.e2e
@pytest.mark.parametrize("who, expected", [
    ("org_admin", "shared"),
    ("org_manage_entities", "shared"),
    ("agent_manager", "shared"),
    ("create_entities_only", "personal"),
    ("plain_member", "personal"),
])
def test_plain_run_writes_the_shared_result_only_for_managers(test_client, world, principals, who, expected):
    # A public agent: every principal can read the query, so only the right
    # to write the shared result differs between them.
    ds_key = "ds_public"
    token = {
        "org_admin": lambda: world["admin"]["token"],
        "org_manage_entities": lambda: principals(org_perms=["manage_entities"])["token"],
        "agent_manager": lambda: principals(grants=[(ds_key, ["manage"])])["token"],
        "create_entities_only": lambda: principals(grants=[(ds_key, ["create_entities"])])["token"],
        "plain_member": lambda: principals()["token"],
    }[who]()
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [world[ds_key]["id"]])
    assert _plain_run_scope(test_client, world, ent, token) == expected


@pytest.mark.e2e
@pytest.mark.parametrize("approved, expected", [(False, "shared"), (True, "personal")])
def test_the_owner_refreshes_their_query_only_until_it_is_approved(test_client, world, approved, expected):
    """An owner who does not manage the agent keeps their own unapproved query
    (draft / suggested) fresh for its reviewers; once approved it is shared,
    and their Run is their own."""
    ent = _member_query(test_client, world, approved=approved)
    assert _plain_run_scope(test_client, world, ent, world["member"]["token"]) == expected


@pytest.mark.e2e
def test_only_the_owner_refreshes_an_unapproved_draft(test_client, world, principals):
    """The draft exception is the owner's alone: another reader without
    `manage` runs the same draft for themselves."""
    ent = _member_query(test_client, world)
    # A reviewer-tier member (create_entities, not manage) can open the draft.
    reviewer = principals(grants=[("ds_public", ["create_entities"])])
    assert _plain_run_scope(test_client, world, ent, reviewer["token"]) == "personal"


@pytest.mark.e2e
def test_managing_only_some_of_the_agents_is_not_enough(test_client, world, principals):
    m = principals(grants=[("ds_private", ["manage"])])
    ent = _entity(test_client, world["admin"]["token"], world["org_id"],
                  [world["ds_private"]["id"], world["ds_public"]["id"]])
    assert _plain_run_scope(test_client, world, ent, m["token"]) == "personal"


FRESH_CODE = """
def generate_df(ds_clients, excel_files, params):
    import uuid
    import pandas as pd
    return pd.DataFrame({"nonce": [uuid.uuid4().hex], "year": [params.get("year")]})
"""


@pytest.mark.e2e
def test_a_personal_run_executes_every_time(test_client, world):
    """Clicking Run is asking for fresh rows: a personal Run never hands back
    the caller's cached result from an earlier click."""
    ent = _entity(test_client, world["admin"]["token"], world["org_id"], [world["ds_public"]["id"]])
    test_client.put(f"/api/entities/{ent['id']}", json={"code": FRESH_CODE},
                    headers=_hdr(world["admin"]["token"], world["org_id"]))
    h = _hdr(world["member"]["token"], world["org_id"])
    nonces = []
    for _ in range(2):
        run = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=h)
        assert run.status_code == 200, run.text
        assert run.json()["run_scope"] == "personal"
        nonces.append(run.json()["data"]["rows"][0]["nonce"])
    assert nonces[0] != nonces[1], "the second Run executed again"


FAILING_CODE = """
def generate_df(ds_clients, excel_files, params):
    raise KeyError("missing_column_zq7")
"""


@pytest.mark.e2e
def test_the_owner_sees_their_own_querys_error(test_client, world):
    """An owner without `manage` runs their approved query for themselves - and
    still gets their code's error, as when they edit it. A reader of someone
    else's query does not."""
    h = _hdr(world["member"]["token"], world["org_id"])
    ent = _member_query(test_client, world, approved=True)
    admin_h = _hdr(world["admin"]["token"], world["org_id"])
    assert test_client.put(f"/api/entities/{ent['id']}", json={"code": FAILING_CODE}, headers=admin_h).status_code == 200
    before = _snapshot(test_client, world, ent)

    run = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=h)
    assert run.status_code == 422, run.text
    assert "missing_column_zq7" in run.text
    assert _snapshot(test_client, world, ent) == before, "a failed personal run writes nothing shared"

    other = _entity(test_client, world["admin"]["token"], world["org_id"], [world["ds_public"]["id"]])
    test_client.put(f"/api/entities/{other['id']}", json={"code": FAILING_CODE},
                    headers=_hdr(world["admin"]["token"], world["org_id"]))
    run = test_client.post(f"/api/entities/{other['id']}/run", json={}, headers=h)
    assert run.status_code == 422, run.text
    assert "missing_column_zq7" not in run.text


@pytest.mark.e2e
@pytest.mark.parametrize("body", [
    {"title": None}, {"code": None}, {"view": None}, {"status": None}, {"description": None},
    {"slug": "not-applied-by-run"},
])
def test_a_body_that_changes_nothing_is_a_plain_run(test_client, world, body):
    """Classification follows what the run applies, not which keys are present:
    null definition fields are skipped and `slug` is never written by a run, so
    such a body is a plain Run - the owner without `manage` gets their own
    result and the shared snapshot is untouched."""
    h = _hdr(world["member"]["token"], world["org_id"])
    ent = _member_query(test_client, world, approved=True)
    before = _snapshot(test_client, world, ent)
    run = test_client.post(f"/api/entities/{ent['id']}/run", json=body, headers=h)
    assert run.status_code == 200, run.text
    assert run.json()["run_scope"] == "personal"
    assert _snapshot(test_client, world, ent) == before


@pytest.mark.e2e
def test_an_owners_personal_run_reports_the_values_it_ran_with(test_client, world):
    """The owner's personal Run returns `applied_params` of THIS run (the
    defaults), not those the shared snapshot was produced with."""
    admin_h = _hdr(world["admin"]["token"], world["org_id"])
    h = _hdr(world["member"]["token"], world["org_id"])
    ent = _member_query(test_client, world, parameters=[dict(YEAR_SPEC, default=2024)], approved=True)
    # The shared snapshot is produced with 2024; then the default moves on.
    shared = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=admin_h)
    assert shared.status_code == 200 and shared.json()["applied_params"] == {"year": 2024}, shared.text
    moved = test_client.put(f"/api/entities/{ent['id']}", json={"parameters": [dict(YEAR_SPEC, default=2030)]},
                            headers=admin_h)
    assert moved.status_code == 200, moved.text
    run = test_client.post(f"/api/entities/{ent['id']}/run", json={}, headers=h)
    assert run.status_code == 200, run.text
    assert run.json()["run_scope"] == "personal"
    assert run.json()["applied_params"] == {"year": 2030}, "this run's values, not the snapshot's"
    assert run.json()["data"]["rows"][0]["year"] == 2030


DAY_SPEC = {"name": "day", "type": "string", "source": "input", "default": None, "required": False}
SECRET = "salary_table"


def _value_query(test_client, world, raises):
    """A saved query of text parameters whose code fails like ``raises`` says."""
    code = ("from datetime import datetime\n"
            "def generate_df(ds_clients, excel_files, params):\n    import pandas as pd\n"
            f"    day, region = params.get('day'), params.get('region')\n    if day or region:\n        {raises}\n"
            "    return pd.DataFrame({'day': [day]})")
    resp = test_client.post(
        "/api/entities/global",
        json={"type": "model", "title": "By day", "slug": f"day-{uuid.uuid4().hex[:8]}", "code": code, "data": {},
              "status": "published", "parameters": [DAY_SPEC, {**DAY_SPEC, "name": "region"}],
              "data_source_ids": [world["ds_public"]["id"]]},
        headers=_hdr(world["admin"]["token"], world["org_id"]),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


NAMED, UNNAMED, HIDDEN = "entity.value_format_named", "entity.value_format", "entity.run_failed"


@pytest.mark.e2e
@pytest.mark.parametrize("raises,expected", [
    # PostgreSQL quotes the value; the message names the parameter, never the query.
    (f"""raise ValueError('date/time field value out of range: "' + day + '" LINE 1: select * from {SECRET}')""", NAMED),
    (f"""raise ValueError('invalid input syntax for type date: "' + day + '" in {SECRET}')""", NAMED),
    ("datetime.strptime(day, '%Y/%m/%d')", NAMED),
    # SQL Server does not say which value.
    (f"raise ValueError('Conversion failed when converting date and/or time from character string. {SECRET}')", UNNAMED),
    # Not about a value's format: the owner's problem, still without its text.
    (f"raise ValueError('relation {SECRET} does not exist')", HIDDEN),
], ids=["pg-range", "pg-syntax", "strptime", "mssql", "other"])
def test_a_value_of_the_wrong_format_is_named_without_the_query(test_client, world, raises, expected):
    eid = _value_query(test_client, world, raises)
    resp = test_client.post(f"/api/entities/{eid}/run", json={"params": {"day": "2026-02-31", "region": "EU"}},
                            headers=_hdr(world["member"]["token"], world["org_id"]))
    body = resp.json()
    assert (resp.status_code, body["error_code"]) == (422, expected), resp.text
    assert body["params"] == ({"name": "day"} if expected == NAMED else {})
    assert SECRET not in resp.text


@pytest.mark.e2e
def test_a_format_failure_with_no_typed_value_is_the_owners(test_client, world):
    """The reader typed nothing (or only a number): nothing of theirs to check."""
    eid = _entity(test_client, world["admin"]["token"], world["org_id"], [world["ds_public"]["id"]])["id"]
    h = _hdr(world["admin"]["token"], world["org_id"])
    broken = "def generate_df(ds_clients, excel_files, params):\n    raise ValueError('invalid input syntax for type date: \"x\"')"
    assert test_client.put(f"/api/entities/{eid}", json={"code": broken}, headers=h).status_code == 200
    resp = test_client.post(f"/api/entities/{eid}/run", json={"params": {"year": 2020}},
                            headers=_hdr(world["member"]["token"], world["org_id"]))
    assert resp.json()["error_code"] == HIDDEN, resp.text
