"""E2E: an agent can take the tables that appear on a connection later.

Contract:
1. Off by default: a new table joins an agent switched off, and nobody is told.
2. With the rule on, a table the agent sees for the first time joins it
   active when its name matches, and off when it doesn't.
3. The agent's managers are notified once per refresh, with the names, also when
   the agent had no active table before. Tables that only joined switched off
   notify nobody.
4. A table a manager turned off stays off, also after a drop and re-create.
5. A crawl made as one person never activates anything.
6. Only someone who can manage the agent reads or changes the rule.
7. The rule survives a YAML round trip and a clone.
"""
import asyncio
import sqlite3
import uuid

import pytest
import yaml

from app.services.connection_service import ConnectionService
from tests.fixtures.http import auth_headers as _h

pytestmark = pytest.mark.e2e


class Agent:
    """One agent on a real SQLite file, driven through the API."""

    def __init__(self, client, token, org_id, db_path, agent_id, connection_id, name=None):
        self.client, self.token, self.org_id, self.db_path = client, token, org_id, db_path
        self.id, self.connection_id, self.name = agent_id, connection_id, name

    @property
    def headers(self):
        return _h(self.token, self.org_id)

    def sql(self, *statements):
        with sqlite3.connect(self.db_path) as conn:
            for s in statements:
                conn.execute(s)

    def refresh(self):
        r = self.client.get(f"/api/data_sources/{self.id}/refresh_schema", headers=self.headers)
        assert r.status_code == 200, r.text

    def tables(self):
        r = self.client.get(f"/api/data_sources/{self.id}/full_schema",
                            params={"page": 1, "page_size": 200}, headers=self.headers)
        assert r.status_code == 200, r.text
        return {t["name"]: t["is_active"] for t in r.json()["tables"]}

    def switch(self, **delta):
        r = self.client.put(f"/api/data_sources/{self.id}/update_tables_status", json=delta, headers=self.headers)
        assert r.status_code == 200, r.text

    def set_rule(self, expect=200, connection_id=None, headers=None, **body):
        r = self.client.put(
            f"/api/data_sources/{self.id}/connections/{connection_id or self.connection_id}/new-tables",
            json={"auto_activate": True, **body}, headers=headers or self.headers)
        assert r.status_code == expect, r.text
        return r.json()

    def rule(self):
        r = self.client.get(f"/api/data_sources/{self.id}/new-tables", headers=self.headers)
        assert r.status_code == 200, r.text
        [rule] = r.json()
        return rule

    def notices(self, headers=None):
        r = self.client.get("/api/notifications", headers=headers or self.headers)
        assert r.status_code == 200, r.text
        return [n for n in r.json()["items"]
                if n["type"] == "schema_changed" and n["subject"].get("data_source_id") == self.id]


@pytest.fixture
def reliability_calls(monkeypatch):
    """The change also starts the agent's checks as a detached task that would
    outlive the test: record the request instead."""
    from app.services.agent_reliability_service import AgentReliabilityService
    calls = []
    monkeypatch.setattr(AgentReliabilityService, "schedule", lambda self, **kw: calls.append(kw))
    return calls


@pytest.fixture
def agent(test_client, create_user, login_user, whoami, create_data_source, tmp_path, reliability_calls):
    email = f"newt_{uuid.uuid4().hex[:8]}@test.com"
    create_user(email=email, password="Test1234!")
    token = login_user(email, "Test1234!")
    org_id = whoami(token)["organizations"][0]["id"]
    path = tmp_path / "warehouse.db"
    with sqlite3.connect(path) as conn:
        for name in ("sales_orders", "sales_items", "raw_events"):
            conn.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY, amount REAL)")
    ds = create_data_source(name=f"Sales {uuid.uuid4().hex[:5]}", type="sqlite", config={"database": str(path)},
                            credentials={}, user_token=token, org_id=org_id)
    a = Agent(test_client, token, org_id, path, ds["id"], ds["connections"][0]["id"], ds["name"])
    a.refresh()
    a.switch(activate=["sales_orders", "sales_items"], deactivate=["raw_events"])
    reliability_calls.clear()
    assert a.tables() == {"sales_orders": True, "sales_items": True, "raw_events": False}
    return a


def test_off_by_default_a_new_table_waits_for_a_manager(agent):
    assert agent.rule()["auto_activate"] is False
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    assert agent.tables()["sales_refunds"] is False
    assert agent.notices() == []


def test_new_tables_that_match_join_active_and_are_announced(agent, reliability_calls):
    agent.set_rule(include=["SALES_*"], exclude=["*_tmp"])
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)", "CREATE TABLE sales_load_tmp (id INTEGER)",
              "CREATE TABLE raw_clicks (id INTEGER)",
              "CREATE TABLE sales_by_day (id INTEGER)")
    agent.refresh()

    assert agent.tables() == {
        "sales_orders": True, "sales_items": True, "raw_events": False,   # untouched
        "sales_refunds": True, "sales_by_day": True, "sales_load_tmp": False, "raw_clicks": False,
    }
    [n] = agent.notices()
    assert n["link"] == f"/agents/{agent.id}/tables"
    subject = n["subject"]
    assert subject["diff"]["auto_activated_tables"] == ["sales_by_day", "sales_refunds"]
    assert subject["i18n"]["title_variant"] == subject["i18n"]["variant"] == "activated"
    assert subject["i18n"]["n"] == 2
    found = agent.rule()["last_found"]
    assert found["activated"] == ["sales_by_day", "sales_refunds"]
    assert found["inactive"] == ["raw_clicks", "sales_load_tmp"]
    assert len(reliability_calls) == 1, "one refresh asks for the agent's checks once"

    # A refresh that finds nothing new says nothing new.
    agent.refresh()
    [again] = agent.notices()
    assert again["subject"]["i18n"] == subject["i18n"] and not again["subject"]["history"]
    assert agent.rule()["last_found"] == found


def test_dismissing_one_announcement_does_not_silence_the_next(agent):
    agent.set_rule()
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    [n] = agent.notices()
    r = agent.client.post(f"/api/notifications/{n['id']}/dismiss", headers=agent.headers)
    assert r.status_code == 200, r.text
    assert agent.notices() == []
    agent.sql("CREATE TABLE sales_returns (id INTEGER)")
    agent.refresh()
    [n] = agent.notices()
    assert n["subject"]["diff"]["auto_activated_tables"] == ["sales_returns"]
    assert n["read"] is False


def test_tables_that_only_join_inactive_notify_nobody(agent):
    agent.set_rule(include=["sales_*"])
    agent.sql("CREATE TABLE raw_clicks (id INTEGER)")
    agent.refresh()
    assert agent.tables()["raw_clicks"] is False
    assert agent.notices() == []
    assert agent.rule()["last_found"]["inactive_count"] == 1


def test_an_agent_with_no_active_table_is_still_told(agent):
    agent.switch(deactivate=["sales_orders", "sales_items"])
    agent.set_rule()
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    assert [n for n, on in agent.tables().items() if on] == ["sales_refunds"]
    [n] = agent.notices()
    assert n["subject"]["diff"]["auto_activated_tables"] == ["sales_refunds"]


def test_a_refresh_that_also_breaks_something_still_reads_as_a_schema_change(agent):
    agent.set_rule()
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)", "DROP TABLE sales_items")
    agent.refresh()
    [n] = agent.notices()
    assert n["subject"]["i18n"]["title_variant"] == "named"
    assert n["subject"]["diff"]["removed_tables"] == ["sales_items"]
    assert n["subject"]["diff"]["auto_activated_tables"] == ["sales_refunds"]


def test_a_table_turned_off_stays_off_across_a_drop_and_recreate(agent):
    agent.set_rule()
    agent.sql("DROP TABLE raw_events", "DROP TABLE sales_items")
    agent.refresh()
    assert set(agent.tables()) == {"sales_orders"}
    agent.refresh()     # the memory outlives refreshes in between
    agent.sql("CREATE TABLE raw_events (id INTEGER)", "CREATE TABLE sales_items (id INTEGER)")
    agent.refresh()
    # raw_events was off when it went away; sales_items was on.
    assert agent.tables() == {"sales_orders": True, "raw_events": False, "sales_items": True}

    # Turned on by hand, it is no longer remembered as off.
    agent.switch(activate=["raw_events"])
    agent.sql("DROP TABLE raw_events")
    agent.refresh()
    agent.sql("CREATE TABLE raw_events (id INTEGER)")
    agent.refresh()
    assert agent.tables()["raw_events"] is True


def test_dropping_every_table_keeps_the_ones_turned_off_off(agent):
    agent.set_rule()
    agent.sql("DROP TABLE raw_events", "DROP TABLE sales_items", "DROP TABLE sales_orders")
    agent.refresh()
    agent.sql("CREATE TABLE raw_events (id INTEGER)", "CREATE TABLE sales_items (id INTEGER)")
    agent.refresh()
    assert agent.tables().get("raw_events") is False


def test_saving_the_rule_leaves_existing_tables_alone_unless_asked(agent):
    assert agent.set_rule()["activated_count"] == 0
    agent.refresh()
    assert agent.tables()["raw_events"] is False
    preview = agent.client.post(
        f"/api/data_sources/{agent.id}/connections/{agent.connection_id}/new-tables/preview",
        json={"exclude": ["sales_items"]}, headers=agent.headers).json()
    assert (preview["total"], preview["matching"], preview["matching_inactive"]) == (3, 2, 1)
    assert agent.set_rule(activate_matching=True)["activated_count"] == 1
    assert agent.tables()["raw_events"] is True
    # Narrowing the patterns later turns nothing off.
    agent.set_rule(include=["nothing_like_this"])
    agent.refresh()
    assert all(agent.tables().values())


def test_turning_the_rule_off_stops_it(agent):
    agent.set_rule()
    agent.set_rule(auto_activate=False)
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    assert agent.tables()["sales_refunds"] is False
    assert agent.rule()["last_found"] is None


def test_a_crawl_made_as_one_person_activates_nothing(agent, monkeypatch):
    agent.set_rule()
    agent.sql("CREATE TABLE only_dana_sees_this (id INTEGER)")
    # The credential identity is recorded where credentials are resolved; a
    # SQLite source has no per-user sign-in, so report one there.
    real = ConnectionService.construct_client

    async def as_a_person(self, *args, **kwargs):
        client = await real(self, *args, **kwargs)
        self.last_credential_identity = "user"
        return client
    monkeypatch.setattr(ConnectionService, "construct_client", as_a_person)
    agent.refresh()
    assert agent.tables()["only_dana_sees_this"] is False
    assert agent.notices() == []
    assert agent.rule()["last_found"] is None


def test_each_agent_on_a_connection_follows_its_own_rule(agent):
    r = agent.client.post("/api/data_sources", headers=agent.headers, json={
        "name": f"Other {uuid.uuid4().hex[:5]}", "connection_ids": [agent.connection_id]})
    assert r.status_code == 200, r.text
    other = Agent(agent.client, agent.token, agent.org_id, agent.db_path, r.json()["id"], agent.connection_id)
    agent.set_rule()
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    assert agent.tables()["sales_refunds"] is True
    assert other.tables()["sales_refunds"] is False
    assert len(agent.notices()) == 1 and other.notices() == []


@pytest.mark.parametrize("include", [["x" * 500], [f"t{i}" for i in range(500)]])
def test_oversized_patterns_are_refused(agent, include):
    body = agent.set_rule(expect=400, include=include)
    assert body["error_code"] == "data_source.new_tables_patterns_invalid"
    assert agent.rule()["auto_activate"] is False


def test_only_a_manager_of_the_agent_reads_or_changes_the_rule(
    agent, test_client, create_user, login_user,
):
    email = f"reader_{uuid.uuid4().hex[:8]}@test.com"
    r = test_client.post(f"/api/organizations/{agent.org_id}/members", headers=agent.headers,
                         json={"organization_id": agent.org_id, "email": email, "role": "member"})
    assert r.status_code == 200, r.text
    create_user(email=email, password="Test1234!")
    reader = _h(login_user(email, "Test1234!"), agent.org_id)
    r = test_client.put(f"/api/data_sources/{agent.id}", headers=agent.headers, json={"is_public": True})
    assert r.status_code == 200, r.text
    # The member can use the agent, so a refusal below is about managing it.
    assert test_client.get(f"/api/data_sources/{agent.id}/full_schema", headers=reader).status_code == 200

    base = f"/api/data_sources/{agent.id}"
    assert test_client.get(f"{base}/new-tables", headers=reader).status_code == 403
    assert test_client.post(f"{base}/connections/{agent.connection_id}/new-tables/preview",
                            json={}, headers=reader).status_code == 403
    agent.set_rule(expect=403, headers=reader)
    assert agent.rule()["auto_activate"] is False

    agent.set_rule()
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    assert len(agent.notices()) == 1 and agent.notices(headers=reader) == []


def test_a_connection_of_another_agent_is_not_found(agent):
    agent.set_rule(expect=404, connection_id=str(uuid.uuid4()))


def _apply(agent, text):
    r = agent.client.post("/api/agents/apply", content=text,
                          headers={**agent.headers, "Content-Type": "application/yaml"})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_rule_survives_a_yaml_round_trip(agent):
    agent.set_rule(include=["sales_*"], exclude=["*_tmp"])
    r = agent.client.get(f"/api/agents/{agent.name}.yaml", headers=agent.headers)
    assert r.status_code == 200, r.text
    manifest = yaml.safe_load(r.text)
    assert _apply(agent, r.text)["status"] == "unchanged"
    before = agent.rule()

    # Leaving it out means the default: off.
    off = {**manifest, "tables": {k: v for k, v in manifest["tables"].items() if k != "auto_activate_new"}}
    assert _apply(agent, yaml.safe_dump(off))["status"] == "updated"
    assert agent.rule()["auto_activate"] is False
    assert _apply(agent, r.text)["status"] == "updated"
    assert agent.rule() == before
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)", "CREATE TABLE raw_clicks (id INTEGER)")
    agent.refresh()
    assert agent.tables()["sales_refunds"] is True and agent.tables()["raw_clicks"] is False


def test_a_clone_follows_the_same_rule(agent):
    agent.set_rule(include=["sales_*"])
    r = agent.client.post(f"/api/data_sources/{agent.id}/clone", headers=agent.headers,
                          json={"name": f"Copy {uuid.uuid4().hex[:5]}"})
    assert r.status_code == 201, r.text
    clone = Agent(agent.client, agent.token, agent.org_id, agent.db_path,
                  r.json()["data_source"]["id"], agent.connection_id)
    assert clone.rule()["auto_activate"] is True and clone.rule()["include"] == ["sales_*"]
    agent.sql("CREATE TABLE sales_refunds (id INTEGER)")
    agent.refresh()
    assert clone.tables()["sales_refunds"] is True
