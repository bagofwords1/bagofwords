"""Save Query -> "Update existing": overwrite a saved query with a later result.

Contract under test:

- ``PUT /api/entities/{id}/from_step/{step_id}`` replaces the saved query's
  code, parameters and result with the step's, and keeps what other things
  refer to and what a reviewer decided: id, slug, owner, status, review state.
- Who may overwrite is who may EDIT the query (the same rules as PUT), and the
  caller must also be allowed to read the step's conversation.
- ``GET /api/entities/from_step/{step_id}/overwrite_targets`` lists exactly the
  queries the caller may overwrite, and names the one the step most plausibly
  updates.
- The existing ``POST /api/entities/from_step/{step_id}`` is unchanged: it
  still creates a new query.
- Saved queries written before this existed (no parameters, no source step,
  no review state) can be overwritten like any other.

The organization is the one from test_saved_query_lineage (nested folders,
people reaching agents through folder, group and direct grants).
"""
import uuid

import pytest
from sqlalchemy import text

from tests.e2e.rbac.test_rbac_entity_creation import (  # noqa: F401 - fixtures
    _create_report, _hdr, _seed_step, user_scoped_world, world,
)
from tests.e2e.rbac.test_rbac_entity_creation import _run as _arun
from tests.e2e.rbac.test_saved_query_lineage import (  # noqa: F401 - `org` is a fixture
    _agent_code, _in_db, _rows, _step, org,
)

pytestmark = pytest.mark.e2e


def _report(w, actor, *agents):
    return w["ok"](actor, "POST", "reports", {
        "title": f"r-{uuid.uuid4().hex[:6]}", "data_sources": [w["agents"][a]["id"] for a in agents]})["id"]


def _share(w, report):
    """Let everyone in the organization read the conversation, so a test
    isolates the right to edit the QUERY from the right to read the result."""
    owner = w["lead"]
    w["ok"](owner, "PUT", f"reports/{report}/visibility/conversation", {"visibility": "internal"})


def _sql_step(w, actor, report, agent, sql):
    return _step(w, actor, report, _agent_code(w["keys"][agent], sql))


def _save(w, actor, step, agent, *, title=None, publish=True):
    return w["ok"](actor, "POST", f"entities/from_step/{step}", {
        "title": title or f"Saved {uuid.uuid4().hex[:6]}", "publish": publish,
        "data_source_ids": [w["agents"][agent]["id"]]})


def _overwrite(w, actor, entity_id, step, body=None):
    return w["call"](actor, "PUT", f"entities/{entity_id}/from_step/{step}", body or {})


def _targets(w, actor, step, **params):
    return w["ok"](actor, "GET", f"entities/from_step/{step}/overwrite_targets", params=params or None)


def _target_ids(w, actor, step, **params):
    return {t["id"] for t in _targets(w, actor, step, **params)["targets"]}


def _columns(entity_json):
    return {c.get("field") for c in (entity_json.get("data") or {}).get("columns") or []}


@pytest.fixture
def saved(org):
    """A published query on Agent Alpha saved by the tree's manager, and a
    later result of theirs with other columns."""
    w = org
    report = _report(w, w["lead"], "alpha")
    first = _sql_step(w, w["lead"], report, "alpha", "select 1 as one, 2 as two")
    entity = _save(w, w["lead"], first, "alpha", title="Alpha totals")
    later = _sql_step(w, w["lead"], report, "alpha", "select 7 as seven")
    return dict(w=w, report=report, first=first, later=later, entity=entity)


# ── what an overwrite replaces and what it keeps ────────────────────────────

def test_overwrite_replaces_the_definition_and_keeps_the_querys_identity(saved):
    w, entity = saved["w"], saved["entity"]
    before = w["ok"](w["lead"], "GET", f"entities/{entity['id']}")
    assert _columns(before) == {"one", "two"}

    response = _overwrite(w, w["lead"], entity["id"], saved["later"])
    assert response.status_code == 200, response.text
    after = w["ok"](w["lead"], "GET", f"entities/{entity['id']}")

    # Replaced: the code, its result and the step it came from.
    assert "seven" in after["code"] and after["code"] != before["code"]
    assert _columns(after) == {"seven"}
    assert [r["seven"] for r in _rows(after)] == [7]
    assert after["source_step_id"] == saved["later"]

    # Kept: everything that names the query or records a decision about it.
    for kept in ("id", "slug", "title", "description", "type", "owner_id", "status",
                 "global_status", "private_status", "published_at", "pinned"):
        assert after[kept] == before[kept], kept
    assert {d["id"] for d in after["data_sources"]} == {d["id"] for d in before["data_sources"]}


def test_overwrite_updates_a_query_instead_of_adding_one(saved):
    w = saved["w"]
    listed = lambda: {e["id"] for e in w["ok"](w["lead"], "GET", "entities", params={
        "data_source_ids": w["agents"]["alpha"]["id"]})}
    before = listed()
    assert _overwrite(w, w["lead"], saved["entity"]["id"], saved["later"]).status_code == 200
    assert listed() == before


def test_overwrite_takes_the_title_description_and_type_it_is_given(saved):
    w, entity = saved["w"], saved["entity"]
    title, description = f"Renamed {uuid.uuid4().hex[:6]}", "Now by week"
    response = _overwrite(w, w["lead"], entity["id"], saved["later"],
                          {"title": title, "description": description, "type": "metric"})
    assert response.status_code == 200, response.text
    after = w["ok"](w["lead"], "GET", f"entities/{entity['id']}")
    assert (after["title"], after["description"], after["type"]) == (title, description, "metric")
    assert after["slug"] == entity["slug"]


def test_the_saved_badge_follows_the_step_the_query_now_comes_from(saved):
    """A result card shows "Saved" from its step's `created_entity_id`."""
    w, entity = saved["w"], saved["entity"]

    def created_entity(step_id):
        row = _in_db(lambda db: db.execute(
            text("select id from entities where source_step_id = :s and deleted_at is null"), {"s": step_id}))
        return [r[0] for r in row.all()]

    assert created_entity(saved["first"]) == [entity["id"]]
    assert _overwrite(w, w["lead"], entity["id"], saved["later"]).status_code == 200
    assert created_entity(saved["first"]) == []
    assert created_entity(saved["later"]) == [entity["id"]]
    # Overwriting again with the same result is a repeat, not a conflict.
    assert _overwrite(w, w["lead"], entity["id"], saved["later"]).status_code == 200


def test_saving_as_new_still_creates_a_new_query(saved):
    """The dialog's other mode, and every caller written before this: POST."""
    w = saved["w"]
    created = _save(w, w["lead"], saved["later"], "alpha", title="Alpha totals")
    assert created["id"] != saved["entity"]["id"]
    untouched = w["ok"](w["lead"], "GET", f"entities/{saved['entity']['id']}")
    assert _columns(untouched) == {"one", "two"}


def test_a_result_already_saved_as_one_query_cannot_overwrite_another(saved):
    w = saved["w"]
    _save(w, w["lead"], saved["later"], "alpha")
    response = _overwrite(w, w["lead"], saved["entity"]["id"], saved["later"])
    assert response.status_code == 400, response.text
    assert _columns(w["ok"](w["lead"], "GET", f"entities/{saved['entity']['id']}")) == {"one", "two"}


def test_a_result_that_loads_the_query_cannot_overwrite_it(saved):
    """`load_entity(<the query>)` saved INTO that query would load itself."""
    w, entity = saved["w"], saved["entity"]
    for ref in (entity["id"], entity["slug"], entity["title"].upper()):
        code = f"def generate_df(ds_clients, excel_files):\n    return load_entity({ref!r})\n"
        step = _step(w, w["lead"], saved["report"], code)
        response = _overwrite(w, w["lead"], entity["id"], step)
        assert response.status_code == 400, (ref, response.text)
    assert _columns(w["ok"](w["lead"], "GET", f"entities/{entity['id']}")) == {"one", "two"}


def test_only_a_successful_step_of_this_organization_overwrites(saved):
    w, entity = saved["w"], saved["entity"]
    assert _overwrite(w, w["lead"], entity["id"], str(uuid.uuid4())).status_code == 400
    assert _overwrite(w, w["lead"], str(uuid.uuid4()), saved["later"]).status_code == 404


# ── who may overwrite ───────────────────────────────────────────────────────

def test_overwriting_takes_the_right_to_edit_the_query(saved):
    """Managing the query's agent (here through a group's folder grant) is the
    right to edit it; reading the agent, or access to another one, is not."""
    w, entity = saved["w"], saved["entity"]
    _share(w, saved["report"])

    for reader in ("analyst", "alpha_analyst", "squad_analyst", "outsider"):
        response = _overwrite(w, w[reader], entity["id"], saved["later"])
        assert response.status_code in (403, 404), (reader, response.text)
        assert entity["id"] not in _target_ids(w, w[reader], saved["later"]), reader
    assert _columns(w["ok"](w["lead"], "GET", f"entities/{entity['id']}")) == {"one", "two"}

    assert entity["id"] in _target_ids(w, w["team_manager"], saved["later"])
    response = _overwrite(w, w["team_manager"], entity["id"], saved["later"])
    assert response.status_code == 200, response.text
    after = w["ok"](w["lead"], "GET", f"entities/{entity['id']}")
    assert _columns(after) == {"seven"}
    assert after["owner_id"] == entity["owner_id"], "the query stays its owner's"


def test_overwriting_needs_read_access_to_the_results_conversation(saved):
    """A manager of the agent may edit the query, but a result in someone
    else's private conversation is not theirs to copy."""
    w, entity = saved["w"], saved["entity"]
    response = _overwrite(w, w["team_manager"], entity["id"], saved["later"])
    assert response.status_code == 404, response.text
    assert w["call"](w["team_manager"], "GET",
                     f"entities/from_step/{saved['later']}/overwrite_targets").status_code == 404
    assert _columns(w["ok"](w["lead"], "GET", f"entities/{entity['id']}")) == {"one", "two"}


def test_a_suggestion_is_its_authors_to_overwrite_until_it_is_approved(org):
    w = org
    report = _report(w, w["analyst"], "alpha")
    first = _sql_step(w, w["analyst"], report, "alpha", "select 1 as one")
    suggestion = _save(w, w["analyst"], first, "alpha", publish=False)
    assert suggestion["global_status"] == "suggested"

    second = _sql_step(w, w["analyst"], report, "alpha", "select 2 as two")
    assert suggestion["id"] in _target_ids(w, w["analyst"], second)
    response = _overwrite(w, w["analyst"], suggestion["id"], second)
    assert response.status_code == 200, response.text
    pending = w["ok"](w["analyst"], "GET", f"entities/{suggestion['id']}")
    assert _columns(pending) == {"two"}
    # Still a suggestion: overwriting is not a way to publish.
    assert (pending["global_status"], pending["status"]) == ("suggested", "draft")

    w["ok"](w["admin"], "PUT", f"entities/{suggestion['id']}", {"status": "published"})
    third = _sql_step(w, w["analyst"], report, "alpha", "select 3 as three")
    assert suggestion["id"] not in _target_ids(w, w["analyst"], third)
    assert _overwrite(w, w["analyst"], suggestion["id"], third).status_code == 403
    assert _columns(w["ok"](w["admin"], "GET", f"entities/{suggestion['id']}")) == {"two"}


def test_moving_the_query_to_other_agents_takes_the_right_to_save_there(saved):
    w, entity = saved["w"], saved["entity"]
    _share(w, saved["report"])
    gamma, beta = w["agents"]["gamma"]["id"], w["agents"]["beta"]["id"]

    refused = _overwrite(w, w["team_manager"], entity["id"], saved["later"], {"data_source_ids": [gamma]})
    assert refused.status_code == 403, refused.text
    # An empty list is org-wide scope, an organization admin's call.
    assert _overwrite(w, w["team_manager"], entity["id"], saved["later"],
                      {"data_source_ids": []}).status_code == 403
    assert _columns(w["ok"](w["lead"], "GET", f"entities/{entity['id']}")) == {"one", "two"}

    moved = _overwrite(w, w["team_manager"], entity["id"], saved["later"], {"data_source_ids": [beta]})
    assert moved.status_code == 200, moved.text
    assert {d["id"] for d in moved.json()["data_sources"]} == {beta}


# ── the picker ──────────────────────────────────────────────────────────────

def test_targets_are_the_editable_queries_on_the_results_own_agents(saved):
    w, entity = saved["w"], saved["entity"]
    gamma_report = _report(w, w["admin"], "gamma")
    on_gamma = _save(w, w["admin"], _sql_step(w, w["admin"], gamma_report, "gamma", "select 1 as g"), "gamma")
    outside = _save(w, w["admin"], _sql_step(
        w, w["admin"], _report(w, w["admin"], "outside"), "outside", "select 1 as o"), "outside")

    # A result is offered the queries of the agent it came from: the manager
    # may edit both, and each result lists only its own agent's.
    assert _target_ids(w, w["lead"], saved["later"]) == {entity["id"]}
    lead_on_gamma = _sql_step(w, w["lead"], _report(w, w["lead"], "gamma"), "gamma", "select 3 as g3")
    assert _target_ids(w, w["lead"], lead_on_gamma) == {on_gamma["id"]}
    # The same holds for an admin, who may edit every query, and for a search.
    admin_step = _sql_step(w, w["admin"], gamma_report, "gamma", "select 2 as g2")
    assert _target_ids(w, w["admin"], admin_step) == {on_gamma["id"]}
    assert _target_ids(w, w["admin"], admin_step, q="alpha tot") == set()
    assert outside["id"] not in _target_ids(w, w["admin"], admin_step, q="saved")
    # The list is a filter for the dialog, not a rule: the manager may still
    # overwrite a query of another agent they manage.
    assert _overwrite(w, w["lead"], on_gamma["id"], saved["later"]).status_code == 200

    # The search narrows by title.
    assert _target_ids(w, w["lead"], saved["later"], q="alpha tot") == {entity["id"]}
    assert _target_ids(w, w["lead"], saved["later"], q=uuid.uuid4().hex) == set()

    # A query already saved from this very result is not offered to it.
    assert entity["id"] not in _target_ids(w, w["lead"], saved["first"])


def test_a_later_version_of_a_saved_query_is_offered_that_query_first(org):
    """Editing and re-running a query in a conversation adds a step to the
    SAME query: the query saved from its earlier version is what it updates."""
    w = org
    report = _report(w, w["lead"], "alpha")
    query = w["ok"](w["lead"], "POST", "queries", {"title": "q", "report_id": report})

    def run(sql):
        w["ok"](w["lead"], "POST", f"queries/{query['id']}/run", {"code": _agent_code(w["keys"]["alpha"], sql)})
        return w["ok"](w["lead"], "GET", f"queries/{query['id']}")["default_step"]["id"]

    first = run("select 1 as one")
    entity = _save(w, w["lead"], first, "alpha")
    _save(w, w["lead"], _sql_step(w, w["lead"], report, "alpha", "select 5 as five"), "alpha")
    second = run("select 2 as two")
    assert second != first

    found = _targets(w, w["lead"], second)
    assert (found["suggested_entity_id"], found["suggested_reason"]) == (entity["id"], "same_query")
    assert entity["id"] in {t["id"] for t in found["targets"]}


def test_a_result_named_like_a_saved_query_is_offered_that_query(saved):
    w, entity = saved["w"], saved["entity"]
    # No lineage and another name: nothing is suggested.
    assert _targets(w, w["lead"], saved["later"])["suggested_entity_id"] is None

    title = f"Weekly orders {uuid.uuid4().hex[:6]}"
    w["ok"](w["lead"], "PUT", f"entities/{entity['id']}", {"title": title})
    query = w["ok"](w["lead"], "POST", "queries", {"title": title.upper(), "report_id": saved["report"]})
    w["ok"](w["lead"], "POST", f"queries/{query['id']}/run",
            {"code": _agent_code(w["keys"]["alpha"], "select 9 as nine"), "title": title.upper()})
    step = w["ok"](w["lead"], "GET", f"queries/{query['id']}")["default_step"]
    if (step.get("title") or "").strip().lower() != title.lower():
        pytest.skip("the query API does not title the step after the query")
    found = _targets(w, w["lead"], step["id"])
    assert (found["suggested_entity_id"], found["suggested_reason"]) == (entity["id"], "same_title")


# ── saved queries from before this existed ──────────────────────────────────

@pytest.mark.parametrize("legacy", [
    # Before parameters and the link to the source step.
    dict(parameters=None, applied_params=None, source_step_id=None),
    # Before the review workflow: neither private nor global status.
    dict(private_status=None, global_status=None, reviewed_by_user_id=None),
    # Before views and data models were stored with the query.
    dict(view=None, original_data_model=None, last_refreshed_at=None),
])
def test_a_query_saved_by_an_older_version_can_be_overwritten(saved, legacy):
    """Rows written by earlier releases lack columns that came later. No API
    writes such a row today, so the columns are nulled in the database."""
    w, entity = saved["w"], saved["entity"]

    async def age(db):
        sets = ", ".join(f"{column} = NULL" for column in legacy)
        await db.execute(text(f"update entities set {sets} where id = :id"), {"id": entity["id"]})
        await db.commit()
    _in_db(age)

    assert entity["id"] in _target_ids(w, w["admin"], saved["later"])
    _share(w, saved["report"])
    response = _overwrite(w, w["admin"], entity["id"], saved["later"])
    assert response.status_code == 200, response.text
    after = w["ok"](w["admin"], "GET", f"entities/{entity['id']}")
    assert _columns(after) == {"seven"}
    assert after["source_step_id"] == saved["later"]
    assert (after["slug"], after["status"]) == (entity["slug"], entity["status"])
    # A review state the row never had is not invented by the overwrite.
    for column in ("private_status", "global_status"):
        if column in legacy:
            assert after[column] is None
    # ...and it still runs and still loads.
    assert w["call"](w["admin"], "POST", f"entities/{entity['id']}/run", {}).status_code == 200


def test_a_query_whose_source_step_is_gone_can_be_overwritten(saved):
    """Retention deletes old conversations; the saved query outlives them
    with no source step."""
    w, entity = saved["w"], saved["entity"]
    assert _overwrite(w, w["lead"], entity["id"], saved["later"]).status_code == 200
    w["ok"](w["lead"], "DELETE", f"reports/{saved['report']}")
    report = _report(w, w["lead"], "alpha")
    fresh = _sql_step(w, w["lead"], report, "alpha", "select 11 as eleven")
    assert entity["id"] in _target_ids(w, w["lead"], fresh)
    response = _overwrite(w, w["lead"], entity["id"], fresh)
    assert response.status_code == 200, response.text
    assert _columns(response.json()) == {"eleven"}


# ── results cached per reader, and rows that are one person's ───────────────

VERSIONED_CODE = '''def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame([{{"version": "{version}", "year": params.get("year")}}])
'''
YEAR = {"name": "year", "type": "number", "label": "Year", "default": None, "required": False, "source": "input"}


def _declared_step(w, actor, report, version, specs):
    """A step whose query declares parameters. The agent declares them; no
    API does, so they are written to the query row."""
    query = w["ok"](actor, "POST", "queries", {"title": f"q-{version}", "report_id": report})

    async def declare(db):
        import json
        await db.execute(text("update queries set parameters = :p where id = :id"),
                         {"p": json.dumps(specs), "id": query["id"]})
        await db.commit()
    _in_db(declare)
    run = w["ok"](actor, "POST", f"queries/{query['id']}/run", {"code": VERSIONED_CODE.format(version=version)})
    assert not run.get("error"), run
    return w["ok"](actor, "GET", f"queries/{query['id']}")["default_step"]["id"]


def test_a_readers_cached_result_does_not_outlive_the_code_it_came_from(org):
    """A run with parameter values is cached per reader. After an overwrite
    the same values must run the NEW code, also when the new result is older
    than the cached one (the cache is otherwise compared by time)."""
    w = org
    report = _report(w, w["lead"], "alpha")
    old = _declared_step(w, w["lead"], report, "old", [YEAR])
    new = _declared_step(w, w["lead"], report, "new", [YEAR])
    entity = _save(w, w["lead"], old, "alpha")
    assert [p["name"] for p in entity["parameters"]] == ["year"]

    def run_for(year):
        body = w["ok"](w["lead"], "POST", f"entities/{entity['id']}/run", {"params": {"year": year}})
        return [(r["version"], r["year"]) for r in _rows(body)]

    year = 2031
    assert run_for(year) == [("old", year)]
    assert _overwrite(w, w["lead"], entity["id"], new).status_code == 200
    assert run_for(year) == [("new", year)]


def test_overwriting_replaces_the_declared_parameters(org):
    w = org
    report = _report(w, w["lead"], "alpha")
    entity = _save(w, w["lead"], _declared_step(w, w["lead"], report, "old", [YEAR]), "alpha")
    plain = _sql_step(w, w["lead"], report, "alpha", "select 1 as one")
    response = _overwrite(w, w["lead"], entity["id"], plain)
    assert response.status_code == 200, response.text
    assert not response.json()["parameters"]
    # A value for a parameter the query no longer declares is refused.
    assert w["call"](w["lead"], "POST", f"entities/{entity['id']}/run",
                     {"params": {"year": 2031}}).status_code == 400


def test_someone_elses_rows_do_not_become_the_owners_result(test_client, user_scoped_world):
    """On an agent where each person signs in with their own credentials, a
    saved query's stored result is its OWNER's. An agent manager may overwrite
    the query, but their rows must not be stored as the owner's result."""
    w = user_scoped_world
    entity_id, agent = w["entity"]["id"], w["ds_public"]["id"]
    admin, manager = (_hdr(w[p]["token"], w["org_id"]) for p in ("admin", "owner"))
    theirs = {"rows": [{"v": "manager-private-row"}], "columns": [{"field": "v"}]}

    manager_report = _create_report(test_client, w["owner"]["token"], w["org_id"], [agent])
    manager_step = _arun(_seed_step(manager_report, data=theirs))
    response = test_client.put(f"/api/entities/{entity_id}/from_step/{manager_step}", json={}, headers=manager)
    assert response.status_code == 200, response.text
    for reader in (admin, manager):
        seen = test_client.get(f"/api/entities/{entity_id}", headers=reader).json()
        assert "manager-private-row" not in str(seen.get("data")), "another person's rows were stored or served"
    stored = test_client.get(f"/api/entities/{entity_id}", headers=admin).json()
    assert stored["source_step_id"] == manager_step and stored["data"] in ({}, None)

    # The owner overwriting with their own result keeps their own rows.
    mine = {"rows": [{"v": "owner-new-row"}], "columns": [{"field": "v"}]}
    admin_step = _arun(_seed_step(
        _create_report(test_client, w["admin"]["token"], w["org_id"], [agent]), data=mine))
    assert test_client.put(f"/api/entities/{entity_id}/from_step/{admin_step}", json={},
                           headers=admin).status_code == 200
    stored = test_client.get(f"/api/entities/{entity_id}", headers=admin).json()["data"]
    # Stamped with the definition it came from, as a run's result is (that is
    # how a later edit to the query is noticed): the rows are the owner's.
    assert {k: v for k, v in stored.items() if k != "info"} == mine
    assert test_client.get(f"/api/entities/{entity_id}", headers=manager).json()["data"] in ({}, None)
