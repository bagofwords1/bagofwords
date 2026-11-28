"""Only verified data dependencies and structural layout can cross viewer boundaries."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services import protected_dashboard as dashboards


def test_only_chart_and_column_doc_tokens_are_shared():
    viz = str(uuid4())
    chart = "{{viz:" + viz + "}}"
    assert dashboards._layout(f"::: columns\n::: col\n{chart}\n:::\n:::", [viz])
    assert not dashboards._layout(chart + "\nOther company's revenue", [viz])
    assert not dashboards._layout("<script>0</script>" + chart, [viz])
    assert not dashboards._layout(chart, [str(uuid4())])


def test_entity_dependency_is_an_exact_reference():
    entity_id = str(uuid4())
    code = f"def generate_df(ds_clients, excel_files):\n    return load_entity('{entity_id}')"
    assert dashboards.entity_reference(code) == entity_id
    assert dashboards.entity_reference(code + ".head(1)") is None
    assert dashboards.entity_reference(code.replace(entity_id, "Sales")) is None


@pytest.mark.asyncio
async def test_reader_rows_refresh_and_never_use_publisher_data(monkeypatch):
    from app.services import dashboard_runs
    from app.services.entity_service import EntityService
    from app.services.query_service import QueryService

    viewer = SimpleNamespace(id="reader")
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id="org")))
    binding = {"connection_id": "protected"}
    entity = SimpleNamespace(deleted_at=None, status="published", protected_read=binding)
    monkeypatch.setattr(dashboard_runs, "run_identity", AsyncMock(return_value=("viewer", viewer)))
    monkeypatch.setattr(dashboard_runs, "release_data_sources", AsyncMock(return_value=[]))
    monkeypatch.setattr(QueryService, "_resolve_identity_for", AsyncMock(return_value=None))
    monkeypatch.setattr(EntityService, "get_entity", AsyncMock(return_value=entity))
    grids = [{"columns": [{"field": "company"}], "rows": rows} for rows in ([{"company": 202}], [])]
    read = AsyncMock(side_effect=[{"data": grid} for grid in grids])
    monkeypatch.setattr(EntityService, "run_entity_for_user", read)
    release = SimpleNamespace(organization_id="org", viewer_layout={
        "queries": {"q": {"step": "s", "entity": "e", "binding": binding, "params": []}},
        "charts": [{"viz": "v", "query": "q", "kind": "table", "fields": {}}],
    })
    for grid in grids:
        rows = await dashboards.query_rows(db, object(), release, viewer, query_id="q")
        assert rows[0]["default_step"]["data"] == grid
    assert read.await_count == 2
    entity.protected_read = {"connection_id": "replacement"}
    with pytest.raises(Exception) as refused:
        await dashboards.query_rows(db, object(), release, viewer, query_id="q")
    assert refused.value.status_code == 404 and read.await_count == 2


@pytest.mark.asyncio
async def test_required_dashboard_input_does_not_replay_saved_rows(monkeypatch):
    from app.services import dashboard_runs
    from app.services.query_service import QueryService

    reader = SimpleNamespace(id="reader")
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id="org")))
    monkeypatch.setattr(dashboard_runs, "run_identity", AsyncMock(return_value=("viewer", reader)))
    monkeypatch.setattr(dashboard_runs, "release_data_sources", AsyncMock(return_value=[]))
    monkeypatch.setattr(QueryService, "_resolve_identity_for", AsyncMock(return_value=None))
    release = SimpleNamespace(organization_id="org", viewer_layout={
        "queries": {"q": {"step": "s", "params": [
            {"name": "minimum", "type": "number", "required": True, "source": "input"},
        ]}}, "charts": [],
    })
    result, = await dashboards.query_rows(db, object(), release, reader, query_id="q")
    assert result["default_step"]["data"]["rows"] == []
    assert result["default_step"]["data"]["info"]["needs_input"] == ["minimum"]


@pytest.mark.asyncio
async def test_hidden_chart_does_not_hide_independent_queries(monkeypatch):
    from app.services import dashboard_runs
    from app.services.entity_service import EntityService
    from app.services.query_service import QueryService

    reader = SimpleNamespace(id="reader")
    binding = {"connection_id": "conn"}
    entity = SimpleNamespace(deleted_at=None, status="published", protected_read=binding)
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id="org")))
    monkeypatch.setattr(dashboard_runs, "run_identity", AsyncMock(return_value=("viewer", reader)))
    monkeypatch.setattr(dashboard_runs, "release_data_sources", AsyncMock(return_value=[]))
    monkeypatch.setattr(QueryService, "_resolve_identity_for", AsyncMock(return_value=None))
    monkeypatch.setattr(EntityService, "get_entity", AsyncMock(return_value=entity))
    grid = {"columns": [{"field": "count"}], "rows": [{"count": 12}]}
    monkeypatch.setattr(EntityService, "run_entity_for_user", AsyncMock(return_value={"data": grid}))
    recipe = {"step": "s", "entity": "e", "binding": binding, "params": []}
    release = SimpleNamespace(organization_id="org", viewer_layout={
        "queries": {"restricted": recipe, "dependent": {"step": "d", "upstream": "restricted", "params": []},
                    "independent": recipe},
        "charts": [{"query": "restricted", "viz": "a", "kind": "bar_chart", "fields": {"y": "salary"}},
                   {"query": "independent", "viz": "b", "kind": "table", "fields": {}}],
    })
    rows = await dashboards.query_rows(db, object(), release, reader)
    assert "salary" not in str(rows)
    steps = {row["id"]: row["default_step"] for row in rows}
    for key in ("restricted", "dependent"):
        assert steps[key]["snapshot_withheld"] and steps[key]["data"]["rows"] == []
    assert steps["independent"]["data"] == grid
