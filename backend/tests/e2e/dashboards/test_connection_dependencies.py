"""Which published dashboards use an agent's connection, and what their
owners are told when it is removed from the agent or deleted.

Found at change time from the live releases' step code: a client key that
names the connection through this agent (``"<agent>:<connection>"``, its
``::fast`` copy, a former name of either, or the bare agent name while it has
this one connection only). Code that reaches ds_clients some other way is
only "maybe" affected: counted in the warning, never told.
"""
import asyncio
import json

import pytest

from app.dependencies import async_session_maker
from tests.e2e.dashboards.dashboard_setup import as_, own
from tests.e2e.dashboards.test_dashboard_usage import _publish, _rows, spawned  # noqa: F401

STEP = "multi_source/q_sales/step"
AGENT = "חנות מוזיקה"


def _connection(corpus_rows, corpus):
    """(id, name) of the chinook agent's connection."""
    (row,) = _rows(corpus_rows, "SELECT c.id, c.name FROM connections c JOIN domain_connection dc "
                                "ON dc.connection_id = c.id WHERE dc.data_source_id = :ds",
                   ds=corpus.cast.data_sources["chinook"])
    return str(row["id"]), row["name"]


def _dashboard_with(corpus_rows, corpus, body):
    """The corpus dashboard, its query's code reaching ds_clients by ``body``."""
    code = ("def generate_df(ds_clients, excel_files):\n"
            f"{body}\n"
            "    return pd.DataFrame({'n': [1]})\n")
    corpus_rows.update("steps", corpus.ids[STEP], code=code)
    return own(corpus_rows, corpus, "multi_source/dash")


def _using(corpus, connection_id):
    from app.services.connection_dependencies import dashboards_using_connection

    async def go():
        async with async_session_maker() as db:
            return await dashboards_using_connection(db, corpus.cast.org_id, corpus.cast.data_sources["chinook"],
                                                     connection_id)

    return asyncio.run(go())


def _notices(corpus_rows, corpus, aid, who="owner"):
    out = []
    for r in _rows(corpus_rows, "SELECT subject_json, title, body FROM notifications "
                                "WHERE type = 'dashboard_connection_removed' AND user_id = :u "
                                "AND group_key = :g AND deleted_at IS NULL",
                   u=corpus.cast.id(who), g=f"dashboard_connection:{aid}"):
        subject = r["subject_json"]
        out.append(json.loads(subject) if isinstance(subject, str) else subject)
    return out


@pytest.mark.e2e
def test_a_dashboard_using_the_agent_connection_key_uses_it(corpus, corpus_rows, test_client, spawned):
    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT + ':' + cname!r}]")
    _publish(test_client, corpus, spawned, aid)

    found = _using(corpus, cid)
    (dash,) = found["sure"]
    assert dash["id"] == aid and dash["link"] == f"/d/{aid}"
    assert [q["ref"] for q in dash["queries"]] == [f"{AGENT}:{cname}"]
    assert found["maybe"] == []


@pytest.mark.e2e
def test_the_bare_agent_key_uses_its_only_connection(corpus, corpus_rows, test_client, spawned):
    cid, _ = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT!r}]")
    _publish(test_client, corpus, spawned, aid)

    assert [d["id"] for d in _using(corpus, cid)["sure"]] == [aid]


@pytest.mark.e2e
def test_a_key_by_a_former_connection_name_counts(corpus, corpus_rows, test_client, spawned):
    from app.models.connection import Connection

    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT + ':' + cname!r}]")
    _publish(test_client, corpus, spawned, aid)

    async def rename():
        async with async_session_maker() as db:
            conn = await db.get(Connection, cid)
            conn.name = cname + " (renamed)"
            await db.commit()

    asyncio.run(rename())
    assert [d["id"] for d in _using(corpus, cid)["sure"]] == [aid]


@pytest.mark.e2e
def test_code_that_does_not_reach_the_connection_does_not_count(corpus, corpus_rows, test_client, spawned):
    cid, _ = _connection(corpus_rows, corpus)
    # Names the agent (so Publish checks only its connection), never as a key.
    aid = _dashboard_with(corpus_rows, corpus, f"    label = {AGENT!r}")
    _publish(test_client, corpus, spawned, aid)

    assert _using(corpus, cid) == {"sure": [], "maybe": []}


@pytest.mark.e2e
def test_code_that_cannot_be_read_is_only_maybe(corpus, corpus_rows, test_client, spawned):
    """A key the code builds cannot say which connection it uses: the
    dashboard is counted as maybe affected, and its owner is not told."""
    cid, _ = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    label = {AGENT!r}\n    first = list(ds_clients)[0]\n    ds_clients[first]")
    _publish(test_client, corpus, spawned, aid)

    found = _using(corpus, cid)
    assert found["sure"] == [] and [d["id"] for d in found["maybe"]] == [aid]

    dsid = corpus.cast.data_sources["chinook"]
    body = test_client.get(f"/api/data_sources/{dsid}/connections/{cid}/dashboards",
                           headers=as_(corpus, "admin")).json()
    assert body["total"] == 0 and body["maybe"] == 1

    resp = test_client.delete(f"/api/data_sources/{dsid}/connections/{cid}", headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text
    assert _notices(corpus_rows, corpus, aid) == []


@pytest.mark.e2e
def test_only_the_live_release_counts(corpus, corpus_rows, test_client, spawned):
    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT + ':' + cname!r}]")
    assert _using(corpus, cid)["sure"] == []  # not published yet

    _publish(test_client, corpus, spawned, aid)
    corpus_rows.update("artifacts", aid, published_release_id=None)
    assert _using(corpus, cid)["sure"] == []


@pytest.mark.e2e
def test_the_unlink_warning_names_dashboards_only_to_who_may_open_them(corpus, corpus_rows, test_client,
                                                                       spawned):
    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT + ':' + cname!r}]")
    _publish(test_client, corpus, spawned, aid)
    dsid = corpus.cast.data_sources["chinook"]

    owner = test_client.get(f"/api/data_sources/{dsid}/connections/{cid}/dashboards",
                            headers=as_(corpus, "admin")).json()
    assert owner["total"] == 1 and owner["maybe"] == 0
    assert aid in {d["id"] for d in owner["dashboards"]} or owner["hidden"] == 1


@pytest.mark.e2e
def test_unlinking_tells_the_owner_with_what_is_left(corpus, corpus_rows, test_client, spawned):
    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT + ':' + cname!r}]")
    _publish(test_client, corpus, spawned, aid)
    dsid = corpus.cast.data_sources["chinook"]

    resp = test_client.delete(f"/api/data_sources/{dsid}/connections/{cid}", headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text

    (subject,) = _notices(corpus_rows, corpus, aid)
    assert subject["kind"] == "dashboard_connection"
    assert subject["i18n"]["variant"] == "unlinked"
    assert subject["i18n"]["connection"] == cname and subject["i18n"]["agent"] == AGENT
    (entry,) = subject["dashboards"]
    assert entry["id"] == aid and entry["status"] == "will_fail" and entry["can_fix"] is True
    (problem,) = entry["problems"]
    assert problem["kind"] == "connection_unlinked"
    assert problem["ref"] == f"{AGENT}:{cname}" and problem["remaining"] == []
    # Who removed it is not told about their own change.
    assert _notices(corpus_rows, corpus, aid, who="admin") == []


@pytest.mark.e2e
def test_deleting_the_connection_tells_the_owner_it_was_deleted(corpus, corpus_rows, test_client, spawned):
    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT!r}]")
    _publish(test_client, corpus, spawned, aid)

    warning = test_client.get(f"/api/connections/{cid}/dashboards", headers=as_(corpus, "admin")).json()
    assert warning["total"] == 1

    resp = test_client.delete(f"/api/connections/{cid}", headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text

    (subject,) = _notices(corpus_rows, corpus, aid)
    assert subject["i18n"]["variant"] == "deleted"
    (problem,) = subject["dashboards"][0]["problems"]
    assert problem["kind"] == "connection_deleted" and problem["ref"] == AGENT


@pytest.mark.e2e
def test_a_warning_failure_never_blocks_the_unlink(corpus, corpus_rows, test_client, spawned, monkeypatch):
    """Finding the dashboards is best-effort: an error reads as none, and
    the connection is still removed."""
    import app.services.connection_dependencies as deps

    async def boom(*args, **kwargs):
        raise RuntimeError("no dashboards today")

    monkeypatch.setattr(deps, "_dashboards_using_connection", boom)
    cid, _ = _connection(corpus_rows, corpus)
    dsid = corpus.cast.data_sources["chinook"]
    resp = test_client.delete(f"/api/data_sources/{dsid}/connections/{cid}", headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text


@pytest.mark.e2e
def test_an_agent_yaml_apply_that_drops_the_connection_tells_the_owner(corpus, corpus_rows, test_client,
                                                                        spawned):
    """The agent's YAML applied without the connection removes it from the
    agent as the unlink button does, and its dashboards' owners are told."""
    from urllib.parse import quote

    import yaml

    cid, cname = _connection(corpus_rows, corpus)
    aid = _dashboard_with(corpus_rows, corpus, f"    ds_clients[{AGENT + ':' + cname!r}]")
    _publish(test_client, corpus, spawned, aid)

    exported = test_client.get(f"/api/agents/{quote(AGENT)}.yaml", headers=as_(corpus, "admin"))
    assert exported.status_code == 200, exported.text
    manifest = yaml.safe_load(exported.text)
    assert cname in manifest["connections"]
    manifest["connections"] = [c for c in manifest["connections"] if c != cname]

    resp = test_client.post("/api/agents/apply", content=yaml.safe_dump(manifest, allow_unicode=True),
                            headers={**as_(corpus, "admin"), "Content-Type": "application/yaml"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "updated", resp.json()

    (subject,) = _notices(corpus_rows, corpus, aid)
    assert subject["i18n"]["variant"] == "unlinked"
    (problem,) = subject["dashboards"][0]["problems"]
    assert problem["kind"] == "connection_unlinked" and problem["ref"] == f"{AGENT}:{cname}"
    assert _notices(corpus_rows, corpus, aid, who="admin") == []
