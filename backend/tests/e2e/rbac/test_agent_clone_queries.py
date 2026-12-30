"""Saved queries when cloning an agent: copy or leave out.

Contracts:
- copy: the source's published, approved saved queries become the clone's own,
  with the same titles; drafts and suggestions stay behind.
- A copy queries the clone, not the source, however its code names the source.
- The original's rows are never copied; the first run fills the copy as the
  cloner. Until then a read runs it: no rows yet never reads as an empty
  result, and a copy that can't run is an error.
- A copy whose code may still look for the source is reported.
- `load_entity("<title>")` reads the source's query on the source and the
  copy on the clone; so does its slug or a name it used to have.
- Nobody loses a saved query of the source because someone cloned it.
- A saved query that also reads other agents stays on them, and is left out
  (and reported) when the cloner may not create saved queries there.
- Copied prompts and instructions that point at a copied query follow it.
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.dependencies import async_session_maker
from app.models.entity import Entity
from tests.e2e.rbac.test_agent_clone import _clone, _h, world  # noqa: F401  (fixture)

pytestmark = pytest.mark.e2e


def _db(fn):
    async def go():
        async with async_session_maker() as db:
            return await fn(db)
    return asyncio.run(go())


def _conn_name(world):
    return next(c["name"] for c in world["agent"]["connections"] if c["id"] == world["sql"])


def _code(world, value=1):
    return ("def generate_df(ds_clients, excel_files):\n"
            f"    client = ds_clients[\"{world['agent']['name']}:{_conn_name(world)}\"]\n"
            f"    return client.execute_query(\"SELECT {value} AS n\")\n")


def _query(test_client, world, title, agents=None, code=None, status="published"):
    r = test_client.post("/api/entities", json={
        "type": "model", "title": title, "slug": title.lower().replace(" ", "-"), "code": code or _code(world),
        "data": {"rows": [{"n": "the owner's row"}], "columns": [{"field": "n"}]}, "status": status,
        "data_source_ids": agents or [world["agent"]["id"]],
    }, headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()


def _on(agent_id):
    """{title: row values} of the saved queries attached to an agent."""
    from sqlalchemy.orm import selectinload

    async def read(db):
        rows = (await db.execute(select(Entity).options(selectinload(Entity.data_sources)))).scalars().all()
        return {e.title: {"id": str(e.id), "slug": e.slug, "code": e.code, "data": e.data, "status": e.status,
                          "owner": str(e.owner_id), "agents": {str(d.id) for d in e.data_sources}}
                for e in rows if agent_id in {str(d.id) for d in e.data_sources}}
    return _db(read)


def _listed(test_client, world, actor, agent_id):
    r = test_client.get("/api/entities", params={"data_source_ids": agent_id},
                        headers=_h(world[actor]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    return {e["id"] for e in r.json()}


def test_published_queries_are_copied_and_query_the_clone(test_client, world):
    src = _query(test_client, world, "Revenue")
    _query(test_client, world, "Half done", status="draft")
    r = _clone(test_client, world, {"name": 'Sales "copy"'})
    assert r.status_code == 201, r.text
    clone, part = r.json()["data_source"], r.json()["summary"]["queries"]
    assert part["copied"] == 1 and part["skipped"] == []

    copies = _on(clone["id"])
    assert set(copies) == {"Revenue"}
    copy = copies["Revenue"]
    assert copy["id"] != src["id"] and copy["slug"] != src["slug"] and copy["status"] == "published"
    assert copy["agents"] == {clone["id"]}
    assert "the owner's row" not in str(copy["data"])
    assert world["agent"]["name"] not in copy["code"] and clone["name"] in eval(  # noqa: S307 - the key literal
        copy["code"].split("ds_clients[")[1].split("]")[0])

    # The source's query is as it was.
    mine = _on(world["agent"]["id"])["Revenue"]
    assert mine["code"] == _code(world) and mine["agents"] == {world["agent"]["id"]}


def test_none_leaves_them_out(test_client, world):
    _query(test_client, world, "Revenue")
    r = _clone(test_client, world, {"queries": "none"})
    assert r.status_code == 201, r.text
    assert _on(r.json()["data_source"]["id"]) == {}
    assert _clone(test_client, world, {"queries": "link"}).status_code == 422


def test_the_first_run_fills_the_copy_through_the_clone(test_client, world):
    from app.services.agent_clone_entities import run_copies

    _query(test_client, world, "Revenue", code=_code(world, 42))
    _query(test_client, world, "Broken", code="def generate_df(ds_clients, excel_files):\n    raise ValueError('x')\n")
    clone = _clone(test_client, world).json()["data_source"]
    ids = [q["id"] for _, q in sorted(_on(clone["id"]).items())]  # the broken one first
    asyncio.run(run_copies(world["org_id"], world["admin"]["user_id"], ids))
    copies = _on(clone["id"])
    assert [list(row.values()) for row in copies["Revenue"]["data"]["rows"]] == [[42]]
    assert not (copies["Broken"]["data"] or {}).get("rows")


def test_under_access_rules_the_first_run_verifies_the_copy_on_the_clone(test_client, world, monkeypatch):
    """Rows are then never stored; what the copy needs is its own verified
    source, not the original's."""
    from app.services import protected_entity_read, viewer_data_policy
    from app.services.agent_clone_entities import run_copies

    _query(test_client, world, "Revenue")
    clone = _clone(test_client, world).json()["data_source"]
    copy = _on(clone["id"])["Revenue"]
    verified = []

    async def policy(db, entity):
        return True

    async def initialize(db, entity, sources, user):
        verified.append((str(entity.id), [str(s.id) for s in sources], str(user.id)))

    monkeypatch.setattr(viewer_data_policy, "entity_has_company_policy", policy)
    monkeypatch.setattr(protected_entity_read, "initialize", initialize)
    asyncio.run(run_copies(world["org_id"], world["admin"]["user_id"], [copy["id"]]))
    assert verified == [(copy["id"], [clone["id"]], world["admin"]["user_id"])]


def _load(world, agent, ref, resolve=True):
    """load_entity(ref) in a conversation with `agent` (None: with none), as
    the admin: (the DataFrame, errors), or the saved query's id."""
    from app.ai.code_execution.loadables import LoadablesResolver
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.report_data_source_association import report_data_source_association as assoc
    from app.models.user import User

    async def go(db):
        report = Report(title="r", slug=uuid.uuid4().hex, status="draft", user_id=world["admin"]["user_id"],
                        organization_id=world["org_id"])
        db.add(report)
        await db.flush()
        if agent:
            await db.execute(assoc.insert().values(report_id=str(report.id), data_source_id=agent))
        await db.commit()
        resolver = LoadablesResolver(
            db, await db.get(Organization, world["org_id"]), report,
            await db.get(User, world["admin"]["user_id"]), run_agent_ids={agent} if agent else None)
        if resolve:
            out = await resolver.resolve([], [ref])
            return out["entities"].get(ref), out["errors"]
        entity, error = await resolver._resolve_entity(ref)
        assert not error, error
        return str(entity.id)

    return _db(go)


@pytest.mark.parametrize("ref", ["Monthly revenue", "monthly-revenue", "Old name", "old-name"])
def test_each_agent_reads_its_own_by_any_of_its_names(test_client, world, ref):
    src = _query(test_client, world, "Old name")
    r = test_client.put(f"/api/entities/{src['id']}", json={"title": "Monthly revenue", "slug": "monthly-revenue"},
                        headers=_h(world["admin"]["token"], world["org_id"]))
    assert r.status_code == 200, r.text
    clone = _clone(test_client, world).json()["data_source"]
    copy = _on(clone["id"])["Monthly revenue"]
    assert _load(world, clone["id"], ref, resolve=False) == copy["id"]
    assert _load(world, world["agent"]["id"], ref, resolve=False) == src["id"]
    # With no agent to go by, a copy never takes a name over.
    assert _load(world, None, ref, resolve=False) == src["id"]


def _without_first_runs(monkeypatch):
    """As when the server restarts right after the clone."""
    monkeypatch.setattr("app.services.agent_clone_entities.schedule_first_runs", lambda *a: None)


def test_a_copy_read_before_its_first_run_is_run(test_client, world, monkeypatch):
    _without_first_runs(monkeypatch)
    _query(test_client, world, "Revenue", code=_code(world, 42))
    _query(test_client, world, "Broken", code="def generate_df(ds_clients, excel_files):\n    raise ValueError('x')\n")
    clone = _clone(test_client, world).json()["data_source"]
    assert not _on(clone["id"])["Revenue"]["data"]

    frame, errors = _load(world, clone["id"], "Revenue")
    assert errors == [] and frame.values.tolist() == [[42]]
    frame, errors = _load(world, clone["id"], "Broken")
    assert frame is None and len(errors) == 1


def test_under_access_rules_run_verifies_a_copy_whose_first_run_was_lost(test_client, world, monkeypatch):
    from app.services import protected_entity_read, viewer_data_policy

    _without_first_runs(monkeypatch)
    _query(test_client, world, "Revenue")
    clone = _clone(test_client, world, {"access": "same"}).json()["data_source"]
    copy = _on(clone["id"])["Revenue"]
    verified = []

    async def policy(db, entity):
        return True

    async def initialize(db, entity, sources, user):
        verified.append(([str(s.id) for s in sources], str(user.id)))
        entity.protected_read = {"definition": "x"}

    async def read(db, entity, user, resolved=None):
        assert entity.protected_read
        return {"rows": [{"n": 7}], "columns": [{"field": "n"}]}

    monkeypatch.setattr(viewer_data_policy, "entity_has_company_policy", policy)
    monkeypatch.setattr(protected_entity_read, "initialize", initialize)
    monkeypatch.setattr(protected_entity_read, "read", read)

    async def run(db, who):
        from app.models.organization import Organization
        from app.models.user import User
        from app.services.entity_service import EntityService
        out = await EntityService().run_entity_with_update(
            db, copy["id"], None, await db.get(Organization, world["org_id"]),
            await db.get(User, world[who]["user_id"]))
        return out.data["rows"]

    async def stored(db):
        return (await db.get(Entity, copy["id"])).protected_read

    # Someone else's Run does not verify it: it is the owner's definition.
    with pytest.raises(AssertionError):
        _db(lambda db: run(db, "viewer"))
    assert verified == []
    assert _db(lambda db: run(db, "admin")) == [{"n": 7}]
    assert verified == [([clone["id"]], world["admin"]["user_id"])]
    assert _db(stored) == {"definition": "x"}


def test_a_copy_whose_code_may_still_use_the_source_is_reported(test_client, world):
    name = world["agent"]["name"]
    _query(test_client, world, "Fine")
    _query(test_client, world, "Indirect", code=(
        "def generate_df(ds_clients, excel_files):\n"
        f"    key = {name!r}\n"
        "    return ds_clients[key].execute_query('SELECT 1 AS n')\n"))
    r = _clone(test_client, world)
    part, copies = r.json()["summary"]["queries"], _on(r.json()["data_source"]["id"])
    assert part["copied"] == 2 and part["skipped"] == []
    assert part["to_check"] == [
        {"id": copies["Indirect"]["id"], "name": "Indirect", "reason": "names_source_agent"}]


def test_people_on_the_source_keep_its_queries(test_client, world):
    src = _query(test_client, world, "Revenue")
    clone = _clone(test_client, world, {"access": "only_me"}).json()["data_source"]
    assert _listed(test_client, world, "viewer", world["agent"]["id"]) == {src["id"]}
    assert _listed(test_client, world, "viewer", clone["id"]) == set()


def test_a_query_on_another_agent_stays_on_it_or_is_reported(test_client, world, grant_resource):
    h = _h(world["admin"]["token"], world["org_id"])
    r = test_client.post("/api/data_sources", json={"name": f"Legal {uuid.uuid4().hex[:4]}",
                                                    "connection_ids": [world["sql"]]}, headers=h)
    assert r.status_code == 200, r.text
    other = r.json()["id"]
    both = _query(test_client, world, "Both", agents=[world["agent"]["id"], other])
    clone = _clone(test_client, world).json()["data_source"]
    assert _on(clone["id"])["Both"]["agents"] == {clone["id"], other}

    # The manager runs only the source: theirs is copied, the shared one named.
    _query(test_client, world, "Own")
    r = grant_resource(resource_type="connection", resource_id=world["sql"], principal_type="user",
                       principal_id=world["manager"]["user_id"], permissions=["create_data_sources"],
                       user_token=world["admin"]["token"], org_id=world["org_id"])
    assert r.status_code in (200, 201), r.text
    r = grant_resource(resource_type="connection", resource_id=world["api"], principal_type="user",
                       principal_id=world["manager"]["user_id"], permissions=["create_data_sources"],
                       user_token=world["admin"]["token"], org_id=world["org_id"])
    assert r.status_code in (200, 201), r.text
    r = _clone(test_client, world, actor="manager")
    assert r.status_code == 201, r.text
    body = r.json()
    copies = _on(body["data_source"]["id"])
    assert set(copies) == {"Own"} and copies["Own"]["owner"] == world["manager"]["user_id"]
    assert body["summary"]["queries"]["skipped"] == [
        {"id": both["id"], "name": "Both", "reason": "other_agent_unmanaged"}]


def test_prompts_and_instructions_follow_a_copied_query(test_client, world):
    from app.models.instruction import Instruction, instruction_data_source_association as ids_assoc
    from app.models.prompt import Prompt
    from app.models.prompt_data_source_association import prompt_data_source_association as p_assoc

    h = _h(world["admin"]["token"], world["org_id"])
    src = _query(test_client, world, "Revenue")
    r = test_client.post("/api/prompts", json={
        "title": "Rev", "text": "show @Revenue", "scope": "agent", "data_source_ids": [world["agent"]["id"]],
        "mentions": [{"name": "ENTITIES", "items": [{"id": src["id"], "title": "Revenue"}]}]}, headers=h)
    assert r.status_code == 200, r.text
    r = test_client.post("/api/instructions", json={
        "text": f'Use load_entity("{src["id"]}") for revenue', "title": "Rev", "status": "published",
        "data_source_ids": [world["agent"]["id"]]}, headers=h)
    assert r.status_code == 200, r.text

    clone = _clone(test_client, world).json()["data_source"]
    copy_id = _on(clone["id"])["Revenue"]["id"]

    async def read(db):
        prompt = (await db.execute(select(Prompt).join(p_assoc, p_assoc.c.prompt_id == Prompt.id).where(
            p_assoc.c.data_source_id == clone["id"], Prompt.title == "Rev"))).scalars().unique().one()
        text = (await db.execute(select(Instruction.text).join(
            ids_assoc, ids_assoc.c.instruction_id == Instruction.id).where(
            ids_assoc.c.data_source_id == clone["id"]))).scalars().one()
        return prompt.mentions, text

    mentions, text = _db(read)
    assert mentions[0]["items"][0]["id"] == copy_id
    assert text == f'Use load_entity("{copy_id}") for revenue'


def test_a_clone_that_fails_leaves_no_copies(test_client, world, monkeypatch):
    _query(test_client, world, "Revenue")

    async def boom(ctx):
        raise RuntimeError("boom")

    monkeypatch.setattr("app.services.agent_clone_service._link_files", boom)
    with pytest.raises(RuntimeError):
        _clone(test_client, world)

    async def count(db):
        return len((await db.execute(select(Entity.id).where(Entity.title == "Revenue"))).all())
    assert _db(count) == 1
