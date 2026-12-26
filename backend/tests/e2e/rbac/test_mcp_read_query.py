"""read_query over MCP: a saved query's rows, code and parameters.

- the saved rows come a page at a time, and paging reaches every row once;
- params run the saved code for those values and leave the saved query alone;
- a missing or unknown parameter is an error the client can act on, never the
  saved rows (they answer other values);
- a query is readable exactly when its report is: a colleague and another
  organization get the same answer as for an id that does not exist;
- an organization that hides rows from AI models gets no row values.
"""
import uuid

import pytest

from tests.e2e.test_run_query_params import _query_state, _seed_query, _spec
from tests.fixtures.aio import run as _run
from tests.mocks.bow_mcp_client import BowMCPClient

pytestmark = pytest.mark.e2e


@pytest.fixture
def owner(enable_mcp, create_user, login_user, whoami, create_report, test_client):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    enable_mcp(user_token=token, org_id=org_id)
    report = create_report(title="Regions", user_token=token, org_id=org_id)
    return {"token": token, "org_id": org_id, "report_id": report["id"],
            "mcp": BowMCPClient(test_client, bearer=token, org_id=org_id)}


@pytest.fixture
def colleague(owner, invite_user_to_org, test_client):
    member = invite_user_to_org(org_id=owner["org_id"], admin_token=owner["token"])
    return BowMCPClient(test_client, bearer=member["token"], org_id=owner["org_id"])


MANY = """
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame([{"region": params.get("region") or "ALL", "n": i} for i in range(7)])
"""


@pytest.mark.parametrize("handle", ["query_id", "visualization_id"])
def test_reads_the_saved_rows_code_and_parameters_by_either_id(owner, handle):
    seeded = _run(_seed_query(owner["report_id"], [_spec()]))
    ref = seeded["query_id"] if handle == "query_id" else seeded["viz_id"]
    got = owner["mcp"].call("read_query", {handle: ref})
    assert got.ok, got.summary()
    out = got.payload
    assert out["query_id"] == seeded["query_id"] and out["report_id"] == owner["report_id"]
    assert out["source"] == "saved" and out["page"]["rows"] == [{"region": "US", "revenue": 100}]
    assert "generate_df" in out["code"]
    assert [p["name"] for p in out["parameters"]] == ["region"]
    # The whole stored result never rides along beside the page.
    assert "data" not in out


def test_params_run_the_saved_code_and_leave_the_query_alone(owner):
    seeded = _run(_seed_query(owner["report_id"], [_spec()]))
    before = _run(_query_state(seeded["query_id"]))
    got = owner["mcp"].call("read_query", {"query_id": seeded["query_id"], "params": {"region": "DE"}})
    assert got.ok, got.summary()
    assert got.payload["page"]["rows"] == [{"region": "DE", "revenue": 40}]
    assert got.payload["applied_params"] == {"region": "DE"}
    assert _run(_query_state(seeded["query_id"])) == before
    saved = owner["mcp"].call("read_query", {"query_id": seeded["query_id"]}).payload
    assert saved["page"]["rows"] == [{"region": "US", "revenue": 100}]


def test_a_run_is_paged_to_the_end_without_gaps(owner):
    seeded = _run(_seed_query(owner["report_id"], [_spec()], code=MANY))
    seen, offset = [], 0
    while offset is not None:
        page = owner["mcp"].call("read_query", {
            "query_id": seeded["query_id"], "params": {"region": "FR"}, "offset": offset, "limit": 3,
        }).payload["page"]
        assert len(page["rows"]) <= 3 and page["total_rows"] == 7
        seen += [r["n"] for r in page["rows"]]
        offset = page["next_offset"]
    assert seen == list(range(7))


@pytest.mark.parametrize("args", [{"params": {"nope": 1}}, {"refresh": True}])
def test_a_run_that_cannot_happen_is_an_error_not_the_saved_rows(owner, args):
    seeded = _run(_seed_query(owner["report_id"], [_spec(required=True)]))
    got = owner["mcp"].call("read_query", {"query_id": seeded["query_id"], **args})
    assert got.is_error
    assert '"page"' not in got.text and '"rows"' not in got.text


def test_only_who_may_read_the_report_may_read_or_run_its_queries(owner, colleague, test_client):
    seeded = _run(_seed_query(owner["report_id"], [_spec()]))
    for args in ({}, {"params": {"region": "DE"}}):
        for ref in ({"query_id": seeded["query_id"]}, {"visualization_id": seeded["viz_id"]}):
            refused = colleague.call("read_query", {**ref, **args})
            unknown_id = str(uuid.uuid4())
            unknown = colleague.call("read_query", {**{k: unknown_id for k in ref}, **args})
            assert refused.refused and unknown.refused
            wanted = next(iter(ref.values()))
            assert refused.text.replace(wanted, unknown_id) == unknown.text

    shared = test_client.put(
        f"/api/reports/{owner['report_id']}/visibility/conversation", json={"visibility": "internal"},
        headers={"Authorization": f"Bearer {owner['token']}", "X-Organization-Id": owner["org_id"]})
    assert shared.status_code == 200, shared.text
    opened = colleague.call("read_query", {"query_id": seeded["query_id"]})
    assert opened.ok, opened.summary()


def test_hidden_rows_stay_hidden(owner, update_organization_settings):
    seeded = _run(_seed_query(owner["report_id"], [_spec()]))
    update_organization_settings(config={"allow_llm_see_data": {"value": False}},
                                 user_token=owner["token"], org_id=owner["org_id"])
    for args in ({}, {"params": {"region": "DE"}}):
        got = owner["mcp"].call("read_query", {"query_id": seeded["query_id"], **args})
        assert got.ok, got.summary()
        assert "rows" not in got.payload["page"] and got.payload["page"]["total_rows"] == 1
        assert not got.payload["code"]
