"""list_artifacts and artifact_settings over MCP.

list_artifacts lists what the dashboards page lists for that person, and says
truthfully which ones edit_artifact accepts. artifact_settings publishes and
shares with the user's own rights, and nothing done through it reaches people
outside the organization.
"""
import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share
from tests.e2e.dashboards.test_artifact_settings_tool import _keep_release_files, drawn  # noqa: F401
from tests.e2e.dashboards.test_dashboard_mcp import _call, mcp_key  # noqa: F401 - pytest fixture

pytestmark = pytest.mark.e2e

REPORT = "conv_three_dash"
DASH = f"{REPORT}/dash_sales"


@pytest.fixture
def mcp(test_client, mcp_key):  # noqa: F811
    return lambda person, tool, args: _call(test_client, mcp_key(person), tool, args)


def _all(mcp, person, **args):
    items, page = [], 1
    while True:
        err, out = mcp(person, "list_artifacts", {"limit": 100, "page": page, **args})
        assert not err, out
        items += out["artifacts"]
        if not out["has_next"]:
            return {i["artifact_id"]: i for i in items}
        page += 1


@pytest.mark.parametrize("person", ["owner", "member"])
def test_it_lists_what_the_dashboards_page_lists(corpus, corpus_rows, test_client, mcp, person):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    for scope, tab in (("mine", "my"), ("shared", "shared")):
        web = test_client.get("/api/artifacts", params={"filter": tab, "limit": 100}, headers=as_(corpus, person))
        assert web.status_code == 200, web.text
        listed = _all(mcp, person, scope=scope)
        assert set(listed) == {d["id"] for d in web.json()["dashboards"]}
        for item in listed.values():
            # An editable one names the report edit_artifact needs; others don't reveal one.
            assert item["can_edit"] == bool(item["report_id"])
    mine = _all(mcp, person, scope="mine")
    shared = _all(mcp, person, scope="shared")
    if person == "owner":
        assert mine[aid]["can_edit"] and mine[aid]["url"].endswith(f"/d/{aid}")
    else:
        assert not shared[aid]["can_edit"] and shared[aid]["report_id"] is None


def test_an_unshared_artifact_is_not_listed_for_others(corpus, corpus_rows, test_client, mcp):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "none").status_code == 200
    assert aid not in _all(mcp, "member", scope="shared")


def test_a_reports_artifacts_are_the_owners_only(corpus, corpus_rows, mcp):
    aid = own(corpus_rows, corpus, DASH)
    rid = corpus.ids[REPORT]
    listed = _all(mcp, "owner", report_id=rid)
    _, report = mcp("owner", "get_report", {"report_id": rid})
    assert aid in listed and set(listed) == {a["artifact_id"] for a in report["artifacts"]}
    assert all(i["kind"] == "slides" for i in _all(mcp, "owner", report_id=rid, kind="slides").values())
    assert mcp("member", "list_artifacts", {"report_id": rid})[0]


def test_publish_and_share_inside_the_organization(corpus, corpus_rows, test_client, mcp):
    aid = own(corpus_rows, corpus, DASH)
    err, out = mcp("owner", "artifact_settings", {
        "report_id": corpus.ids[REPORT], "artifact_id": aid, "publish": True, "visibility": "internal"})
    _keep_release_files(corpus_rows, aid)
    assert not err and out["success"], out
    assert out["published"] and out["url"].endswith(f"/d/{aid}")
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "anonymous")).status_code in (401, 404)


def test_nothing_becomes_public_over_mcp(corpus, corpus_rows, test_client, mcp):
    aid = own(corpus_rows, corpus, DASH)
    release = publish(aid)
    ref = {"report_id": corpus.ids[REPORT], "artifact_id": aid}

    def state():
        got = test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()
        with corpus_rows.engine.connect() as conn:
            from sqlalchemy import text
            live = conn.execute(text("SELECT published_release_id FROM artifacts WHERE id = :a"), {"a": aid}).scalar()
        return got["visibility"], str(live)

    assert share(test_client, corpus, aid, "internal").status_code == 200
    err, out = mcp("owner", "artifact_settings", {**ref, "visibility": "public", "publish": True})
    assert err and out["success"] is False
    assert state() == ("internal", str(release))

    # Made public by its owner in the app: a new version does not go out over MCP...
    assert share(test_client, corpus, aid, "public").status_code == 200
    err, out = mcp("owner", "artifact_settings", {**ref, "publish": True})
    assert err and out["success"] is False
    assert state() == ("public", str(release))
    # ...but it can be read, and closed.
    assert mcp("owner", "artifact_settings", ref)[1]["visibility"] == "public"
    assert mcp("owner", "artifact_settings", {**ref, "visibility": "internal"})[1]["success"]
    assert state()[0] == "internal"


@pytest.mark.parametrize("person", ["member", "admin"])
def test_only_the_reports_owner_reaches_the_settings(corpus, corpus_rows, test_client, mcp, person):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    err, _ = mcp(person, "artifact_settings", {
        "report_id": corpus.ids[REPORT], "artifact_id": aid, "visibility": "none"})
    assert err
    assert test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()["visibility"] == "internal"
