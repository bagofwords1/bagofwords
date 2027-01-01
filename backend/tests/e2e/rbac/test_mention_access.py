"""A mention only ever resolves to an object its author may open themselves.

Mention ids come from the client, so a colleague's id pasted into a message is
no proof of access. Contract, for an agent, its tables, its saved queries and
its instructions:

* one the author cannot open is not stored, and a stored one (older message, or
  access taken away since) adds nothing to the prompt or the history;
* an instruction needs access to ANY one of its agents or folders, or a public
  agent; a saved query needs access to ALL its agents.

Every object is created and every access change made through the API. The
conversation turn is seeded in the database: the agent loop writes it.
"""
import asyncio
import uuid
from datetime import datetime

import pytest
from sqlalchemy import select

from app.ai.context.builders.mention_context_builder import MentionContextBuilder
from app.ai.context.builders.message_context_builder import MessageContextBuilder
from app.dependencies import async_session_maker
from app.models.completion import Completion
from app.models.datasource_table import DataSourceTable
from app.models.mention import Mention, MentionType
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.services.mention_service import MentionService
from tests.fixtures.http import auth_headers

pytestmark = pytest.mark.e2e

GROUP = {
    MentionType.DATA_SOURCE: "DATA SOURCES", MentionType.TABLE: "TABLES",
    MentionType.ENTITY: "ENTITIES", MentionType.INSTRUCTION: "INSTRUCTIONS",
}


class World:
    def __init__(self, client, admin, member, source):
        self.client, self.admin, self.member, self._source = client, admin, member, source
        self.org = admin["org_id"]

    def api(self, actor, method, path, **body):
        r = self.client.request(method, f"/api{path}", json=body or None,
                                headers=auth_headers(actor["token"], self.org))
        assert r.is_success, r.text
        return r

    def agent(self, public=False):
        name = f"agent_{uuid.uuid4().hex[:8]}"
        return self._source(name=name, user_token=self.admin["token"], org_id=self.org, is_public=public)["id"]

    def join(self, agent):
        self.api(self.admin, "POST", f"/data_sources/{agent}/members", principal_type="user",
                 principal_id=self.member["user_id"])

    def leave(self, agent):
        self.api(self.admin, "DELETE", f"/data_sources/{agent}/members/{self.member['user_id']}")

    def instruction(self, agents=(), folders=()):
        text = f"rule-{uuid.uuid4().hex[:10]}"
        row = self.api(self.admin, "POST", "/instructions", title=f"title-{text}", text=text, status="published",
                       load_mode="intelligent", category="general", data_source_ids=list(agents),
                       folder_ids=list(folders)).json()
        return MentionType.INSTRUCTION, row["id"], text

    def entity(self, *agents):
        marker = f"entity-{uuid.uuid4().hex[:10]}"
        row = self.api(self.admin, "POST", "/entities/global", type="model", title=marker, slug=marker, tags=[],
                       code=f"select '{marker}'", data={}, status="published", data_source_ids=list(agents)).json()
        return MentionType.ENTITY, row["id"], marker

    def source(self, agent):
        return MentionType.DATA_SOURCE, agent, self.api(self.admin, "GET", f"/data_sources/{agent}").json()["name"]

    def table(self, agent):
        name = f"tbl_{uuid.uuid4().hex[:8]}"

        async def add():  # indexing is a background job: a known row is written directly
            async with async_session_maker() as db:
                row = DataSourceTable(name=name, datasource_id=agent, is_active=True,
                                      columns=[{"name": "id", "dtype": "Integer"}], pks=[], fks=[])
                db.add(row)
                await db.commit()
                return str(row.id)

        return MentionType.TABLE, asyncio.run(add()), name

    def turn(self, actor, mentions, store_raw=False):
        """Send ``mentions`` as ``actor``: (ids stored, prompt text, history text)."""
        report = self.api(actor, "POST", "/reports", title="mentions", data_sources=[]).json()["id"]
        groups = {}
        for kind, oid, _ in mentions:
            groups.setdefault(GROUP[kind], []).append({"id": oid, "name": "typed", "title": "typed"})

        async def run():
            async with async_session_maker() as db:
                completion = Completion(
                    report_id=report, role="user", completion={}, sigkill=datetime.utcnow(), status="success",
                    user_id=actor["user_id"],
                    prompt={"content": "q", "mentions": [{"name": k, "items": v} for k, v in groups.items()]})
                db.add(completion)
                await db.commit()
                await db.refresh(completion)
                if store_raw:
                    db.add_all([Mention(type=kind, report_id=report, object_id=oid, mention_content="typed",
                                        completion_id=str(completion.id)) for kind, oid, _ in mentions])
                    await db.commit()
                else:
                    await MentionService().create_completion_mentions(db, completion)
                stored = {str(i) for i in (await db.execute(
                    select(Mention.object_id).where(Mention.completion_id == str(completion.id)))).scalars()}
                org = await db.get(Organization, self.org)
                row = await db.get(Report, report)
                user = await db.get(User, actor["user_id"])
                section = await MentionContextBuilder(db, org, row, completion, user=user).build()
                history = await MessageContextBuilder(db, org, row, user=user).build(
                    completion_ids=[str(completion.id)])
                return stored, section.render(), history.render()

        return asyncio.run(run())


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source):
    admin = bootstrap_admin("admin")
    member = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    return World(test_client, admin, member, sqlite_data_source)


def _all_of(world, agent):
    return [world.source(agent), world.table(agent), world.entity(agent), world.instruction([agent])]


def _ids(mentions):
    return {oid for _, oid, _ in mentions}


def test_mentions_of_an_agent_the_author_cannot_open_are_dropped(world):
    hidden = _all_of(world, world.agent())
    for store_raw in (False, True):
        stored, prompt, history = world.turn(world.member, hidden, store_raw=store_raw)
        if not store_raw:
            assert stored == set()
        for _, oid, marker in hidden:
            assert marker not in prompt and oid not in prompt
            assert marker not in history


@pytest.mark.parametrize("how", ["public", "member"])
def test_mentions_of_an_agent_the_author_can_open_keep_working(world, how):
    agent = world.agent(public=how == "public")
    if how == "member":
        world.join(agent)
    mentions = _all_of(world, agent)
    stored, prompt, history = world.turn(world.member, mentions)
    assert stored == _ids(mentions)
    for kind, _, marker in mentions:
        if kind != MentionType.TABLE:  # a table renders through the run's own agents
            assert marker in prompt
        if kind != MentionType.INSTRUCTION:  # the history names no instruction
            assert marker in history


def test_an_admin_keeps_every_mention_they_can_open(world):
    mentions = _all_of(world, world.agent())
    stored, prompt, _ = world.turn(world.admin, mentions)
    assert stored == _ids(mentions)
    assert mentions[3][2] in prompt


def test_an_instruction_needs_one_of_its_agents_a_saved_query_needs_all(world):
    joined, hidden, public = world.agent(), world.agent(), world.agent(public=True)
    world.join(joined)
    kept = [world.instruction([joined, hidden]), world.instruction([public, hidden]), world.entity(joined, public)]
    dropped = [world.entity(joined, hidden), world.instruction([hidden])]
    stored, prompt, _ = world.turn(world.member, kept + dropped)
    assert stored == _ids(kept)
    assert all(marker in prompt for _, _, marker in kept)
    assert not any(marker in prompt for _, _, marker in dropped)


def test_an_instruction_in_a_folder_follows_the_folder(world):
    open_folder, closed = (world.api(world.admin, "POST", "/folders", name=n).json()["id"] for n in ("Open", "Closed"))
    role = world.api(world.admin, "POST", f"/organizations/{world.org}/roles", name="Readers", resource_grants=[
        {"resource_type": "folder", "resource_id": open_folder, "permissions": ["view"]}]).json()["id"]
    world.api(world.admin, "POST", f"/organizations/{world.org}/role-assignments", role_id=role,
              principal_type="user", principal_id=world.member["user_id"])
    in_open, in_both = world.instruction(folders=[open_folder]), world.instruction(folders=[open_folder, closed])
    in_closed = world.instruction(folders=[closed])
    stored, prompt, _ = world.turn(world.member, [in_open, in_both, in_closed])
    assert stored == _ids([in_open, in_both])
    assert in_open[2] in prompt and in_both[2] in prompt and in_closed[2] not in prompt


def test_access_taken_away_later_removes_the_mention_from_the_prompt(world):
    agent = world.agent()
    world.join(agent)
    mentions = _all_of(world, agent)
    assert world.turn(world.member, mentions)[0] == _ids(mentions)
    world.leave(agent)
    _, prompt, history = world.turn(world.member, mentions, store_raw=True)
    for _, _, marker in mentions:
        assert marker not in prompt and marker not in history


def test_a_deleted_or_unknown_object_is_dropped(world):
    agent = world.agent(public=True)
    gone = world.instruction([agent])
    world.api(world.admin, "DELETE", f"/instructions/{gone[1]}")
    unknown = (MentionType.ENTITY, str(uuid.uuid4()), "nothing")
    stored, prompt, _ = world.turn(world.member, [gone, unknown])
    assert stored == set()
    assert gone[2] not in prompt
