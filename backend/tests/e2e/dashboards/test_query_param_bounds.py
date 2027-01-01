"""No number or date in a query string makes a list endpoint fail.

Every endpoint in the API's own schema is called as an org admin with extreme
values for each whole-number and date parameter, against ids that exist, so a
new list endpoint is covered the day it is added. What it answers is its own
business (a page, 404, 422); a server error is not an answer.
"""
import pytest

from tests.e2e.dashboards.dashboard_setup import as_

NUMBERS = [10 ** 23, 2 ** 63, 2 ** 31 - 1, 0, -1, -10 ** 23]
DATES = ["0001-01-01T00:00:00", "0001-01-01T00:00:00+14:00",
         "9999-12-31T23:59:59", "9999-12-31T23:59:59-14:00", "2024-01-01T00:00:00Z"]
# Names a page of a list is asked for with.
PAGING = {"page", "page_size", "limit", "offset", "skip", "after", "count", "startIndex", "tz", "version"}
# A model's own settings, checked by their service.
NOT_PAGING = {"/api/llm/models/{model_id}/set_max_images"}


def _params(spec):
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            for param in operation.get("parameters", []):
                shapes = [param["schema"], *param["schema"].get("anyOf", [])]
                yield path, method, operation, param, shapes


def _sample_ids(corpus_rows, corpus):
    """A value for each path parameter, from rows the corpus made."""
    from sqlalchemy import text

    dashboard = corpus.ids["refs_in_code/dash"]
    ids = {"ref": dashboard, "artifact_id": dashboard, "dashboard_id": dashboard, "field_name": "model"}
    tables = {"report_id": "reports", "data_source_id": "data_sources", "connection_id": "connections",
              "query_id": "queries", "model_id": "llm_models"}
    with corpus_rows.engine.connect() as conn:
        for name, table in tables.items():
            ids[name] = conn.execute(text(f"SELECT id FROM {table} WHERE deleted_at IS NULL ORDER BY id")).scalar()
        ids["report_id"] = conn.execute(
            text("SELECT report_id FROM artifact_versions WHERE artifact_id = :a"), {"a": dashboard}).scalar()
        token = "bounds-test-token"
        conn.execute(text("UPDATE reports SET conversation_share_token = :t, conversation_visibility = 'public' "
                          "WHERE id = :r"), {"t": token, "r": ids["report_id"]})
        conn.commit()
    ids["token"] = token
    return ids


@pytest.mark.e2e
def test_extreme_numbers_and_dates_never_cause_a_server_error(test_client, migrated_corpus, corpus_rows):
    ids = _sample_ids(corpus_rows, migrated_corpus)
    headers = as_(migrated_corpus, "owner")
    failures, called = [], 0
    for path, method, operation, param, shapes in _params(test_client.app.openapi()):
        if method != "get" or param["in"] != "query":
            continue
        if any(s.get("type") == "integer" for s in shapes):
            values = NUMBERS
        elif any(s.get("format") == "date-time" for s in shapes):
            values = DATES
        else:
            continue
        url = path
        for name in [p["name"] for p in operation["parameters"] if p["in"] == "path"]:
            url = url.replace("{%s}" % name, str(ids.get(name) or "unknown"))
        required = {p["name"]: "a" for p in operation["parameters"] if p["in"] == "query" and p.get("required")}
        for value in values:
            called += 1
            try:
                status = test_client.get(url, params={**required, param["name"]: value}, headers=headers).status_code
            except Exception as exc:  # the client re-raises what the app did not handle
                status = repr(exc)[:120]
            if not isinstance(status, int) or status >= 500:
                failures.append((path, param["name"], value, status))
    assert called > 300, "the schema no longer lists the paged endpoints"
    assert failures == []


@pytest.mark.e2e
def test_every_paging_parameter_declares_its_range(test_client):
    """The same promise for the endpoints the corpus has no rows for."""
    unbounded = [
        (method, path, param["name"])
        for path, method, _operation, param, shapes in _params(test_client.app.openapi())
        if param["in"] == "query" and param["name"] in PAGING and path not in NOT_PAGING
        for shape in shapes
        if shape.get("type") == "integer" and not {"minimum", "maximum"} <= shape.keys()
    ]
    assert unbounded == []


@pytest.mark.e2e
def test_a_shared_conversation_refuses_a_cursor_that_is_not_one_of_its_messages(test_client, migrated_corpus, corpus_rows):
    ids = _sample_ids(corpus_rows, migrated_corpus)
    assert test_client.get(f"/api/c/{ids['token']}").status_code == 200
    refused = test_client.get(f"/api/c/{ids['token']}", params={"before": "garbage"})
    assert refused.status_code == 400, refused.text


@pytest.mark.e2e
def test_a_conversation_cursor_may_carry_a_time_zone(test_client, migrated_corpus, corpus_rows):
    ids = _sample_ids(corpus_rows, migrated_corpus)
    r = test_client.get(f"/api/reports/{ids['report_id']}/completions", headers=as_(migrated_corpus, "owner"),
                        params={"before": "2024-01-01T00:00:00Z"})
    assert r.status_code == 200, r.text
