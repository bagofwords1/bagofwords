"""Whoever built a dashboard keeps opening, editing and publishing it after they
stop managing an agent whose run history was once read in its conversation.
Everyone else, and any new read of that history, still needs the agent."""
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

pytestmark = pytest.mark.e2e

CONV = "conv_one_dash"
RUNS_CODE = '''def generate_df(ds_clients, excel_files):
    return ds_clients["bow"].execute_query({"dataset": "runs", "group_by": ["status"],
                                            "metrics": [{"op": "count", "name": "runs"}]})
'''


@pytest.fixture
def lost(corpus, corpus_rows, test_client, sqlite_data_source, seed_agent_executions, rollup_agent_executions):
    """build(history_first): the owner publishes a sales dashboard and reads
    another agent's run history in its conversation (in either order), then
    stops managing that agent. They keep managing the dashboard's own agent."""
    cast, org = corpus.cast, corpus.cast.org_id
    admin, me = as_(corpus, "admin"), as_(corpus, "owner")
    report = corpus.reports[CONV]

    def ok(method, path, headers, body=None):
        r = test_client.request(method, f"/api/{path}", json=body, headers=headers)
        assert r.status_code in (200, 201, 204), (method, path, r.status_code, r.text)
        return r.json() if r.content else None

    def manage(agent, person="owner"):
        return ok("POST", f"organizations/{org}/resource-grants", admin, {
            "resource_type": "data_source", "resource_id": agent, "principal_type": "user",
            "principal_id": cast.id(person), "permissions": ["manage"]})["id"]

    def build(history_first):
        agent = sqlite_data_source(name="Support agent", user_token=cast.people["admin"].token, org_id=org)["id"]
        manage(cast.data_sources["chinook"])
        grant = manage(agent)
        source = ok("POST", "reports", admin, {"title": "support history", "data_sources": [agent]})["id"]
        seed_agent_executions(org, source, [dict(
            user_id=cast.id("admin"), prompt="hello", status="completed", tools=[], exposed=[agent], used=[agent],
            created_at=datetime.utcnow() - timedelta(days=1))])
        rollup_agent_executions()
        dashboard = own(corpus_rows, corpus, f"{CONV}/dash")
        if not history_first:
            publish(dashboard)
        ok("PUT", f"reports/{report}", me, {"mode": "training"})
        query = ok("POST", "queries", me, {"title": "usage", "report_id": report})["id"]
        run = ok("POST", f"queries/{query}/run", me, {"code": RUNS_CODE})
        assert not run.get("error"), run
        if history_first:
            publish(dashboard)
        with corpus_rows.engine.connect() as conn:
            marker = conn.execute(text("SELECT bow_source_access FROM reports WHERE id = :r"), {"r": report}).scalar()
        marker = json.loads(marker) if isinstance(marker, str) else marker
        assert marker["scope_ids"] == [agent]  # the state under test: only the other agent is asked for
        ok("DELETE", f"organizations/{org}/resource-grants/{grant}", admin)
        return dict(report=report, dashboard=dashboard, query=query, agent=agent, manage=manage, ok=ok)
    return build


def _gets(w):
    r, d = w["report"], w["dashboard"]
    return (f"reports/{r}", f"reports/{r}/completions", f"queries/{w['query']}", f"d/{d}", f"d/{d}/draft",
            f"d/{d}/queries", f"artifacts/report/{r}", f"artifacts/{d}/publish", f"artifacts/{d}/settings")


@pytest.mark.parametrize("history_first", [False, True])
def test_the_author_opens_edits_and_publishes(lost, corpus, corpus_rows, test_client, history_first):
    w, me = lost(history_first), as_(corpus, "owner")
    edit = test_client.post(f"/api/artifacts/{w['dashboard']}/edit", headers=me)
    assert edit.status_code == 200, edit.text
    assert edit.json()["report_id"] == w["report"] and edit.json()["created"] is False
    for path in _gets(w):
        r = test_client.get(f"/api/{path}", headers=me)
        assert r.status_code == 200, (path, r.status_code, r.text[:300])
    # The rows they had read are still in front of them, and every chart is listed.
    listed = test_client.get("/api/queries", params={"report_id": w["report"]}, headers=me).json()
    mine = next(q for q in listed if q["id"] == w["query"])
    assert mine["default_step"]["data"]["rows"] and not mine["default_step"].get("snapshot_withheld")
    renamed = test_client.put(f"/api/reports/{w['report']}", headers=me, json={"title": "Sales, edited"})
    assert renamed.status_code == 200, renamed.text
    published = test_client.post(f"/api/artifacts/{w['dashboard']}/publish", headers=me)
    assert published.status_code == 202, published.text
    listed = test_client.get("/api/artifacts", headers=me)
    assert listed.status_code == 200 and w["dashboard"] in listed.text


@pytest.mark.parametrize("history_first", [False, True])
def test_the_author_reads_no_new_history_of_the_agent(lost, corpus, test_client, history_first):
    w, me = lost(history_first), as_(corpus, "owner")
    before = test_client.get(f"/api/queries/{w['query']}", headers=me).json()["default_step"]["data"]["rows"]
    assert sum(r["runs"] for r in before) > 0
    run = test_client.post(f"/api/queries/{w['query']}/run", headers=me, json={"code": RUNS_CODE})
    assert run.status_code == 200, run.text
    # Only the agent they lost has runs: read with today's scope, there are none.
    after = test_client.get(f"/api/queries/{w['query']}", headers=me).json()["default_step"]["data"].get("rows") or []
    assert sum(r["runs"] for r in after) == 0


@pytest.mark.parametrize("person", ["member", "proj_viewer", "anonymous"])
def test_nobody_else_gains_the_conversation(lost, corpus, test_client, person):
    w, them = lost(False), as_(corpus, person)
    assert share(test_client, corpus, w["dashboard"], "internal").status_code == 200
    for path in (f"reports/{w['report']}", f"reports/{w['report']}/completions", f"queries/{w['query']}",
                 f"d/{w['dashboard']}/draft"):
        assert test_client.get(f"/api/{path}", headers=them).status_code in (401, 403, 404), path
    assert test_client.post(f"/api/artifacts/{w['dashboard']}/edit", headers=them).status_code in (401, 403)


def test_a_former_member_gets_nothing(lost, corpus, test_client):
    w, me = lost(False), as_(corpus, "owner")
    w["ok"]("DELETE", f"organizations/{corpus.cast.org_id}/members/{corpus.cast.people['owner'].membership_id}",
            as_(corpus, "admin"))
    for path in (f"reports/{w['report']}", f"reports/{w['report']}/completions", f"d/{w['dashboard']}/draft"):
        assert test_client.get(f"/api/{path}", headers=me).status_code in (401, 403, 404), path
