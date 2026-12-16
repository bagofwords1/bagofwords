"""Saved queries and conversations stay visible to the people who should see them
when a conversation has also read monitoring data (the built-in BOW source).

The org below mirrors a real deployment shape with synthetic names only:
folders nested four deep, agents at different depths, one agent outside the
tree, and people reaching agents through folder grants, group grants and
direct grants:

    Root/                      Lead: Manager (user share)
      Region A/
        Team 1/                Team managers group: Manager; Analysts group: Viewer
          Agent Alpha          Alpha analyst: direct "query" grant
          Agent Beta
      Region B/
        Team 2/
          Squad X/             Squad analyst: Viewer (user share)
            Agent Gamma
    Agent Outside              (no folder; nobody but the admin manages it)

Every test drives the real HTTP API as each person. Agent runs (monitoring
history) can only come from a live agent turn, so they are seeded with the
shared seed_agent_executions fixture, as the rest of the RBAC suite does.

Issue numbers refer to docs/feedback-loops/2026-12-02-saved-query-monitoring-lineage.md.
"""
import asyncio
import os
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.e2e.rbac.test_diagnosis_explorer_scope import NOW

pytestmark = pytest.mark.e2e

BOW_CODE = '''def generate_df(ds_clients, excel_files):
    return ds_clients["bow"].execute_query({"dataset": "runs", "group_by": ["status"],
                                            "metrics": [{"op": "count", "name": "runs"}]})
'''


def _agent_code(key, sql="select 1 as one, 2 as two"):
    return f'''def generate_df(ds_clients, excel_files):
    return ds_clients["{key}"].execute_query("{sql}")
'''


def _in_db(callback):
    """Run an async callback on a session of the test database (service-level
    checks that have no HTTP surface, and the few seeded states no API can
    produce)."""
    async def run():
        url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace(
            "postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                return await callback(db)
        finally:
            await engine.dispose()
    return asyncio.run(run())


@pytest.fixture
def org(test_client, enterprise_license, bootstrap_admin, invite_user_to_org, create_group,
        add_user_to_group, sqlite_data_source, grant_resource, seed_agent_executions,
        rollup_agent_executions):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]

    def call(actor, method, path, body=None, params=None):
        return test_client.request(method, "/api/" + path, json=body, params=params, headers={
            "Authorization": "Bearer " + actor["token"], "X-Organization-Id": str(org_id)})

    def ok(actor, method, path, body=None, status=200, params=None):
        response = call(actor, method, path, body, params)
        assert response.status_code == status, (method, path, response.text)
        return response.json()

    def folder(name, parent=None):
        return ok(admin, "POST", "folders", {"name": name, **({"parent_id": parent} if parent else {})})["id"]

    def place(agent, parent):
        ok(admin, "PUT", f"folders/items/agent/{agent['id']}/placement", {"parent_id": parent})

    def share(folder_id, kind, principal, role):
        ok(admin, "PUT", f"folders/{folder_id}/share", {"principal_type": kind, "principal_id": principal, "role": role})

    def group(name, *members):
        created = create_group(name=name, user_token=admin["token"], org_id=org_id)
        assert created.status_code == 200, created.text
        for m in members:
            added = add_user_to_group(group_id=created.json()["id"], user_id=m["user_id"],
                                      user_token=admin["token"], org_id=org_id)
            assert added.status_code in (200, 201), added.text
        return created.json()["id"]

    root = folder("Root")
    region_a = folder("Region A", root)
    team_1 = folder("Team 1", region_a)
    region_b = folder("Region B", root)
    team_2 = folder("Team 2", region_b)
    squad_x = folder("Squad X", team_2)

    agents = {}
    for name, parent in (("alpha", team_1), ("beta", team_1), ("gamma", squad_x), ("outside", None)):
        agents[name] = sqlite_data_source(name=f"Agent {name.title()}", user_token=admin["token"], org_id=org_id)
        if parent:
            place(agents[name], parent)

    people = {k: invite_user_to_org(org_id=org_id, admin_token=admin["token"]) for k in (
        "lead", "team_manager", "analyst", "alpha_analyst", "squad_analyst", "outsider")}
    share(root, "user", people["lead"]["user_id"], "Manager")
    share(team_1, "group", group("Team 1 managers", people["team_manager"]), "Manager")
    analysts = group("Analysts", people["analyst"])
    share(team_1, "group", analysts, "Viewer")
    share(squad_x, "user", people["squad_analyst"]["user_id"], "Viewer")
    granted = grant_resource(resource_type="data_source", resource_id=agents["alpha"]["id"], principal_type="user",
                             principal_id=people["alpha_analyst"]["user_id"], permissions=["query"],
                             user_token=admin["token"], org_id=org_id)
    assert granted.status_code in (200, 201), granted.text

    keys = {}
    for name, agent in agents.items():
        ds = ok(admin, "GET", f"data_sources/{agent['id']}")
        keys[name] = f"{ds['name']}:{ds['connections'][0]['name']}"

    # Monitoring history: an admin conversation on Agent Alpha, in Team 1.
    source = ok(admin, "POST", "reports", {"title": "Alpha history", "data_sources": [agents["alpha"]["id"]]})["id"]
    seed_agent_executions(org_id, source, [
        dict(user_id=admin["user_id"], prompt="alpha history", created_at=NOW - timedelta(days=1),
             status="completed", exposed=[agents["alpha"]["id"]], used=[agents["alpha"]["id"]], tools=[]),
    ])
    rollup_agent_executions()

    world = dict(admin=admin, org_id=org_id, call=call, ok=ok, agents=agents, keys=keys, source=source,
                 folders=dict(root=root, region_a=region_a, team_1=team_1, team_2=team_2, squad_x=squad_x),
                 analysts_group=analysts, seed=seed_agent_executions, rollup=rollup_agent_executions, **people)
    return world


def _step(w, actor, report_id, code):
    """A successful step on `report_id`, created by running `code` through the
    query API as `actor`."""
    query = w["ok"](actor, "POST", "queries", {"title": "q", "report_id": report_id})
    run = w["ok"](actor, "POST", f"queries/{query['id']}/run", {"code": code})
    assert not run.get("error"), run
    return w["ok"](actor, "GET", f"queries/{query['id']}")["default_step"]["id"]


def _training_report(w, actor, *, data_sources=()):
    """A training conversation in which `actor` read monitoring data: the
    conversation carries a monitoring marker from here on."""
    report = w["ok"](actor, "POST", "reports", {"title": "Weekly review", "mode": "training",
                                                "data_sources": list(data_sources)})["id"]
    w["ok"](actor, "PUT", f"reports/{report}", {"mode": "training"})
    _step(w, actor, report, BOW_CODE)
    return report


def _ids(rows):
    if isinstance(rows, dict):
        rows = rows.get("reports") or rows.get("items") or []
    return {r["id"] for r in rows}


def _my_reports(w, actor):
    return _ids(w["ok"](actor, "GET", "reports", params={"filter": "my", "view": "minimal", "limit": 100}))


def _entities_on(w, actor, agent):
    return _ids(w["ok"](actor, "GET", "entities", params={"data_source_ids": w["agents"][agent]["id"]}))


def _rows(entity_json):
    return (entity_json.get("data") or {}).get("rows") or []


def _save_alpha_query_from_training_conversation(w, *, link=True):
    """The reported flow: a manager of the whole tree reads run history in a
    conversation, then queries an ordinary agent in the same conversation and
    saves that query, published. `link`: name the agent explicitly (as the
    save dialog does) rather than leave it to inference (#11)."""
    report = _training_report(w, w["lead"], data_sources=[w["agents"]["alpha"]["id"], w["agents"]["beta"]["id"]])
    step = _step(w, w["lead"], report, _agent_code(w["keys"]["alpha"]))
    body = {"title": "Alpha totals", "publish": True}
    if link:
        body["data_source_ids"] = [w["agents"]["alpha"]["id"]]
    entity = w["ok"](w["lead"], "POST", f"entities/from_step/{step}", body)
    return report, entity


# ── #2 #3 #6 #7 #11: a saved query is never hidden by its conversation's marker ──

def test_saved_query_links_to_the_agent_its_code_queries(org):
    """#11: a conversation with two agents attached used to link the query to
    both, hiding it from readers of only the one it reads."""
    w = org
    _report, entity = _save_alpha_query_from_training_conversation(w, link=False)
    assert {d["id"] for d in entity["data_sources"]} == {w["agents"]["alpha"]["id"]}
    assert entity["id"] in _entities_on(w, w["alpha_analyst"], "alpha")


def _suggested_agents(w, actor, step, status=200):
    """What the Save Query dialog starts from for `step`."""
    return w["ok"](actor, "GET", f"entities/from_step/{step}/data_sources", status=status)


def test_the_save_dialog_starts_from_the_agents_the_save_will_link(org):
    """The Save Query dialog used to start from the conversation's agents: all
    of them in a conversation with several (and the save then linked them all,
    #11 again), none in an Auto conversation (and the save still linked the
    queried agent). It now starts from the agents the save links."""
    w = org
    alpha, beta = w["agents"]["alpha"]["id"], w["agents"]["beta"]["id"]

    # A conversation with Agent Alpha and Agent Beta attached; the query reads Alpha.
    both = w["ok"](w["lead"], "POST", "reports", {"title": "Two agents", "data_sources": [alpha, beta]})["id"]
    step = _step(w, w["lead"], both, _agent_code(w["keys"]["alpha"]))
    assert _suggested_agents(w, w["lead"], step) == {"data_source_ids": [alpha]}
    # Saving what the dialog shows links Alpha alone.
    saved = w["ok"](w["lead"], "POST", f"entities/from_step/{step}",
                    {"title": "Alpha totals", "publish": True, "data_source_ids": [alpha]})
    assert {d["id"] for d in saved["data_sources"]} == {alpha}

    # An Auto conversation (no agent attached): the dialog names the queried agent,
    # the one an empty save links.
    auto = w["ok"](w["lead"], "POST", "reports", {"title": "Auto", "data_sources": []})["id"]
    auto_step = _step(w, w["lead"], auto, _agent_code(w["keys"]["alpha"]))
    assert _suggested_agents(w, w["lead"], auto_step) == {"data_source_ids": [alpha]}
    empty_save = w["ok"](w["lead"], "POST", f"entities/from_step/{auto_step}",
                         {"title": "Alpha auto", "publish": True, "data_source_ids": []})
    assert {d["id"] for d in empty_save["data_sources"]} == {alpha}

    # Code that reaches its clients another way: the conversation's agents, as before.
    loop = _step(w, w["lead"], both, """def generate_df(ds_clients, excel_files):
    import pandas as pd
    return pd.DataFrame([{"agents": len(ds_clients)}])
""")
    assert sorted(_suggested_agents(w, w["lead"], loop)["data_source_ids"]) == sorted([alpha, beta])

    # Not widened: someone who cannot open the conversation learns nothing about its step.
    assert w["call"](w["squad_analyst"], "GET", f"entities/from_step/{step}/data_sources").status_code == 404


def test_query_saved_in_a_monitoring_conversation_is_visible_to_every_reader_of_its_agent(org):
    w = org
    _report, entity = _save_alpha_query_from_training_conversation(w)
    assert entity["status"] == "published"

    # #2 #6: "can query" readers of Agent Alpha - by folder group grant and by
    # direct grant - see it, open it and run it; none of them can read monitoring data.
    for reader in ("analyst", "alpha_analyst", "lead", "team_manager"):
        assert entity["id"] in _entities_on(w, w[reader], "alpha"), reader
        opened = w["ok"](w[reader], "GET", f"entities/{entity['id']}")
        assert _rows(opened), (reader, opened)
        ran = w["ok"](w[reader], "POST", f"entities/{entity['id']}/run", {})
        assert _rows(ran) == [{"one": 1, "two": 2}], (reader, ran)

    # Not widened: a reader of another branch of the tree and a plain member do not see it.
    for stranger in ("squad_analyst", "outsider"):
        assert entity["id"] not in _ids(w["ok"](w[stranger], "GET", "entities")), stranger
        assert w["call"](w[stranger], "GET", f"entities/{entity['id']}").status_code == 404, stranger


def test_listing_saved_queries_into_a_conversation_does_not_mark_it(org):
    """#3: loading a saved query's title and code into a new conversation's
    context reads no monitoring data, so the conversation stays shareable."""
    w = org
    _report, entity = _save_alpha_query_from_training_conversation(w)
    fresh = w["ok"](w["analyst"], "POST", "reports", {"title": "Ad hoc", "data_sources": [w["agents"]["alpha"]["id"]]})

    async def build(db):
        from app.ai.context.builders.entity_context_builder import EntityContextBuilder
        from app.models.organization import Organization
        from app.models.report import Report
        from app.models.user import User
        report = await db.get(Report, fresh["id"])
        builder = EntityContextBuilder(db, await db.get(Organization, w["org_id"]), report,
                                       await db.get(User, w["analyst"]["user_id"]))
        section = await builder.build(keywords=["alpha"], data_source_ids=[w["agents"]["alpha"]["id"]])
        await db.refresh(report)
        return [i.id for i in section.items], report.bow_source_access
    items, marker = _in_db(build)
    assert entity["id"] in items
    assert marker is None
    published = w["call"](w["analyst"], "PUT", f"reports/{fresh['id']}/visibility/conversation", {"visibility": "public"})
    assert published.status_code == 200, published.text


# ── #4 #5 #9: the author always sees their own conversation ──

def test_author_keeps_their_conversation_after_a_source_conversation_changes(org):
    w = org
    report, entity = _save_alpha_query_from_training_conversation(w)
    assert report in _my_reports(w, w["lead"])

    # Later, someone else's source conversation reaches an agent the author
    # does not manage. Re-evaluating the marker against it hid the author's
    # own conversation (sidebar and opening) and their saved query.
    w["seed"](w["org_id"], w["source"], [dict(
        user_id=w["admin"]["user_id"], prompt="outside follow-up", created_at=NOW - timedelta(hours=1),
        status="completed", exposed=[w["agents"]["outside"]["id"]], used=[w["agents"]["outside"]["id"]], tools=[])])
    w["rollup"]()

    assert report in _my_reports(w, w["lead"])
    assert w["call"](w["lead"], "GET", f"reports/{report}").status_code == 200
    assert entity["id"] in _entities_on(w, w["lead"], "alpha")
    # Still not anyone else's: a manager of only part of the tree may not open it.
    assert w["call"](w["team_manager"], "GET", f"reports/{report}").status_code in (403, 404)


def test_author_keeps_their_folder_conversation_after_losing_the_folder(org):
    w = org
    report = w["ok"](w["analyst"], "POST", "reports", {"agent_folder_id": w["folders"]["team_1"]})["id"]
    assert report in _my_reports(w, w["analyst"])
    # The analyst's group loses its Team 1 share.
    w["ok"](w["admin"], "PUT", f"folders/{w['folders']['team_1']}/share",
            {"principal_type": "group", "principal_id": w["analysts_group"], "role": None})
    assert report in _my_reports(w, w["analyst"])
    opened = w["call"](w["analyst"], "GET", f"reports/{report}")
    assert opened.status_code == 200, opened.text
    # Someone else still cannot.
    assert report not in _my_reports(w, w["squad_analyst"])
    assert w["call"](w["squad_analyst"], "GET", f"reports/{report}").status_code in (403, 404)


def test_author_sees_their_own_runs_in_monitoring(org):
    w = org
    mine = w["ok"](w["lead"], "POST", "reports", {"title": "Mixed", "data_sources": [w["agents"]["alpha"]["id"]]})["id"]
    [run_id] = w["seed"](w["org_id"], mine, [dict(
        user_id=w["lead"]["user_id"], prompt="mixed sources", created_at=NOW - timedelta(hours=2), status="completed",
        exposed=[w["agents"]["alpha"]["id"], w["agents"]["outside"]["id"]],
        used=[w["agents"]["outside"]["id"]], tools=[])])
    w["rollup"]()
    window = {"start": (NOW - timedelta(days=7)).isoformat() + "Z", "end": (NOW + timedelta(days=1)).isoformat() + "Z"}
    runs = w["ok"](w["lead"], "GET", "console/diagnosis/runs", params={"q": "", **window})
    assert run_id in {r["id"] for r in runs["items"]}
    # Another manager of Agent Alpha does not see the lead's run that reached Agent Outside.
    others = w["ok"](w["team_manager"], "GET", "console/diagnosis/runs", params={"q": "", **window})
    assert run_id not in {r["id"] for r in others["items"]}


# ── #1: a marker names the agents the rows came from ──

def test_marker_requires_only_the_agents_the_rows_came_from(org):
    w = org

    async def check(db):
        from app.models.organization import Organization
        from app.models.user import User
        from app.services.bow_source_access import can_read
        from app.services.bow_source_service import BowSourceService
        lead = await db.get(User, w["lead"]["user_id"])
        df = await BowSourceService().query(db, await db.get(Organization, w["org_id"]), lead, {"dataset": "runs"})
        access = dict(df.attrs["bow_source"])
        readers = {k: await can_read(db, access, await db.get(User, w[k]["user_id"]))
                   for k in ("lead", "team_manager", "analyst", "squad_analyst")}
        return access, readers
    access, readers = _in_db(check)
    assert access["report_ids"] == [w["source"]]
    assert access["scope_ids"] == [w["agents"]["alpha"]["id"]]
    # Team 1's managers manage Agent Alpha: they may read it. Readers without
    # monitoring access still may not.
    assert readers == {"lead": True, "team_manager": True, "analyst": False, "squad_analyst": False}


# ── #14: a full admin is never locked out by a marker ──

def test_full_admin_opens_marked_conversations_whose_sources_lost_knowledge(org):
    w = org
    report = _training_report(w, w["lead"])
    assert w["call"](w["admin"], "GET", f"reports/{report}").status_code == 200

    async def lose_a_revision(db):
        # The source conversation used a folder rule whose recorded revision
        # was since deleted (a knowledge item no API recreates). Seeded as the
        # folder knowledge recorder writes it.
        import uuid
        from app.models.report import folder_report_knowledge
        await db.execute(folder_report_knowledge.insert(), [
            dict(report_id=w["source"], folder_id=w["folders"]["team_1"], kind=k, item_id=str(uuid.uuid4()))
            for k in ("instructions", "revision")])
        await db.commit()
    _in_db(lose_a_revision)
    opened = w["call"](w["admin"], "GET", f"reports/{report}")
    assert opened.status_code == 200, opened.text
    # The author keeps it too; an outsider still may not open it.
    assert w["call"](w["lead"], "GET", f"reports/{report}").status_code == 200
    assert w["call"](w["outsider"], "GET", f"reports/{report}").status_code in (403, 404)


# ── trust the author, check every run: a query that reads monitoring data ──

def test_monitoring_query_shares_no_rows_and_checks_each_runner(org):
    w = org
    report = _training_report(w, w["lead"], data_sources=[w["agents"]["alpha"]["id"]])
    step = _step(w, w["lead"], report, BOW_CODE)
    entity = w["ok"](w["lead"], "POST", f"entities/from_step/{step}",
                     {"title": "Run status counts", "publish": True, "data_source_ids": [w["agents"]["alpha"]["id"]]})
    # No stored rows for anyone, the author included.
    for reader in ("lead", "analyst"):
        opened = w["ok"](w[reader], "GET", f"entities/{entity['id']}")
        assert not _rows(opened), reader
    # The author runs it with their own access.
    ran = w["ok"](w["lead"], "POST", f"entities/{entity['id']}/run", {})
    assert sum(r["runs"] for r in _rows(ran)) >= 1
    # A reader who sees the query but may not read monitoring data is refused when it runs.
    refused = w["call"](w["analyst"], "POST", f"entities/{entity['id']}/run", {})
    assert refused.status_code == 403, refused.text
    assert refused.json()["error_code"] == "entity.monitoring_run_refused", refused.text
    # Their earlier refusal left nothing cached, and running never marked anything.
    assert not _rows(w["ok"](w["analyst"], "GET", f"entities/{entity['id']}"))

    async def markers(db):
        from app.models.entity import Entity
        return (await db.get(Entity, entity["id"])).bow_source_access
    assert _in_db(markers) is None


def test_older_marked_queries_keep_working(org):
    """Backward compatibility: queries saved before this change carry a marker.
    One whose code never reads monitoring data is treated as the ordinary query
    it is; one that does keeps its stored rows for who may read them."""
    w = org
    report = _training_report(w, w["lead"], data_sources=[w["agents"]["alpha"]["id"]])
    plain = w["ok"](w["lead"], "POST", f"entities/from_step/{_step(w, w['lead'], report, _agent_code(w['keys']['alpha']))}",
                    {"title": "Alpha plain", "publish": True})
    monitoring = w["ok"](w["lead"], "POST", f"entities/from_step/{_step(w, w['lead'], report, BOW_CODE)}",
                         {"title": "Run counts", "publish": True, "data_source_ids": [w["agents"]["alpha"]["id"]]})

    async def mark_as_before(db):
        from app.models.entity import Entity
        from app.models.report import Report
        marker = (await db.get(Report, report)).bow_source_access
        assert marker
        for eid in (plain["id"], monitoring["id"]):
            entity = await db.get(Entity, eid)
            entity.bow_source_access = marker
            if eid == monitoring["id"]:
                entity.data = {"columns": [{"field": "runs"}], "rows": [{"runs": 7}]}
        await db.commit()
    _in_db(mark_as_before)

    assert {plain["id"], monitoring["id"]} <= _entities_on(w, w["analyst"], "alpha")
    assert _rows(w["ok"](w["analyst"], "GET", f"entities/{plain['id']}"))
    assert not _rows(w["ok"](w["analyst"], "GET", f"entities/{monitoring['id']}"))
    assert _rows(w["ok"](w["lead"], "GET", f"entities/{monitoring['id']}")) == [{"runs": 7}]


def _describe(w, person, entity_id, params):
    """The planner's describe_entity tool, as `person`, asking for `params`."""
    async def run(db):
        from app.ai.tools.implementations.describe_entity import DescribeEntityTool
        from app.models.organization import Organization
        from app.models.user import User
        org = await db.get(Organization, w["org_id"])
        events = [e async for e in DescribeEntityTool().run_stream(
            {"name_or_id": entity_id, "params": params},
            {"db": db, "organization": org, "user": await db.get(User, person["user_id"]),
             "settings": await org.get_settings(db)},
        )]
        return events[-1].payload["output"]
    return _in_db(run)


def test_can_query_readers_run_an_older_marked_plain_query_with_parameters(org):
    """A parameterized describe_entity of an ordinary (non-monitoring) query
    saved in a conversation that had read run history. Before the fix the
    query inherited the conversation's marker, which withheld its snapshot
    from every "can query" reader and refused their runs, with or without
    values ("Code execution failed: access.denied"). Covers rows saved before
    the fix: the marker is put back as the old code left it."""
    w = org
    alpha = w["agents"]["alpha"]["id"]
    report = _training_report(w, w["lead"], data_sources=[alpha])
    query = w["ok"](w["lead"], "POST", "queries", {"title": "Alpha by n", "report_id": report})
    code = (
        "def generate_df(ds_clients, excel_files, params):\n"
        f"    return ds_clients[\"{w['keys']['alpha']}\"].execute_query("
        "\"select :n as n, :n * 2 as twice\", params={\"n\": params.get(\"n\")})\n"
    )
    spec = {"name": "n", "type": "number", "label": "N", "default": 1, "required": False, "source": "input"}
    run = w["ok"](w["lead"], "POST", f"queries/{query['id']}/run", {"code": code, "parameters": [spec]})
    assert not run.get("error"), run
    step = w["ok"](w["lead"], "GET", f"queries/{query['id']}")["default_step"]["id"]
    entity = w["ok"](w["lead"], "POST", f"entities/from_step/{step}",
                     {"title": "Alpha by n", "publish": True, "data_source_ids": [alpha]})

    async def mark_as_before(db):
        from app.models.entity import Entity
        from app.models.report import Report
        marker = (await db.get(Report, report)).bow_source_access
        assert marker
        row = await db.get(Entity, entity["id"])
        row.bow_source_access = marker
        await db.commit()
    _in_db(mark_as_before)

    for reader in ("analyst", "alpha_analyst"):
        # Without values (before the fix the marker withheld the snapshot,
        # so this ran the code and was refused too) ...
        assert _describe(w, w[reader], entity["id"], {})["success"], reader
        # ... and with values the saved code runs for this reader.
        out = _describe(w, w[reader], entity["id"], {"n": 21})
        assert out["success"], (reader, out["errors"])
        assert [{k: int(v) for k, v in r.items()} for r in out["data_preview"]["rows"]] == [{"n": 21, "twice": 42}], (reader, out["data_preview"])
        assert out["applied_params"]["n"] == 21, reader

    # Not widened: a reader of another branch of the tree is still refused.
    out = _describe(w, w["squad_analyst"], entity["id"], {"n": 21})
    assert not out["success"] and not (out.get("data_preview") or {}).get("rows"), out


# ── #10: deleting a saved query can be undone ──

def test_deleted_queries_can_be_restored(org):
    w = org
    _report, entity = _save_alpha_query_from_training_conversation(w)
    w["ok"](w["lead"], "DELETE", f"entities/{entity['id']}")
    assert entity["id"] not in _entities_on(w, w["analyst"], "alpha")
    assert w["call"](w["analyst"], "GET", f"entities/{entity['id']}").status_code == 404
    assert entity["id"] in _ids(w["ok"](w["lead"], "GET", "entities/deleted"))
    assert entity["id"] in _ids(w["ok"](w["admin"], "GET", "entities/deleted"))
    assert entity["id"] not in _ids(w["ok"](w["analyst"], "GET", "entities/deleted"))
    # Nobody else may restore it, and they cannot tell it exists.
    assert w["call"](w["analyst"], "POST", f"entities/{entity['id']}/restore").status_code == 404
    restored = w["ok"](w["lead"], "POST", f"entities/{entity['id']}/restore")
    assert restored["status"] == "published"
    assert entity["id"] in _entities_on(w, w["analyst"], "alpha")
    assert _rows(w["ok"](w["analyst"], "POST", f"entities/{entity['id']}/run", {}))


def test_queries_deleted_with_their_agent_come_back_as_their_authors_drafts(org):
    w = org
    report = w["ok"](w["team_manager"], "POST", "reports", {"title": "Beta", "data_sources": [w["agents"]["beta"]["id"]]})["id"]
    step = _step(w, w["team_manager"], report, _agent_code(w["keys"]["beta"]))
    entity = w["ok"](w["team_manager"], "POST", f"entities/from_step/{step}", {"title": "Beta totals", "publish": True})
    w["ok"](w["admin"], "DELETE", f"data_sources/{w['agents']['beta']['id']}")
    assert entity["id"] in _ids(w["ok"](w["admin"], "GET", "entities/deleted"))
    restored = w["ok"](w["admin"], "POST", f"entities/{entity['id']}/restore")
    # Its agent is gone: an agent-less catalog row would be org-wide, so it is
    # its author's private draft again.
    assert restored["status"] == "draft" and restored["data_sources"] == []
    assert entity["id"] not in _ids(w["ok"](w["analyst"], "GET", "entities"))
    assert entity["id"] in _ids(w["ok"](w["team_manager"], "GET", "entities"))


# ── #12 #13a: "published" means published for every reader ──

def test_publishing_a_suggestion_puts_it_in_the_catalog(org):
    w = org
    report = w["ok"](w["analyst"], "POST", "reports", {"title": "Mine", "data_sources": [w["agents"]["alpha"]["id"]]})["id"]
    step = _step(w, w["analyst"], report, _agent_code(w["keys"]["alpha"]))
    suggestion = w["ok"](w["analyst"], "POST", f"entities/from_step/{step}", {"title": "Alpha suggestion"})
    assert (suggestion["status"], suggestion["global_status"]) == ("draft", "suggested")
    assert suggestion["id"] not in _entities_on(w, w["alpha_analyst"], "alpha")

    # A manager of the agent (not an org admin) may not approve it by editing its status.
    denied = w["call"](w["team_manager"], "PUT", f"entities/{suggestion['id']}", {"status": "published"})
    assert denied.status_code == 403, denied.text

    # An admin who publishes it from the editor publishes it for everyone.
    edited = w["ok"](w["admin"], "PUT", f"entities/{suggestion['id']}", {"title": "Alpha totals (approved)", "status": "draft"})
    assert edited["global_status"] == "suggested"
    published = w["ok"](w["admin"], "PUT", f"entities/{suggestion['id']}", {"status": "published"})
    assert (published["status"], published["private_status"], published["global_status"]) == ("published", None, "approved")
    assert suggestion["id"] in _entities_on(w, w["alpha_analyst"], "alpha")

    async def planner_sees(db):
        from app.ai.context.builders.entity_context_builder import EntityContextBuilder
        from app.models.organization import Organization
        from app.models.user import User
        builder = EntityContextBuilder(db, await db.get(Organization, w["org_id"]), None,
                                       await db.get(User, w["alpha_analyst"]["user_id"]))
        return {str(e.id) for e in await builder.load_entities(
            keywords=[], data_source_ids=[w["agents"]["alpha"]["id"]])}
    assert suggestion["id"] in _in_db(planner_sees)


def test_planner_offers_exactly_the_catalog_the_list_shows(org):
    """#13a: a row left published-but-private by the old editor (the state the
    entpub01 migration repairs only where a reviewer is recorded) is not handed
    to other readers' planners, matching the /agents list."""
    w = org
    report = w["ok"](w["analyst"], "POST", "reports", {"title": "Mine", "data_sources": [w["agents"]["alpha"]["id"]]})["id"]
    step = _step(w, w["analyst"], report, _agent_code(w["keys"]["alpha"]))
    row = w["ok"](w["analyst"], "POST", f"entities/from_step/{step}", {"title": "Half published"})

    async def leave_half_published(db):
        from app.models.entity import Entity
        entity = await db.get(Entity, row["id"])
        entity.status = "published"
        await db.commit()
    _in_db(leave_half_published)

    def planner_sees(person):
        async def run(db):
            from app.ai.context.builders.entity_context_builder import EntityContextBuilder
            from app.models.organization import Organization
            from app.models.user import User
            builder = EntityContextBuilder(db, await db.get(Organization, w["org_id"]), None,
                                           await db.get(User, person["user_id"]))
            return {str(e.id) for e in await builder.load_entities(
                keywords=[], data_source_ids=[w["agents"]["alpha"]["id"]])}
        return _in_db(run)

    def described_over_mcp(person):
        async def run(db):
            from app.ai.tools.mcp.entities import DescribeEntityMCPTool
            from app.models.organization import Organization
            return await DescribeEntityMCPTool()._find(
                db, await db.get(Organization, w["org_id"]), row["id"],
                type("Viewer", (), {"id": person["user_id"]})())
        return _in_db(run) is not None

    # Another reader: neither the list, the planner nor describe offers it.
    assert row["id"] not in _entities_on(w, w["alpha_analyst"], "alpha")
    assert row["id"] not in planner_sees(w["alpha_analyst"])
    assert not described_over_mcp(w["alpha_analyst"])
    # Its author: all three still do.
    assert row["id"] in _entities_on(w, w["analyst"], "alpha")
    assert row["id"] in planner_sees(w["analyst"])
    assert described_over_mcp(w["analyst"])


# ── Backward compatibility: rows written before the fix ──

def _run_data_migration(revision):
    """Run one data migration's upgrade() on the test database, as alembic
    would, over rows the old code wrote after the schema was already at head."""
    import glob
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine

    versions = os.path.join(os.path.dirname(__file__), "..", "..", "..", "alembic", "versions")
    [path] = glob.glob(os.path.join(versions, f"{revision}_*.py"))
    spec = importlib.util.spec_from_file_location(f"migration_{revision}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    try:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
    finally:
        engine.dispose()


def test_older_rows_are_repaired_by_the_migrations(org):
    """#11 and #12 for rows saved before the fix: a query linked to every agent
    of its conversation, and a suggestion published by status alone."""
    w = org
    alpha, beta = w["agents"]["alpha"]["id"], w["agents"]["beta"]["id"]
    report = w["ok"](w["lead"], "POST", "reports", {"title": "Two agents", "data_sources": [alpha, beta]})["id"]
    step = _step(w, w["lead"], report, _agent_code(w["keys"]["alpha"]))
    # The old save linked every agent of the conversation.
    both = w["ok"](w["lead"], "POST", f"entities/from_step/{step}",
                   {"title": "Linked to both", "publish": True, "data_source_ids": [alpha, beta]})["id"]

    mine = w["ok"](w["analyst"], "POST", "reports", {"title": "Mine", "data_sources": [alpha]})["id"]
    suggestion = w["ok"](w["analyst"], "POST", f"entities/from_step/{_step(w, w['analyst'], mine, _agent_code(w['keys']['alpha']))}",
                         {"title": "Old suggestion"})["id"]

    async def published_by_status_alone(db):
        # The old editor's write; no API produces it any more.
        from app.models.entity import Entity
        entity = await db.get(Entity, suggestion)
        entity.status, entity.reviewed_by_user_id = "published", w["admin"]["user_id"]
        await db.commit()
    _in_db(published_by_status_alone)

    seen = _entities_on(w, w["alpha_analyst"], "alpha")
    assert both not in seen and suggestion not in seen

    _run_data_migration("entpub01")
    _run_data_migration("entlink01")

    seen = _entities_on(w, w["alpha_analyst"], "alpha")
    assert both in seen and suggestion in seen
    # Nothing was linked that the code does not query.
    assert both not in _entities_on(w, w["admin"], "beta")
    # Someone without Agent Alpha still does not see either.
    assert not {both, suggestion} & set(_entities_on(w, w["squad_analyst"], "alpha"))
