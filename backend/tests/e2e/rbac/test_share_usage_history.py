"""Sharing a dashboard that shows an agent's usage with people who do not
manage the agent: they see the published usage, never what was asked or
answered, whatever row-level security the agent has."""
import asyncio
from datetime import datetime, timedelta

import pytest

from app.dependencies import async_session_maker
from tests.fixtures.http import auth_headers

pytestmark = pytest.mark.e2e

SECRET = "what is the Acme deal worth"


def bow(request: str) -> str:
    return f'def generate_df(ds_clients, excel_files):\n    return ds_clients["bow"].execute_query({request})\n'


USAGE = bow('{"dataset":"runs","group_by":["user_name"],"metrics":[{"op":"count","name":"runs"}]}')
PROMPTS = bow('{"dataset":"runs","columns":["user_name","prompt"]}')
DASHBOARDS = bow('{"dataset":"artifacts","columns":["title","owner_email"]}')  # organization admins only
# The prompt leaves the source here too, whatever the chart then calls it.
RENAMED = ('def generate_df(ds_clients, excel_files):\n'
           '    df = ds_clients["bow"].execute_query({"dataset":"runs","columns":["prompt"]})\n'
           '    return df.rename(columns={"prompt": "user_name"})\n')
ORDINARY = 'def generate_df(ds_clients, excel_files):\n    import pandas as pd\n    return pd.DataFrame({"n": [1, 2]})\n'


@pytest.fixture
def spawned(monkeypatch):
    jobs = []
    monkeypatch.setattr("app.core.fire_and_forget.spawn", jobs.append)
    yield jobs
    for job in jobs:
        if asyncio.iscoroutine(job):
            job.close()


def drain(jobs):
    while jobs:
        job = jobs.pop(0)
        if asyncio.iscoroutine(job):
            asyncio.run(job)


class World:
    def __init__(self, client, spawned, org, people, agent, connection):
        self.client, self.spawned, self.org, self.people = client, spawned, org, people
        self.agent, self.connection = agent, connection

    def h(self, who):
        return auth_headers(self.people[who]["token"], self.org)

    def dashboard(self, charts: dict, by="creator", also_read=None) -> str:
        """`by`'s published dashboard with these charts {title: code};
        `also_read`: code its conversation ran that is not on the dashboard."""
        h, c = self.h(by), self.client
        report = c.post("/api/reports", headers=h, json={"title": "Usage", "mode": "training",
                                                         "data_sources": [self.agent]}).json()["id"]
        c.put(f"/api/reports/{report}", headers=h, json={"mode": "training"})
        ids = []
        if also_read:
            query = c.post("/api/queries", headers=h, json={"title": "Aside", "report_id": report}).json()["id"]
            ran = c.post(f"/api/queries/{query}/run", headers=h, json={"code": also_read})
            assert ran.status_code == 200 and not ran.json().get("error"), ran.text
        for title, code in charts.items():
            query = c.post("/api/queries", headers=h, json={"title": title, "report_id": report}).json()["id"]
            ran = c.post(f"/api/queries/{query}/run", headers=h, json={"code": code})
            assert ran.status_code == 200 and not ran.json().get("error"), ran.text
            ids.append(asyncio.run(_chart(report, query, title)))
        made = c.post("/api/artifacts", headers=h, json={
            "report_id": report, "title": "Usage", "mode": "page",
            "content": {"code": "function App(){return null}", "visualization_ids": ids}})
        assert made.status_code == 200, made.text
        aid = made.json().get("artifact_id") or made.json()["id"]
        assert c.post(f"/api/artifacts/{aid}/publish", headers=h).status_code == 202
        drain(self.spawned)
        latest = c.get(f"/api/artifacts/{aid}/publish", headers=h).json()["latest"]
        assert latest["status"] == "ready", latest
        return aid

    def share(self, aid, *who, by="creator", **extra):
        out = self.client.put(f"/api/artifacts/{aid}/sharing", headers=self.h(by), json={
            "visibility": "shared", "user_ids": [self.people[w]["user_id"] for w in who], **extra})
        drain(self.spawned)
        return out

    def opens(self, aid, who) -> int:
        return self.client.get(f"/api/d/{aid}", headers=self.h(who)).status_code

    def charts(self, aid, who) -> dict:
        """{title: rows, or None when withheld} as `who` gets them."""
        out = self.client.get(f"/api/d/{aid}/queries_with_steps", headers=self.h(who))
        assert out.status_code == 200, out.text
        return {q["title"]: None if q["default_step"]["snapshot_withheld"] else q["default_step"]["data"]["rows"]
                for q in out.json()}

    def told(self, who) -> bool:
        got = self.client.get("/api/notifications", headers=self.h(who)).json()
        items = got.get("items", got) if isinstance(got, dict) else got
        return any(i.get("type") == "share_artifact" for i in items)


async def _chart(report, query, title):
    from app.models.visualization import Visualization
    async with async_session_maker() as db:
        row = Visualization(title=title, status="success", report_id=report, query_id=query, view={"type": "table"})
        db.add(row)
        await db.commit()
        return str(row.id)


async def _update(model, row_id, **values):
    async with async_session_maker() as db:
        row = await db.get(model, row_id)
        for key, value in values.items():
            setattr(row, key, value)
        await db.commit()


async def _published(aid):
    from app.models.artifact import Artifact
    from app.models.artifact_release import ArtifactRelease
    async with async_session_maker() as db:
        return await db.get(ArtifactRelease, str((await db.get(Artifact, aid)).published_release_id))


@pytest.fixture
def world(tmp_path, test_client, bootstrap_admin, invite_user_to_org, grant_resource, create_report,
          seed_agent_executions, rollup_agent_executions, spawned):
    import sqlite3

    from sqlalchemy import update

    from app.models.user import User

    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    people = {"admin": admin, **{name: invite_user_to_org(org_id=org, admin_token=admin["token"])
                                 for name in ("creator", "manager", "viewer", "outsider")}}

    async def verify():
        async with async_session_maker() as db:
            await db.execute(update(User).values(is_verified=True))
            await db.commit()
    asyncio.run(verify())

    path = tmp_path / "sales.sqlite"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE sales(owner_email TEXT, amount INTEGER)")
    con.close()
    made = test_client.post("/api/connections", headers=auth_headers(admin["token"], org), json={
        "name": "Sales", "type": "sqlite", "config": {"database": str(path)}, "credentials": {}})
    connection = made.json()["id"]
    grant_resource(resource_type="connection", resource_id=connection, principal_type="user",
                   principal_id=people["creator"]["user_id"], permissions=["create_data_sources"],
                   user_token=admin["token"], org_id=org)
    agent = test_client.post("/api/data_sources", headers=auth_headers(people["creator"]["token"], org), json={
        "name": "Sales agent", "connection_ids": [connection], "is_public": True, "generate_summary": False,
        "generate_conversation_starters": False, "generate_ai_rules": False}).json()["id"]
    grant_resource(resource_type="data_source", resource_id=agent, principal_type="user",
                   principal_id=people["manager"]["user_id"], permissions=["manage"],
                   user_token=admin["token"], org_id=org)
    for person in people.values():
        report = create_report(title="q", user_token=person["token"], org_id=org, data_sources=[agent])
        seed_agent_executions(org, report["id"], [dict(
            user_id=person["user_id"], prompt=SECRET, status="success", exposed=[agent], used=[agent],
            created_at=datetime.utcnow() - timedelta(days=1), tools=[])])
    rollup_agent_executions()
    return World(test_client, spawned, org, people, agent, connection)


def turn_on_rls(world):
    """A row-filtered table on the agent's connection."""
    from app.models.connection_table import KIND_BOW, ConnectionTable

    async def add():
        async with async_session_maker() as db:
            db.add(ConnectionTable(connection_id=world.connection, name="my_sales", kind=KIND_BOW, columns=[],
                                   pks=[], fks=[], no_rows=0, rls_enabled=True,
                                   rls_policy={"column": "owner_email", "source": "user.email"}))
            await db.commit()
    asyncio.run(add())


@pytest.mark.parametrize("rls", [False, True])
def test_people_it_is_shared_with_see_the_owners_usage(world, rls):
    if rls:
        turn_on_rls(world)
    aid = world.dashboard({"Usage": USAGE})
    shared = world.share(aid, "viewer", "manager")
    assert shared.status_code == 200, shared.text
    assert shared.json()["usage_history"] == {"agents": ["Sales agent"], "viewers_see": "all"}

    owners = world.charts(aid, "creator")["Usage"]
    assert len(owners) == len(world.people)
    for who in ("viewer", "manager", "admin"):
        assert world.charts(aid, who)["Usage"] == owners, who
    assert world.told("viewer")
    assert world.opens(aid, "outsider") == 403


def test_a_reader_cannot_run_or_fork_the_usage(world):
    aid = world.dashboard({"Usage": USAGE})
    world.share(aid, "viewer")
    before = world.charts(aid, "viewer")
    ran = world.client.post(f"/api/d/{aid}/run", headers=world.h("viewer"))
    assert ran.status_code == 200 and ran.json()["steps_total"] == 0, ran.text
    queued = world.client.post(f"/api/d/{aid}/runs", headers=world.h("viewer"), json={"trigger": "refresh"})
    assert queued.status_code == 200 and queued.json()["jobs"] == [], queued.text
    query = world.client.get(f"/api/d/{aid}/queries", headers=world.h("viewer")).json()[0]["id"]
    assert world.client.post(f"/api/d/{aid}/queries/{query}/run", headers=world.h("viewer"),
                             json={"params": {}}).status_code == 403
    assert world.charts(aid, "viewer") == before
    assert world.client.get(f"/api/d/{aid}", headers=world.h("viewer")).json()["fork_eligibility"]["can_fork"] is False
    assert world.client.post(f"/api/d/{aid}/fork", headers=world.h("viewer"), json={}).status_code == 403


@pytest.mark.parametrize("code", [PROMPTS, RENAMED], ids=["as_is", "renamed"])
def test_prompts_stay_with_the_managers(world, code):
    aid = world.dashboard({"Asked": code})
    shared = world.share(aid, "viewer", "manager")
    assert shared.json()["usage_history"]["viewers_see"] == "none"
    assert world.opens(aid, "viewer") == 403 and not world.told("viewer")
    assert world.told("manager")
    assert SECRET in str(world.charts(aid, "manager"))


def test_a_mixed_dashboard_hides_only_the_charts_with_prompts(world):
    aid = world.dashboard({"Usage": USAGE, "Asked": PROMPTS, "Plain": ORDINARY})
    assert world.share(aid, "viewer").json()["usage_history"]["viewers_see"] == "some"
    seen = world.charts(aid, "viewer")
    assert seen["Asked"] is None and seen["Usage"] and len(seen["Plain"]) == 2
    page = world.client.get(f"/api/d/{aid}/queries_with_steps", headers=world.h("viewer"))
    assert SECRET not in page.text
    # The reader's page says so instead of offering a run that cannot help.
    assert {q["title"]: q["default_step"].get("no_access", False) for q in page.json()} == {
        "Usage": False, "Asked": True, "Plain": False}


def test_exports_leave_the_prompts_out(world):
    aid = world.dashboard({"Usage": USAGE, "Asked": PROMPTS})
    world.share(aid, "viewer", "manager")
    queries = {q["title"]: q["id"] for q in
               world.client.get(f"/api/d/{aid}/queries", headers=world.h("viewer")).json()}

    def csv(title, who):
        return world.client.get(f"/api/d/{aid}/queries/{queries[title]}/export?format=csv", headers=world.h(who))

    assert csv("Usage", "viewer").status_code == 200
    assert csv("Asked", "viewer").status_code == 403
    assert SECRET in csv("Asked", "manager").text

    page = world.client.get(f"/api/d/{aid}/export/html", headers=world.h("viewer"))
    assert SECRET not in page.text


def test_a_chart_that_loads_prompts_stays_with_the_managers(world):
    on = world.client.put("/api/organization/settings", headers=world.h("admin"),
                          json={"config": {"enable_load_step": {"value": True}}})
    assert on.status_code == 200, on.text
    loads = "def generate_df(ds_clients, excel_files, load_step):\n    return load_step('Asked')\n"
    aid = world.dashboard({"Asked": PROMPTS, "Copy": loads, "Usage": USAGE})
    world.share(aid, "viewer")
    seen = world.charts(aid, "viewer")
    assert seen["Copy"] is None and seen["Asked"] is None and seen["Usage"]


def test_it_is_never_public(world):
    aid = world.dashboard({"Usage": USAGE})
    out = world.client.put(f"/api/artifacts/{aid}/sharing", headers=world.h("creator"), json={"visibility": "public"})
    assert out.status_code == 403
    assert world.client.get(f"/api/d/{aid}").status_code in (401, 403, 404)


def test_it_closes_when_the_owner_stops_managing_the_agent(world):
    from sqlalchemy import delete

    from app.models.data_source import DataSource
    from app.models.resource_grant import ResourceGrant

    aid = world.dashboard({"Usage": USAGE})
    world.share(aid, "viewer")
    assert world.opens(aid, "viewer") == 200

    async def revoke():
        async with async_session_maker() as db:
            await db.execute(delete(ResourceGrant).where(
                ResourceGrant.resource_type == "data_source", ResourceGrant.resource_id == world.agent,
                ResourceGrant.principal_id == world.people["creator"]["user_id"]))
            await db.commit()
    asyncio.run(revoke())
    # Owning the agent is managing it.
    asyncio.run(_update(DataSource, world.agent, owner_user_id=world.people["manager"]["user_id"]))
    assert world.opens(aid, "viewer") == 403


def test_a_refresh_keeps_it_shared_but_never_opens_an_older_release(world):
    from app.models.artifact_release import ArtifactRelease

    aid = world.dashboard({"Usage": USAGE})
    world.share(aid, "viewer", "manager")

    def refresh():
        out = world.client.post(f"/api/artifacts/{aid}/refresh", headers=world.h("creator"))
        assert out.status_code in (200, 202), out.text
        drain(world.spawned)

    refresh()
    assert world.charts(aid, "viewer")["Usage"]

    # As published before charts recorded what they read.
    release = asyncio.run(_published(aid))
    asyncio.run(_update(ArtifactRelease, str(release.id), bow_source_access={
        k: v for k, v in release.bow_source_access.items() if k != "steps"}))
    assert world.opens(aid, "viewer") == 403
    refresh()
    assert world.opens(aid, "viewer") == 403
    assert world.opens(aid, "manager") == 200


def test_the_admins_list_of_dashboards_is_not_shared_with_the_usage(world):
    """bow.artifacts is for organization admins, whoever shares a chart of it."""
    aid = world.dashboard({"Usage": USAGE, "Dashboards": DASHBOARDS}, by="admin")
    shared = world.share(aid, "viewer", "manager", by="admin")
    assert shared.status_code == 200, shared.text
    assert shared.json()["usage_history"]["viewers_see"] == "some"
    assert world.charts(aid, "admin")["Dashboards"] is not None
    for who in ("viewer", "manager"):
        charts = world.charts(aid, who)
        assert charts["Usage"], who
        assert charts["Dashboards"] is None, who

    only = world.dashboard({"Dashboards": DASHBOARDS}, by="admin")
    assert world.share(only, "viewer", by="admin").json()["usage_history"]["viewers_see"] == "none"
    assert world.opens(only, "viewer") == 403


# ── a conversation that read history, a dashboard that shows none of it ───

def agent_list_dashboard(world) -> str:
    """The creator's dashboard with an ordinary chart and one over an Agent
    List, from a conversation that also read run history."""
    made = world.client.post(f"/api/data_sources/{world.agent}/lists", headers=world.h("creator"), json={
        "name": "Insights", "fields": [{"name": "insight", "type": "string"}]})
    assert made.status_code == 201, made.text
    rows = bow('{"dataset": "list", "list_id": "%s"}' % made.json()["id"])
    return world.dashboard({"Plain": ORDINARY, "Insights": rows}, also_read=USAGE)


def stop_managing(world, who="creator"):
    from sqlalchemy import delete

    from app.models.data_source import DataSource
    from app.models.resource_grant import ResourceGrant

    async def revoke():
        async with async_session_maker() as db:
            await db.execute(delete(ResourceGrant).where(
                ResourceGrant.resource_type == "data_source", ResourceGrant.resource_id == world.agent,
                ResourceGrant.principal_id == world.people[who]["user_id"]))
            await db.commit()
    asyncio.run(revoke())
    # Owning the agent is managing it.
    asyncio.run(_update(DataSource, world.agent, owner_user_id=world.people["manager"]["user_id"]))


async def _last_run(aid):
    from app.models.artifact import Artifact
    async with async_session_maker() as db:
        row = await db.get(Artifact, aid)
        return row.last_run_status, row.last_run_at


def listed(world, who, tab="shared") -> set:
    out = world.client.get("/api/artifacts", params={"filter": tab, "limit": 100}, headers=world.h(who))
    assert out.status_code == 200, out.text
    body = out.json()
    counts = world.client.get("/api/artifacts/facets", params={"filter": tab}, headers=world.h(who)).json()
    ids = {c["id"] for c in body["dashboards"]}
    assert body["meta"]["total"] == counts["tabs"][tab] == len(ids)
    return ids


def test_a_dashboard_that_shows_no_history_opens_and_is_listed_whoever_runs_it(world):
    """Its conversation read run history, its charts did not: whoever it is
    shared with opens it and finds it in Shared -- also after the person whose
    run its rows are stops managing the agent, and after its schedule runs it
    as them."""
    from app.models.artifact import Artifact
    from app.services.dashboard_refresh import scheduled_refresh

    aid = agent_list_dashboard(world)
    world.share(aid, "viewer")

    def check(when):
        assert world.opens(aid, "viewer") == 200, when
        assert aid in listed(world, "viewer"), when
        assert world.charts(aid, "viewer")["Plain"], when
        assert world.opens(aid, "outsider") == 403 and aid not in listed(world, "outsider"), when

    check("published")
    stop_managing(world)
    check("its publisher no longer manages the agent")
    before = asyncio.run(_last_run(aid))
    asyncio.run(_update(Artifact, aid, cron_schedule="0 3 * * *"))
    asyncio.run(scheduled_refresh(aid))
    drain(world.spawned)
    status, ran_at = asyncio.run(_last_run(aid))
    assert status == "success" and ran_at > before[1]
    check("its nightly refresh ran as someone who does not manage the agent")


def test_the_list_follows_the_link_when_usage_is_shared(world):
    """Listed exactly while the link opens: until the publisher stops managing."""
    aid = world.dashboard({"Usage": USAGE})
    world.share(aid, "viewer")
    assert world.opens(aid, "viewer") == 200 and aid in listed(world, "viewer")
    stop_managing(world)
    assert world.opens(aid, "viewer") == 403 and aid not in listed(world, "viewer")


@pytest.mark.parametrize("code", [PROMPTS, USAGE], ids=["prompts", "usage"])
def test_one_chart_of_history_still_closes_it_with_its_publisher(world, code):
    aid = world.dashboard({"Plain": ORDINARY, "History": code})
    world.share(aid, "viewer")
    assert world.opens(aid, "viewer") == 200 and aid in listed(world, "viewer")
    stop_managing(world)
    assert world.opens(aid, "viewer") == 403 and aid not in listed(world, "viewer")


def test_an_owner_keeps_in_their_list_a_dashboard_someone_else_published(world):
    """Its published rows are another editor's run of the agent's prompts, which
    the owner no longer manages: they stay refused, picture included, while the
    draft -- the owner's own work -- opens, and is what their list leads to."""
    from app.models.artifact_release import ArtifactRelease

    aid = world.dashboard({"Asked": PROMPTS})
    assert world.share(aid, editor_user_ids=[world.people["manager"]["user_id"]]).status_code == 200
    assert world.client.post(f"/api/artifacts/{aid}/publish", headers=world.h("manager")).status_code == 202
    drain(world.spawned)
    release = asyncio.run(_published(aid))
    assert str(release.run_by) == str(world.people["manager"]["user_id"])
    asyncio.run(_update(ArtifactRelease, str(release.id), thumbnail_path=f"thumbnails/release-{release.id}.png"))

    def card(who, tab):
        out = world.client.get("/api/artifacts", params={"filter": tab}, headers=world.h(who)).json()
        return next(c for c in out["dashboards"] if c["id"] == aid)

    assert card("creator", "my")["opens_draft"] is False and card("creator", "my")["thumbnail_url"]
    stop_managing(world)
    assert world.opens(aid, "creator") == 403
    assert world.client.get(f"/api/d/{aid}/draft", headers=world.h("creator")).status_code == 200
    assert aid in listed(world, "creator", tab="my")
    mine = card("creator", "my")
    assert mine["opens_draft"] is True and mine["thumbnail_url"] is None
    assert world.client.post(f"/api/artifacts/{aid}/star", headers=world.h("creator")).status_code == 200
    # The one who ran it opens it as before; nobody else gains anything.
    assert card("manager", "shared")["opens_draft"] is False
    for who in ("viewer", "outsider"):
        assert aid not in listed(world, who)
        assert world.client.get(f"/api/d/{aid}/draft", headers=world.h(who)).status_code == 404
        assert world.client.post(f"/api/artifacts/{aid}/star", headers=world.h(who)).status_code == 404
