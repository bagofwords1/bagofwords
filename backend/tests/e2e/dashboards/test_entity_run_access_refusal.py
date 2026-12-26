"""A saved query refused by access rules, run with parameter values.

Customer report: a reader ran a saved query from its page with a filter value
and got "The saved query failed to run. Ask its owner to check it." The cause
was an access-rule refusal, which is safe to show the reader (it names only
their own SQL or their missing access), but the viewer run answered it like
any failure of the owner's code: 422 entity.run_failed without its text. Nobody
could see why: not the reader, and not the owner, whose own run is not refused.
"""
import uuid

import pytest

from tests.e2e.dashboards.dashboard_setup import as_
from tests.e2e.dashboards.test_rls_dashboard_params_repro import NAME, protected_orders  # noqa: F401 (fixture)

REFUSED_SQL = "SELECT company, amount FROM orders WHERE logistic_company IN :v LIMIT 2 OFFSET 1"
ALLOWED_SQL = "SELECT company, amount FROM orders WHERE logistic_company IN :v ORDER BY amount"

ESCAPING = (
    "def generate_df(ds_clients, excel_files, params):\n"
    f"    return ds_clients[{NAME!r}].execute_query({{sql}}, params={{{{'v': params['v']}}}})\n"
)
# The code catches the refusal and returns no rows: still the reader's refusal.
SWALLOWING = (
    "import pandas as pd\n"
    "def generate_df(ds_clients, excel_files, params):\n"
    "    try:\n"
    f"        return ds_clients[{NAME!r}].execute_query({{sql}}, params={{{{'v': params['v']}}}})\n"
    "    except Exception:\n"
    "        return pd.DataFrame()\n"
)
V_SPEC = {"name": "v", "type": "list", "label": "V", "default": None, "required": False, "source": "input"}


def _entity(test_client, corpus, source, code):
    resp = test_client.post(
        "/api/entities", headers=as_(corpus, "admin"),
        json={"type": "model", "title": f"orders-{uuid.uuid4().hex[:6]}", "code": code, "status": "published",
              "parameters": [V_SPEC], "data_source_ids": [source["id"]]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


@pytest.mark.e2e
@pytest.mark.parametrize("template", [ESCAPING, SWALLOWING], ids=["escaping", "swallowed"])
def test_a_reader_sees_the_access_rule_that_refused_their_run(
    migrated_corpus, test_client, protected_orders, template,  # noqa: F811
):
    corpus = migrated_corpus
    eid = _entity(test_client, corpus, protected_orders, template.format(sql=repr(REFUSED_SQL)))
    resp = test_client.post(f"/api/entities/{eid}/run", headers=as_(corpus, "member"),
                            json={"params": {"v": ["111"]}})
    print("\nreader run:", resp.status_code, resp.text[:600])
    assert resp.status_code == 403, resp.text
    body = resp.json()
    assert body["error_code"] == "entity.access_rule_refused", body
    assert body["detail"].startswith("Refused by access rules: ") and "OFFSET" in body["detail"], body
    # The frontend's catalog line prints the reason from params.
    assert "OFFSET" in body["params"]["reason"], body


@pytest.mark.e2e
def test_an_allowed_run_still_returns_only_the_readers_rows(migrated_corpus, test_client, protected_orders):  # noqa: F811
    corpus = migrated_corpus
    eid = _entity(test_client, corpus, protected_orders, ESCAPING.format(sql=repr(ALLOWED_SQL)))
    resp = test_client.post(f"/api/entities/{eid}/run", headers=as_(corpus, "member"),
                            json={"params": {"v": ["111", "444"]}})
    assert resp.status_code == 200, resp.text
    rows = [(r["company"], r["amount"]) for r in resp.json()["data"]["rows"]]
    # Company 202's orders (111: 8, 444: 16) never reach the member.
    assert rows == [("101", 1)], rows
