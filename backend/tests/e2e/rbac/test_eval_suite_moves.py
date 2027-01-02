"""Moving eval cases between suites from chat follows the same rules as the API.

Two gaps made "move these evals to suite X" fail in a training chat:

* Nothing listed suites, so the agent only knew a suite's id if a case it had
  already found sat inside it. An empty or new suite could not be named as a
  destination. ``list_eval_suites`` lists them; ``move_evals`` takes a name.
* ``edit_eval`` set ``case.suite_id`` itself, so chat could do what
  ``PATCH /api/tests/cases/{id}`` refuses: file a case into a project folder's
  suite. Every chat move now runs the route's own ``update_case``.
"""
import asyncio
import uuid

import pytest
from tests.fixtures.http import auth_headers as _hdr


async def _run_tool(tool, tool_input: dict, user_id: str, org_id: str):
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User

    async with async_session_maker() as db:
        user = await db.get(User, str(user_id))
        organization = await db.get(Organization, str(org_id))
        ctx = {"db": db, "user": user, "organization": organization, "report": None}
        return [evt async for evt in tool.run_stream(tool_input, ctx)]


def _out(events):
    errs = [e for e in events if e.type == "tool.error"]
    assert not errs, f"tool errored: {[e.payload for e in errs]}"
    ends = [e for e in events if e.type == "tool.end"]
    assert ends, f"no tool.end in {[e.type for e in events]}"
    return ends[-1].payload["output"]


def _tool(name):
    from app.ai.tools.implementations.edit_eval import EditEvalTool
    from app.ai.tools.implementations.list_eval_suites import ListEvalSuitesTool
    from app.ai.tools.implementations.move_evals import MoveEvalsTool

    return {"list": ListEvalSuitesTool, "move": MoveEvalsTool, "edit": EditEvalTool}[name]()


def _call(name, tool_input, who, w):
    return asyncio.run(_run_tool(_tool(name), tool_input, w[who]["user_id"], w["org_id"]))


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource):
    admin = bootstrap_admin("suiteadmin")
    org_id = admin["org_id"]
    h = _hdr(admin["token"], org_id)
    ds_a = sqlite_data_source(name=f"m_a_{uuid.uuid4().hex[:4]}", user_token=admin["token"], org_id=org_id)
    ds_b = sqlite_data_source(name=f"m_b_{uuid.uuid4().hex[:4]}", user_token=admin["token"], org_id=org_id)
    mgr_a = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    grant_resource(
        resource_type="data_source", resource_id=ds_a["id"],
        principal_type="user", principal_id=mgr_a["user_id"],
        permissions=["manage_evals"], user_token=admin["token"], org_id=org_id,
    )

    def suite(name, data_source_id=None):
        body = {"name": name}
        if data_source_id:
            body["data_source_id"] = data_source_id
        r = test_client.post("/api/tests/suites", json=body, headers=h)
        assert r.status_code == 200, r.text
        return r.json()["id"]

    source = suite(f"src_{uuid.uuid4().hex[:6]}")

    def case(ds_ids, suite_id=source):
        r = test_client.post(
            f"/api/tests/suites/{suite_id}/cases",
            json={"name": f"c_{uuid.uuid4().hex[:6]}", "prompt_json": {"content": "q"},
                  "expectations_json": {"rules": []}, "data_source_ids_json": ds_ids},
            headers=h,
        )
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def suite_of(case_id):
        r = test_client.get(f"/api/tests/cases/{case_id}", headers=h)
        assert r.status_code == 200, r.text
        return r.json()["suite_id"]

    return {
        "org_id": org_id, "admin": admin, "mgr_a": mgr_a, "headers": h,
        "ds_a": ds_a, "ds_b": ds_b, "source": source,
        "suite": suite, "case": case, "suite_of": suite_of,
    }


@pytest.mark.e2e
def test_list_eval_suites_shows_empty_suites_and_counts_only_visible_cases(world):
    w = world
    empty_name = f"Empty {uuid.uuid4().hex[:6]}"
    empty = w["suite"](empty_name)
    mine, theirs = w["case"]([w["ds_a"]["id"]]), w["case"]([w["ds_b"]["id"]])

    items = {i["id"]: i for i in _out(_call("list", {}, "admin", w))["items"]}
    assert empty in items and items[empty]["case_count"] == 0
    assert items[w["source"]]["case_count"] == 2

    # A per-agent manager sees the shelves, but counts only what they may see.
    mgr_items = {i["id"]: i for i in _out(_call("list", {}, "mgr_a", w))["items"]}
    assert mgr_items[w["source"]]["case_count"] == 1
    assert {mine, theirs}  # both exist; only one is counted for mgr_a

    found = _out(_call("list", {"query": empty_name.split()[1]}, "admin", w))["items"]
    assert [i["id"] for i in found] == [empty]


@pytest.mark.e2e
def test_move_evals_moves_several_cases_by_suite_name(world):
    w = world
    name = f"Revenue {uuid.uuid4().hex[:6]}"
    target = w["suite"](name)
    cases = [w["case"]([w["ds_a"]["id"]]) for _ in range(3)]

    out = _out(_call("move", {"case_ids": cases, "suite_name": name.upper()}, "admin", w))
    assert out["success"] and out["suite_id"] == target
    assert sorted(out["moved"]) == sorted(cases) and not out["rejected"]
    # The move is real: the HTTP API now reports the new suite for each case.
    assert all(w["suite_of"](c) == target for c in cases)

    again = _out(_call("move", {"case_ids": cases, "suite_id": target}, "admin", w))
    assert again["success"] and not again["moved"] and sorted(again["unchanged"]) == sorted(cases)


@pytest.mark.e2e
def test_move_evals_refuses_per_case_for_a_per_agent_manager(world):
    w = world
    target = w["suite"](f"dst_{uuid.uuid4().hex[:6]}", data_source_id=w["ds_a"]["id"])
    mine, theirs, glob = w["case"]([w["ds_a"]["id"]]), w["case"]([w["ds_b"]["id"]]), w["case"]([])

    out = _out(_call("move", {"case_ids": [mine, theirs, glob], "suite_id": target}, "mgr_a", w))
    assert out["moved"] == [mine]
    assert {r["case_id"]: r["reason"] for r in out["rejected"]} == {
        theirs: "permission_denied", glob: "permission_denied",
    }
    assert w["suite_of"](mine) == target
    assert w["suite_of"](theirs) == w["source"] and w["suite_of"](glob) == w["source"]


@pytest.mark.e2e
def test_move_evals_creates_a_missing_suite_only_with_authority(world):
    w = world
    mine = w["case"]([w["ds_a"]["id"]])
    name = f"Churn {uuid.uuid4().hex[:6]}"

    missing = _out(_call("move", {"case_ids": [mine], "suite_name": name}, "mgr_a", w))
    assert not missing["success"] and missing["rejected_reason"] == "suite_not_found"
    assert w["suite_of"](mine) == w["source"]

    made = _out(_call("move", {"case_ids": [mine], "suite_name": name, "create_if_missing": True}, "mgr_a", w))
    assert made["success"] and made["created_suite"] and made["moved"] == [mine]
    suite = [s for s in _out(_call("list", {"query": name}, "admin", w))["items"] if s["id"] == made["suite_id"]]
    assert suite and suite[0]["home_agent_id"] == w["ds_a"]["id"], "homed on the cases' one agent"

    # An org-wide case would need an org-wide suite: org-level authority only.
    glob = w["case"]([])
    denied = _out(_call(
        "move", {"case_ids": [glob], "suite_name": f"G {uuid.uuid4().hex[:6]}", "create_if_missing": True},
        "mgr_a", w,
    ))
    assert not denied["success"] and denied["rejected_reason"] == "permission_denied"


@pytest.mark.e2e
def test_move_evals_rejects_an_ambiguous_suite_name_with_candidates(world):
    w = world
    name = f"Dup {uuid.uuid4().hex[:6]}"
    ids = {w["suite"](name), w["suite"](name)}
    c = w["case"]([w["ds_a"]["id"]])

    out = _out(_call("move", {"case_ids": [c], "suite_name": name}, "admin", w))
    assert not out["success"] and out["rejected_reason"] == "ambiguous_suite_name"
    assert {cand["id"] for cand in out["candidates"]} == ids
    assert w["suite_of"](c) == w["source"]


@pytest.mark.e2e
@pytest.mark.parametrize("tool", ["edit", "move"])
def test_chat_moves_refuse_folder_suites_like_the_api(test_client, world, tool):
    """The route answers 409 for a move into a project folder's suite; chat
    used to perform it (edit_eval wrote suite_id directly)."""
    w = world
    folder = test_client.post("/api/folders", headers=w["headers"], json={"name": f"F {uuid.uuid4().hex[:4]}"})
    assert folder.is_success, folder.text
    fsuite = test_client.post(
        f"/api/folders/{folder.json()['id']}/knowledge/evals", headers=w["headers"], json={"name": "Routing"},
    )
    assert fsuite.is_success, fsuite.text
    folder_suite = fsuite.json()["id"]
    c = w["case"]([w["ds_a"]["id"]])

    api = test_client.patch(f"/api/tests/cases/{c}", headers=w["headers"], json={"suite_id": folder_suite})
    assert api.status_code == 409, api.text

    if tool == "edit":
        out = _out(_call("edit", {"case_id": c, "suite_id": folder_suite, "name": "renamed"}, "admin", w))
    else:
        out = _out(_call("move", {"case_ids": [c], "suite_id": folder_suite}, "admin", w))
    assert out["success"] is False
    assert w["suite_of"](c) == w["source"], "the case must stay where it was"
    case = test_client.get(f"/api/tests/cases/{c}", headers=w["headers"]).json()
    assert case["name"] != "renamed", "a refused move must not apply the other edits"


@pytest.mark.e2e
def test_the_folder_route_refuses_a_move_instead_of_answering_as_if_it_moved(test_client, world):
    """PATCH on a folder's case with another suite_id answered 200 and left the
    case where it was. A refusal has to look like one."""
    w = world
    folder = test_client.post("/api/folders", headers=w["headers"], json={"name": f"F {uuid.uuid4().hex[:4]}"}).json()["id"]
    suites = [test_client.post(f"/api/folders/{folder}/knowledge/evals", headers=w["headers"], json={"name": n}).json()["id"]
              for n in ("Routing", "Move Test")]
    case = test_client.post(
        f"/api/folders/{folder}/knowledge/evals/{suites[0]}/cases", headers=w["headers"],
        json={"name": "route", "prompt_json": {"content": "q"}, "expectations_json": {"rules": []}},
    ).json()["id"]
    url = f"/api/folders/{folder}/knowledge/evals/{suites[0]}/cases/{case}"

    moved = test_client.patch(url, headers=w["headers"], json={"suite_id": suites[1], "name": "renamed"})
    assert moved.status_code == 409, moved.text
    assert w["suite_of"](case) == suites[0]
    stored = test_client.get(f"/api/tests/cases/{case}", headers=w["headers"]).json()
    assert stored["name"] == "route", "a refused move must not apply the other edits"
    # Naming its own suite, or none, is an ordinary edit.
    same = test_client.patch(url, headers=w["headers"], json={"suite_id": suites[0], "name": "renamed"})
    assert same.status_code == 200, same.text


@pytest.mark.e2e
def test_edit_eval_still_moves_a_case_between_ordinary_suites(world):
    w = world
    target = w["suite"](f"ok_{uuid.uuid4().hex[:6]}")
    c = w["case"]([w["ds_a"]["id"]])
    out = _out(_call("edit", {"case_id": c, "suite_id": target, "tags": ["x"]}, "admin", w))
    assert out["success"] and set(out["changed_fields"]) == {"suite", "tags"}
    assert w["suite_of"](c) == target
