"""The query editor names the saved queries its code reads.

Run (preview) and Save of code that calls load_entity() return
`saved_queries` - the same entries the create_data card shows - so the
editor can name the saved query behind a bare id. On the saved query of
tests/e2e/rbac/test_load_entity_params.py.
"""
import pytest

from tests.e2e.rbac.test_load_entity_params import IN_WINDOW, _hdr, world  # noqa: F401 (fixture)

pytestmark = pytest.mark.e2e

WINDOW = {"from_datetime": "2026-12-21 09:54", "to_datetime": "2026-12-21 10:54"}


def _query(test_client, w):
    h = _hdr(w["admin"]["token"], w["org_id"])
    rep = test_client.post("/api/reports", json={"title": "editor", "files": [],
                                                  "data_sources": [w["ds"]["id"]]}, headers=h)
    assert rep.status_code == 200, rep.text
    q = test_client.post("/api/queries", json={"title": "q", "report_id": rep.json()["id"]}, headers=h)
    assert q.status_code == 200, q.text
    return q.json()["id"], h


def _code(call):
    return f"def generate_df(ds_clients, excel_files, load_entity):\n    return {call}\n"


def test_run_in_the_editor_reads_a_saved_query_and_names_it(test_client, world):
    ent = world["entity"]
    qid, h = _query(test_client, world)
    resp = test_client.post(f"/api/queries/{qid}/preview",
                            json={"code": _code(f'load_entity("{ent["id"]}", params={WINDOW!r})')}, headers=h)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert not body.get("error"), body.get("error")
    assert sorted(int(r["account_id"]) for r in body["preview"]["rows"]) == IN_WINDOW
    [sq] = body["saved_queries"]
    assert (sq["id"], sq["title"], sq["mode"], sq["params"]) == (ent["id"], ent["title"], "run", WINDOW)
    assert sq["rows"] == len(IN_WINDOW) and sq["refreshed_at"]


def test_save_in_the_editor_names_the_saved_query(test_client, world):
    ent = world["entity"]
    qid, h = _query(test_client, world)
    resp = test_client.post(f"/api/queries/{qid}/run", json={"code": _code(f'load_entity("{ent["id"]}")')}, headers=h)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["step"]["status"] == "success", body["step"].get("status_reason")
    [sq] = body["saved_queries"]
    assert (sq["id"], sq["mode"], sq["params"]) == (ent["id"], "snapshot", None)


def test_code_without_saved_queries_lists_none(test_client, world):
    qid, h = _query(test_client, world)
    resp = test_client.post(f"/api/queries/{qid}/preview",
                            json={"code": "def generate_df(ds_clients, excel_files):\n    import pandas as pd\n    return pd.DataFrame({'a': [1]})\n"},
                            headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json().get("saved_queries") == []
