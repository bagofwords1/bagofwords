"""Unit tests for PowerBIClient.

Covers:
- Workspace filter parsing and matching (names, IDs, case-insensitivity)
- list_workspaces filtering and early-stop behavior
- test_connection probe classification by HTTP layer:
    * 200            -> success
    * engine error   -> success (query access proven; e.g. empty model)
    * 401/403        -> permission failure
    * 404            -> skipped, next dataset probed
- Multi-dataset probing (one empty/system model can't fail the test)
- _request retry/backoff on 429
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from app.data_sources.clients.powerbi_client import PowerBIClient


def _mk_client(workspaces: str = None) -> PowerBIClient:
    """Client with a pre-set token so connect() never hits the network."""
    c = PowerBIClient(
        tenant_id="t", client_id="c", client_secret="s",
        access_token="tok", workspaces=workspaces,
    )
    c._http = MagicMock()
    return c


def _resp(status: int, payload=None, headers=None, text: str = ""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    r.headers = headers or {}
    r.text = text or (json.dumps(payload) if payload else "")
    return r


EMPTY_MODEL_ERROR = {
    "error": {
        "code": "DatasetExecuteQueriesError",
        "pbi.error": {
            "code": "DatasetExecuteQueriesError",
            "details": [
                {"code": "DetailsMessage",
                 "detail": {"type": 1, "value": "DAX Evaluate queries work only on databases which have at least one table."}},
            ],
        },
    }
}


# ---------- Workspace filter ---------- #


class TestWorkspaceFilter:


    def test_list_workspaces_applies_filter(self):
        c = _mk_client(workspaces="Sales")
        page = {
            "value": [
                {"id": "1", "name": "Sales", "type": "Workspace"},
                {"id": "2", "name": "Finance", "type": "Workspace"},
            ]
        }
        c._http.request.return_value = _resp(200, page)
        out = c.list_workspaces()
        assert [w["name"] for w in out] == ["Sales"]


# ---------- test_connection classification ---------- #


def _wire_probe(c: PowerBIClient, workspaces, datasets_by_ws, probe_responses):
    """Wire mocks: list_workspaces/list_datasets return fixtures, executeQueries
    returns probe_responses in order."""
    c.list_workspaces = MagicMock(return_value=workspaces)
    c.list_datasets = MagicMock(side_effect=lambda ws_id: datasets_by_ws.get(ws_id, []))
    c._request = MagicMock(side_effect=probe_responses)


WS = [{"id": "ws1", "name": "Sales"}]
DS = {"ws1": [{"id": "d1", "name": "Model1"}, {"id": "d2", "name": "Model2"}]}


class TestTestConnection:

    def test_empty_model_passes_with_warning(self):
        """The exact production bug: an empty model must NOT fail the test —
        an engine-level error proves query access works."""
        c = _mk_client()
        _wire_probe(c, WS, DS, [
            _resp(400, EMPTY_MODEL_ERROR),
            _resp(400, EMPTY_MODEL_ERROR),
        ])
        out = c.test_connection()
        assert out["success"] is True
        assert "Query access verified" in out["message"]


    def test_404_skipped_then_success(self):
        c = _mk_client()
        _wire_probe(c, WS, DS, [_resp(404), _resp(200, {"results": []})])
        out = c.test_connection()
        assert out["success"] is True

    def test_no_workspaces_with_filter_names_the_filter(self):
        c = _mk_client(workspaces="DoesNotExist")
        c.list_workspaces = MagicMock(return_value=[])
        out = c.test_connection()
        assert out["success"] is False
        assert "DoesNotExist" in out["message"]

    def test_no_datasets_fails(self):
        c = _mk_client()
        _wire_probe(c, WS, {"ws1": []}, [])
        out = c.test_connection()
        assert out["success"] is False
        assert "no datasets" in out["message"]

    def test_probe_budget_respected(self):
        c = _mk_client()
        many = {"ws1": [{"id": f"d{i}", "name": f"M{i}"} for i in range(c.MAX_PROBE_DATASETS + 10)]}
        _wire_probe(c, WS, many, [_resp(404)] * (c.MAX_PROBE_DATASETS + 10))
        out = c.test_connection()
        # No catalog attached, so nothing beyond the workspace walk is probed.
        assert c._request.call_count == c.MAX_PROBE_DATASETS
        assert out["success"] is False


    def test_all_404_still_checks_the_known_catalog(self):
        """Viewer somewhere + Build on the connection's own model is the normal
        delegated shape. The workspace walk sees only the Viewer models (404);
        the catalog probe must be consulted before failing the user."""
        c = _mk_client()
        c.attach_table_metadata([{
            "name": "Shared/Orders",
            "metadata_json": {"powerbi": {
                "datasetId": "ds-shared", "workspaceId": "ws-x",
                "workspaceName": "Elsewhere", "datasetName": "Shared", "tableName": "Orders",
            }},
        }])
        _wire_probe(c, WS, DS, [_resp(404), _resp(404), _resp(200, {"results": []})])
        out = c.test_connection()
        assert out["success"] is True
        assert "Shared" in out["message"]
        # The third call is the tenant-level catalog probe, not a workspace one.
        assert "/datasets/ds-shared/executeQueries" in c._request.call_args_list[2].args[1]


# ---------- _request retry ---------- #


# ---------- execute_query dataset resolution ---------- #


PBI_META = {
    "powerbi": {
        "datasetId": "d5000001-0000-4000-8000-000000000001",
        "workspaceId": "e5000001-0000-4000-8000-000000000001",
        "workspaceName": "Sales",
        "datasetName": "SalesModel",
        "tableName": "Customers",
    }
}


class TestExecuteQueryResolution:
    """table_name -> (dataset_id, workspace_id) must resolve from the attached
    persisted metadata (a dict lookup) — NOT a live tenant re-crawl — and the
    failure message must steer the model to the schema table name, never to
    asking the user for a GUID."""

    def _client_with_map(self):
        c = _mk_client()
        c.attach_table_metadata([
            {"name": "SalesModel/Customers", "metadata_json": PBI_META},
            {"name": "SalesModel/Orders", "metadata_json": {
                "powerbi": {**PBI_META["powerbi"], "tableName": "Orders"}
            }},
            # Rows without powerbi metadata (e.g. other connectors) are ignored
            {"name": "other", "metadata_json": {"schema": "public"}},
        ])
        return c


    def test_falls_back_to_live_discovery_when_no_map_was_attached(self):
        """A bare client (no platform-attached activation map) still resolves
        by live discovery — e.g. direct/scripted use outside an agent."""
        c = _mk_client()
        from app.ai.prompt_formatters import Table
        live = Table(name="NewModel/Things", columns=[], pks=[], fks=[], is_active=True,
                     metadata_json={"powerbi": {"datasetId": _DS_GUID, "workspaceId": _WS_GUID}})
        c.get_schemas = MagicMock(return_value=[live])
        c._execute_dax_internal = MagicMock(return_value="df")
        c.execute_query("EVALUATE Things", "NewModel/Things")
        args = c._execute_dax_internal.call_args[0]
        assert (args[0], args[1]) == (_WS_GUID, _DS_GUID)

    def test_no_live_discovery_for_name_outside_attached_map(self):
        """Once the platform attached the activated-table map, a name outside
        it is a table the agent manager did not activate: no live crawl may
        resolve it, and the error steers back to the activated tables."""
        c = self._client_with_map()
        c.get_schemas = MagicMock(side_effect=AssertionError("live discovery must not run"))
        c._execute_dax_internal = MagicMock(return_value="df")
        with pytest.raises(ValueError) as ei:
            c.execute_query("EVALUATE Things", "NewModel/Things")
        assert "NewModel/Things" in str(ei.value)
        assert "SalesModel/Customers" in str(ei.value)
        c._execute_dax_internal.assert_not_called()


    def test_missing_target_error_forbids_asking_user(self):
        c = self._client_with_map()
        with pytest.raises(ValueError) as ei:
            c.execute_query("EVALUATE X")
        msg = str(ei.value)
        assert "Do not ask the user" in msg
        assert "dataset_id is required" not in msg

    def test_empty_query_still_rejected(self):
        c = self._client_with_map()
        with pytest.raises(ValueError):
            c.execute_query("", "SalesModel/Customers")


class TestCleanDaxColumns:
    """executeQueries returns '[Measure]' and 'Table[Column]' headers; both
    must unwrap to bare column names (the old str.strip("[]") left
    'Sales[Region]' as 'Sales[Region')."""


    def test_collision_keeps_qualified_names(self):
        # Same bare column from two tables: unwrapping would create duplicate
        # DataFrame columns, so keep them qualified (dot notation).
        assert PowerBIClient._clean_dax_columns(
            ["Customers[Name]", "Products[Name]"]
        ) == ["Customers.Name", "Products.Name"]


# ---------- Internal column filtering ---------- #


# The well-known GUID of the hidden Vertipaq row-number column present in
# every tabular model (and returned by COLUMNSTATISTICS for each table).
ROWNUMBER_COL = "RowNumber-2662979B-1795-4F74-8F37-6A1BA80593DB"


class TestInternalColumnFiltering:
    """COLUMNSTATISTICS() leaks the internal 'RowNumber-<GUID>' column of every
    table. If it reaches the indexed schema the LLM treats it as a real column
    and generates DAX the engine rejects (production failure on the built-in
    'Usage Metrics Report' model, which is introspected via the
    COLUMNSTATISTICS fallback)."""


    def test_table_with_only_internal_columns_is_dropped(self):
        import pandas as pd
        c = _mk_client()
        c._execute_dax_internal = MagicMock(return_value=pd.DataFrame([
            {"Table Name": "Ghost", "Column Name": ROWNUMBER_COL},
        ]))
        tables, _, reason = c._get_tables_via_column_stats_with_reason("ws", "ds")
        assert tables == []
        assert reason is not None


    def test_dax_guide_teaches_bounded_queries(self):
        """Every DAX query is a live evaluation serialized over REST, so the
        guide must lead with aggregation / TOPN and never show an unbounded
        `EVALUATE <table>` as an example - models copy the first pattern they
        see, and a full scan of a fact table is the slow query in the field."""
        c = _mk_client()
        guide = c.system_prompt()
        assert "### Query Cost and Performance" in guide
        assert "TOPN(100, Customers)" in guide
        assert "SELECTCOLUMNS" in guide
        # No example line is a bare, unbounded table scan.
        bare = [
            ln for ln in guide.splitlines()
            if ln.strip().startswith("EVALUATE ")
            and "(" not in ln
            and "<" not in ln  # the `EVALUATE <table_expression>` pattern placeholder
        ]
        assert bare == [], bare
        # Measures-first guidance sits with the performance rules, and the
        # INFO.VIEW.* family is framed as a last resort, not an exploration step.
        perf = guide.split("### Query Cost and Performance", 1)[1].split("### Key DAX Syntax Rules", 1)[0]
        assert "[Measure Name]" in perf
        assert "never as a default exploration step" in guide


# ---------- Incremental discovery (prior_tables) ---------- #


def _prior_entry(dataset_id, table_name, cols=("Id", "Amount")):
    return {
        "columns": [{"name": c, "dtype": "unknown"} for c in cols],
        "pks": [], "fks": [],
        "metadata_json": {"powerbi": {"datasetId": dataset_id, "tableName": table_name}},
    }


def _wire_discovery(c, datasets, introspected_tables):
    """Mock the tenant: one workspace with `datasets`; live introspection
    returns `introspected_tables` (dict ds_id -> tables list) and records calls."""
    c.list_workspaces = MagicMock(return_value=[{"id": "ws1", "name": "WS"}])
    c.list_datasets = MagicMock(return_value=datasets)
    c.list_reports = MagicMock(return_value=[])
    c._batch_admin_scan = MagicMock(return_value={})
    calls = []

    def introspect(ws_id, ds_id):
        calls.append(ds_id)
        return introspected_tables.get(ds_id, []), [], None if introspected_tables.get(ds_id) else "empty"

    c.get_dataset_tables_with_reason = MagicMock(side_effect=introspect)
    return calls


class TestIncrementalDiscovery:
    """With `prior_tables`, get_schemas must only introspect datasets that are
    NOT already in the indexed catalog — per-dataset COLUMNSTATISTICS is
    executeQueries-rate-limited (~120/user/min), so re-reading hundreds of
    known models made every Reload/sign-in take minutes."""


    def test_vanished_dataset_dropped(self):
        c = _mk_client()
        _wire_discovery(c, [{"id": "d1", "name": "Sales"}], {})
        out = c.get_schemas(prior_tables={
            "Sales/Orders": _prior_entry("d1", "Orders"),
            "Gone/Old": _prior_entry("d-gone", "Old"),
        })
        assert [t.name for t in out] == ["Sales/Orders"]

    def test_prior_entry_without_columns_is_reintrospected(self):
        c = _mk_client()
        calls = _wire_discovery(
            c,
            [{"id": "d1", "name": "Sales"}],
            {"d1": [{"name": "Orders", "columns": [{"name": "Id", "dataType": "Int64"}]}]},
        )
        out = c.get_schemas(prior_tables={"Sales/Orders": _prior_entry("d1", "Orders", cols=())})
        assert calls == ["d1"]
        assert [t.name for t in out] == ["Sales/Orders"]

    def test_no_prior_tables_introspects_everything(self):
        c = _mk_client()
        calls = _wire_discovery(
            c,
            [{"id": "d1", "name": "Sales"}],
            {"d1": [{"name": "Orders", "columns": [{"name": "Id", "dataType": "Int64"}]}]},
        )
        c.get_schemas()
        assert calls == ["d1"]


class TestGeneratedDateTableRelationships:
    """A relationship may not name a table the catalog refuses to emit.

    Power BI creates a hidden `LocalDateTable_<guid>` per date column. The table
    lists have always excluded them; the three relationship producers did not,
    so an edge survived to a table that appears nowhere in the agent's schema —
    rendered as `foreign key (Close Date) references
    deals2/LocalDateTable_fb22216f-...(Date)`, an instruction to join something
    that cannot be seen or queried in DAX.

    Observed on a live tenant: 2 of 14 edges, both on date columns, which is
    exactly the join an agent reaches for on a time-series question. Each
    producer is covered separately because the bug was that they disagreed.
    """

    GUID = "fb22216f-60fb-4bfc-9c86-a7dd14f19579"

    def test_model_metadata_path_drops_the_edge(self):
        import pandas as pd

        c = _mk_client()
        local_date = f"LocalDateTable_{self.GUID}"
        c._execute_dax_internal = MagicMock(return_value=pd.DataFrame([
            {"Tbl": "Opportunities", "Kind": "C", "Name": "Close Date", "Info1": "dateTime", "Flag": 0},
            {"Tbl": "Opportunities", "Kind": "C", "Name": "Company", "Info1": "string", "Flag": 0},
            {"Tbl": "Accounts", "Kind": "C", "Name": "Company", "Info1": "string", "Flag": 0},
            # The generated date table and the edge into it.
            {"Tbl": local_date, "Kind": "C", "Name": "Date", "Info1": "dateTime", "Flag": 1},
            {"Tbl": "Opportunities", "Kind": "R", "Name": "Close Date", "Info1": local_date, "Info2": "Date", "Flag": 1},
            # A real relationship, which must survive.
            {"Tbl": "Opportunities", "Kind": "R", "Name": "Company", "Info1": "Accounts", "Info2": "Company", "Flag": 1},
        ]))

        tables, relationships, reason = c._get_model_metadata_via_dax("ws", "ds")

        assert reason is None
        emitted = {t["name"] for t in tables}
        assert local_date not in emitted
        assert [r["toTable"] for r in relationships] == ["Accounts"]

    def test_dax_fallback_path_drops_the_edge(self):
        import pandas as pd

        c = _mk_client()
        c._execute_dax_internal = MagicMock(return_value=pd.DataFrame([
            {"FromTable": "Opportunities", "FromColumn": "Close Date",
             "ToTable": f"LocalDateTable_{self.GUID}", "ToColumn": "Date", "IsActive": True},
            {"FromTable": "Opportunities", "FromColumn": "Company",
             "ToTable": "Accounts", "ToColumn": "Company", "IsActive": True},
        ]))

        relationships = c._get_relationships_via_dax("ws", "ds")

        assert [r["toTable"] for r in relationships] == ["Accounts"]

    def test_admin_scan_path_drops_the_edge(self):
        c = _mk_client()

        _, relationships = c._parse_admin_scan_tables({
            "tables": [{"name": "Opportunities", "columns": [{"name": "Close Date"}]}],
            "relationships": [
                {"fromTable": "Opportunities", "fromColumn": "Close Date",
                 "toTable": f"DateTableTemplate_{self.GUID}", "toColumn": "Date"},
                {"fromTable": "Opportunities", "fromColumn": "Company",
                 "toTable": "Accounts", "toColumn": "Company"},
            ],
        })

        assert [r["toTable"] for r in relationships] == ["Accounts"]


class TestActivationEnforcement:
    """Activation is per `Dataset/Table`, but DAX addresses a whole dataset.
    With the NOT-activated rows attached, execute_query refuses both a
    non-activated target and a DAX body that reaches a non-activated sibling
    table of an activated target's dataset."""

    def _client(self):
        c = _mk_client()
        c.attach_table_metadata([
            {"name": "SalesModel/Customers", "metadata_json": PBI_META},
        ])
        c.attach_blocked_table_metadata([
            {"name": "SalesModel/Orders", "metadata_json": {
                "powerbi": {**PBI_META["powerbi"], "tableName": "Orders"}}},
            {"name": "SalesModel/Date Table", "metadata_json": {
                "powerbi": {**PBI_META["powerbi"], "tableName": "Date Table"}}},
            {"name": "HRModel/Employees", "metadata_json": {
                "powerbi": {"datasetId": "d5000002-0000-4000-8000-000000000002", "workspaceId": "e5000001-0000-4000-8000-000000000001",
                             "datasetName": "HRModel", "tableName": "Employees"}}},
        ])
        c.get_schemas = MagicMock(side_effect=AssertionError("live discovery must not run"))
        c._execute_dax_internal = MagicMock(return_value="df")
        return c


    def test_non_activated_internal_name_is_refused(self):
        c = self._client()
        with pytest.raises(ValueError, match="not activated"):
            c.execute_query("EVALUATE Orders", "Orders")
        c._execute_dax_internal.assert_not_called()


    @pytest.mark.parametrize("dax", [
        "EVALUATE Orders",
        "EVALUATE SUMMARIZE(Orders, Orders[Region])",
        "EVALUATE\nSUMMARIZECOLUMNS(Customers[Name], \"n\", COUNTROWS(Orders))",
        "EVALUATE FILTER(Customers, RELATED(Orders[Amount]) > 1)",
        "EVALUATE 'Date Table'",
        "EVALUATE ADDCOLUMNS(Customers, \"d\", CALCULATE(MAX('Date Table'[Date])))",
        "evaluate orders",
        # query clauses after the table reference
        "EVALUATE Orders ORDER BY [Id]",
        "EVALUATE Orders ORDER BY Orders[Id] DESC START AT 10",
        "EVALUATE\n  Orders\nORDER BY\n  [Id]",
        "EVALUATE TOPN(5, Orders) ORDER BY [Amount]",
        # DEFINE block
        "DEFINE VAR __n = COUNTROWS(Orders)\nEVALUATE ROW(\"n\", __n)",
        "DEFINE MEASURE Orders[Total] = SUM(Orders[Amount])\nEVALUATE ROW(\"t\", [Total])",
        # reference outside a comment still counts
        "EVALUATE Orders // count them",
        "/* header */ EVALUATE 'Date Table'",
        # spacing / escaped quote
        "EVALUATE  'Date Table'  ORDER BY 'Date Table'[Date]",
    ])
    def test_dax_body_reaching_non_activated_sibling_is_refused(self, dax):
        c = self._client()
        with pytest.raises(ValueError) as ei:
            c.execute_query(dax, "SalesModel/Customers")
        assert "not activated" in str(ei.value)
        assert "SalesModel/Customers" in str(ei.value)
        c._execute_dax_internal.assert_not_called()


# ---------- dataset and workspace ids are GUIDs before any URL ---------- #

_WS_GUID = "1b2c3d4e-5f60-4a7b-8c9d-0e1f2a3b4c5d"
_DS_GUID = "A0B1C2D3-E4F5-4A6B-9C8D-7E6F5A4B3C2D"


class TestDatasetIdsAreGuids:
    """The ids are placed in the executeQueries URL path, so each must be a
    GUID before the client builds a URL or asks for a token."""

    @staticmethod
    def _client():
        c = _mk_client()
        c._http.request.return_value = _resp(200, {"results": [{"tables": [{"rows": [{"[n]": 1}]}]}]})
        c._http.request.return_value.content = b"{}"
        return c

    @staticmethod
    def _refused(call, c):
        from app.ai.code_execution.sql_guard import ReadOnlyViolation

        error = None
        try:
            call()
        except Exception as exc:  # noqa: BLE001 - the type is asserted below
            error = exc
        sent = [call.args[:2] for call in c._http.request.call_args_list]
        assert sent == [], f"request sent: {sent!r}"
        assert isinstance(error, ReadOnlyViolation), f"not refused: {error!r}"

    @pytest.mark.parametrize("dataset_id, workspace_id", [
        ("ds-x", _WS_GUID),
        (_DS_GUID, "ws-x"),
        (_DS_GUID + "/executeQueries?x=", _WS_GUID),
        (_DS_GUID, _WS_GUID + "/datasets/" + _DS_GUID + "/refreshes?x="),
        ("../" + _DS_GUID, None),
        (_DS_GUID + "\n", _WS_GUID),
        (_DS_GUID.replace("-", ""), _WS_GUID),
        (_DS_GUID, ""),
    ])
    def test_non_guid_id_refused_in_execute_query(self, dataset_id, workspace_id):
        c = self._client()
        self._refused(lambda: c.execute_query("EVALUATE T", dataset_id=dataset_id, workspace_id=workspace_id), c)
