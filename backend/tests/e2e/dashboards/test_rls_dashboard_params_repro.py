"""A dashboard filter on a connection with access rules, end to end.

Reproduces a customer report: adding a multi-select `logistic_company` filter
to an existing dashboard query on a connection with access rules failed with
"Refused by access rules: FIELD isn't supported on a connection with access
rules."

1. The builder: add_parameter rewrites the saved query the way its prompt
   asks for an optional list filter, `(:p IS NULL OR col IN :p)` with
   `params={...}`, and runs it once with the defaults (None). Only the
   rewrite model is faked; the run goes through the real code executor,
   parameter renderer and access-rule compiler against a SQLite file.
2. The reader: that code, as a published dashboard copy, run by another
   member with their own filter values through /api/d/{id}/queries/{q}/run.
   Every answer stays inside the reader's grants.
"""
import asyncio
import sqlite3
import uuid

import pytest
from sqlalchemy import text

from app.ai.llm.types import TextDeltaEvent
from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

NAME = "RLS orders"
BASE_SQL = "SELECT logistic_company, SUM(amount) AS total FROM orders GROUP BY logistic_company ORDER BY logistic_company"
FILTERED_SQL = ("SELECT logistic_company, SUM(amount) AS total FROM orders "
                "WHERE (:logistic_company IS NULL OR logistic_company IN :logistic_company) "
                "GROUP BY logistic_company ORDER BY logistic_company")
BASE_CODE = f"def generate_df(ds_clients, excel_files):\n    df = ds_clients[{NAME!r}].execute_query({BASE_SQL!r})\n    return df\n"
# What add_parameter's prompt asks of the rewrite for an optional list parameter.
FILTERED_CODE = (
    "def generate_df(ds_clients, excel_files, params):\n"
    f"    df = ds_clients[{NAME!r}].execute_query({FILTERED_SQL!r}, "
    "params={'logistic_company': params['logistic_company']})\n"
    "    return df\n"
)
PARAM = {"name": "logistic_company", "type": "list", "label": "Logistic company", "default": None,
         "required": False, "source": "input", "identity_binding": None, "options": None,
         "options_source": None, "strict_options": False}


class _FakeRewrite:
    def __init__(self, *args, **kwargs):
        pass

    async def inference_stream_v2(self, **kwargs):
        yield TextDeltaEvent(text=f"```python\n{FILTERED_CODE}```")


def _rows(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


@pytest.fixture
def protected_orders(migrated_corpus, corpus_rows, create_data_source, tmp_path):
    """A SQLite connection whose access rule gives the member company 101 and
    the owner companies 101 and 202."""
    corpus = migrated_corpus
    owner, member = corpus.cast.people["owner"], corpus.cast.people["member"]
    file = tmp_path / "orders.db"
    with sqlite3.connect(file) as db:
        db.executescript("""
            CREATE TABLE orders(company TEXT, logistic_company TEXT, amount INTEGER);
            INSERT INTO orders VALUES ('101','111',1),('101','222',2),('101','333',4),('202','111',8),('202','444',16);
            CREATE TABLE grants(employee TEXT, company TEXT);
        """)
        db.executemany("INSERT INTO grants VALUES (?,?)",
                       [(member.email, "101"), (owner.email, "101"), (owner.email, "202")])
    source = create_data_source(name=NAME, type="sqlite", config={"database": str(file)},
                                user_token=corpus.cast.people["admin"].token, org_id=corpus.cast.org_id)
    corpus_rows.update("data_sources", source["id"], is_public=True)
    cid = source["connections"][0]["id"]
    known = _rows(corpus_rows, "SELECT id FROM connection_tables WHERE connection_id=:c AND name='orders'", c=cid)
    table_id = known[0]["id"] if known else corpus_rows.insert(
        "connection_tables", connection_id=cid, name="orders", pks=[], fks=[], no_rows=4,
        columns=[{"name": "company", "dtype": "varchar"}, {"name": "logistic_company", "dtype": "varchar"},
                 {"name": "amount", "dtype": "int"}])
    linked = _rows(corpus_rows, "SELECT id FROM datasource_tables WHERE datasource_id=:d AND connection_table_id=:t",
                   d=source["id"], t=table_id)
    if linked:
        corpus_rows.update("datasource_tables", linked[0]["id"], is_active=True)
    else:
        corpus_rows.insert("datasource_tables", datasource_id=source["id"], connection_table_id=table_id,
                           name="orders", is_active=True)
    corpus_rows.update("connections", cid, active_company_policy={
        "reader_source": "verified_email", "grants_table": "grants", "employee_column": "employee",
        "company_column": "company", "tables": [{"table": "orders", "company_column": "company"}]})
    for person in (owner, member):
        corpus_rows.update("users", person.user_id, is_verified=True)
    return source


async def _add_parameter(org_id, user_id, report_id):
    from app.ai.tools.implementations.add_parameter import AddParameterTool
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.query import Query
    from app.models.report import Report
    from app.models.step import Step
    from app.models.user import User
    from app.models.visualization import Visualization
    from app.models.widget import Widget

    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        widget = Widget(title="Orders", slug=f"w-{suffix}", report_id=report_id)
        db.add(widget)
        await db.flush()
        query = Query(title="Orders by logistic company", report_id=report_id, widget_id=widget.id,
                      organization_id=report.organization_id, user_id=report.user_id, parameters=[])
        db.add(query)
        await db.flush()
        step = Step(title="Orders", slug=f"s-{suffix}", status="success", widget_id=widget.id,
                    query_id=query.id, code=BASE_CODE, data={"rows": [], "columns": []})
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        db.add(Visualization(title="Orders", status="success", report_id=report_id, query_id=query.id,
                             view={"type": "table"}))
        await db.commit()
        qid = str(query.id)

    async with async_session_maker() as db:
        context = {"db": db, "organization": await db.get(Organization, org_id),
                   "user": await db.get(User, user_id), "report": await db.get(Report, report_id)}
        events = [e async for e in AddParameterTool().run_stream(
            {"query_id": qid, "parameter": PARAM, "column": "logistic_company"}, context)]
    return events[-1].payload["output"]


@pytest.mark.e2e
def test_builder_adds_a_multi_select_filter(migrated_corpus, test_client, create_report, protected_orders, monkeypatch):
    monkeypatch.setattr("app.ai.tools.implementations.add_parameter.LLM", _FakeRewrite)
    corpus = migrated_corpus
    owner = corpus.cast.people["owner"]
    report = create_report(title="Orders", user_token=owner.token, org_id=corpus.cast.org_id,
                           data_sources=[protected_orders["id"]])
    out = asyncio.run(_add_parameter(corpus.cast.org_id, owner.user_id, report["id"]))
    print("\nadd_parameter output:", out)
    assert out["success"] is True, out.get("error")
    # Defaults (None = everything the owner may see): 111 (1+8), 222, 333, 444.
    assert out["row_count"] == 4


@pytest.mark.e2e
@pytest.mark.parametrize("value, expected", [
    (None, [("111", 1), ("222", 2), ("333", 4)]),
    ([], [("111", 1), ("222", 2), ("333", 4)]),
    (["111", "222"], [("111", 1), ("222", 2)]),
    (["111"], [("111", 1)]),
])
def test_reader_filters_inside_their_grants(migrated_corpus, corpus_rows, test_client, protected_orders, value, expected):
    corpus = migrated_corpus
    aid = own(corpus_rows, corpus, "refs_in_code/dash")
    release = publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    copy = _rows(corpus_rows, "SELECT q.id, s.id AS step FROM queries q JOIN steps s ON s.id = q.default_step_id "
                              "WHERE q.artifact_release_id = :r AND q.deleted_at IS NULL", r=release)[0]
    # The published copy of the query add_parameter produced, on the protected source.
    corpus_rows.update("steps", copy["step"], code=FILTERED_CODE)
    corpus_rows.update("queries", copy["id"], parameters=[PARAM])
    corpus_rows.insert("artifact_release_data_source_association", artifact_release_id=release,
                       data_source_id=protected_orders["id"])
    response = test_client.post(f"/api/d/{aid}/queries/{copy['id']}/run", headers=as_(corpus, "member"),
                                json={"params": {"logistic_company": value}})
    print("\nreader run:", response.status_code, response.text[:600])
    assert response.status_code == 200, response.text
    body = response.json()
    rows = [(r["logistic_company"], r["total"]) for r in body["data"]["rows"]]
    # Company 202's orders (111: 8, 444: 16) never reach the member.
    assert rows == expected, body


OPTIONS_SQL = "SELECT DISTINCT logistic_company FROM orders ORDER BY logistic_company"
OPTIONS_CODE = f"def generate_df(ds_clients, excel_files):\n    return ds_clients[{NAME!r}].execute_query({OPTIONS_SQL!r})\n"


@pytest.mark.e2e
def test_filter_options_are_the_readers_own(migrated_corpus, corpus_rows, test_client, protected_orders):
    """The dropdown's option query is a copy like any chart: the reader gets
    the options their grants allow, never the publisher's snapshot."""
    corpus = migrated_corpus
    aid = own(corpus_rows, corpus, "refs_in_code/dash")
    release = publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    copies = _rows(corpus_rows, "SELECT q.id, s.id AS step FROM queries q JOIN steps s ON s.id = q.default_step_id "
                                "WHERE q.artifact_release_id = :r AND q.deleted_at IS NULL ORDER BY q.id", r=release)
    assert len(copies) >= 2, copies
    filtered, options = copies[0], copies[1]
    # The publisher's snapshot of the options: what the owner's grants show.
    owner_options = {"rows": [{"logistic_company": v} for v in ("111", "222", "333", "444")],
                     "columns": [{"field": "logistic_company"}]}
    corpus_rows.update("steps", options["step"], code=OPTIONS_CODE, data=owner_options)
    corpus_rows.update("queries", options["id"], parameters=[])
    spec = {**PARAM, "options_source": {"query_id": options["id"], "value_column": "logistic_company",
                                        "label_column": "logistic_company"}}
    corpus_rows.update("steps", filtered["step"], code=FILTERED_CODE)
    corpus_rows.update("queries", filtered["id"], parameters=[spec])
    corpus_rows.insert("artifact_release_data_source_association", artifact_release_id=release,
                       data_source_id=protected_orders["id"])
    headers = as_(corpus, "member")

    def options_seen():
        listed = test_client.get(f"/api/d/{aid}/queries_with_steps", headers=headers)
        assert listed.status_code == 200, listed.text
        step = {q["id"]: q["default_step"] for q in listed.json()}[options["id"]]
        return step, sorted(r["logistic_company"] for r in (step.get("data") or {}).get("rows") or [])

    before, seen = options_seen()
    print("\noptions before the reader's run:", seen, {k: before.get(k) for k in ("status", "snapshot_withheld")})
    assert "444" not in seen
    ran = test_client.post(f"/api/d/{aid}/run", headers=headers)
    print("reader run:", ran.status_code, ran.text[:300])
    assert ran.status_code == 200, ran.text
    after, seen = options_seen()
    print("options after the reader's run:", seen)
    assert seen == ["111", "222", "333"]
    # Choosing a listed option filters inside the grants.
    chosen = test_client.post(f"/api/d/{aid}/queries/{filtered['id']}/run", headers=headers,
                              json={"params": {"logistic_company": ["111"]}})
    assert [(r["logistic_company"], r["total"]) for r in chosen.json()["data"]["rows"]] == [("111", 1)]
