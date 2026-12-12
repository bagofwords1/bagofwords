"""Routing belongs to the dynamic request, never the cached authoring prefix."""

from types import SimpleNamespace

from app.ai.agents.planner.artifact_ui_reference import UI_REFERENCE, page_example, planner_example
from app.ai.tools.implementations.create_artifact import CreateArtifactTool


def test_specific_intent_beats_field_inference_and_examples_are_isolated():
    data = [{"columns": [{"field": "cohort_id"}], "rows": [{"secret": "never include this"}]}]
    matrix = page_example("Analyze subscriptions", data)
    inventory = page_example("Searchable catalog", data)
    assert "UI.Matrix" in matrix and "UI.Explorer" not in matrix
    assert "UI.Explorer" in inventory and "UI.Matrix" not in inventory
    assert "never include" not in matrix + inventory
    assert "peaks" not in inventory + matrix
    assert page_example("Build a geography dashboard") == ""
    assert "peaks" in page_example("Illustrate a mountain report")


def test_planner_skips_unrelated_turns_existing_pages_and_disabled_kit(monkeypatch):
    request = SimpleNamespace(user_message="Create an inventory dashboard", active_artifact=None)
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "0")
    assert planner_example(request) == ""
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "1")
    assert "UI.Explorer" in planner_example(request)
    request.active_artifact = {"id": "legacy"}
    assert planner_example(request) == ""
    request.active_artifact = None
    request.user_message = "How many products do we have?"
    assert planner_example(request) == ""


def test_no_scenario_leaks_into_static_prompt():
    tool = CreateArtifactTool()
    common = tool._build_page_system_prompt(ui=True)
    assert "UI.Dashboard" in common
    assert "peaks" not in common and 'barField="stock"' not in common
    assert "UI.Dashboard" not in tool._build_page_system_prompt(ui=False)


def test_directions_respect_user_theme_and_schema():
    assert 'setTheme("meadow")' in page_example("A sales dashboard using Meadow")
    assert 'edition="display"' in page_example("Revenue dashboard for an office TV")
    assert "UI.monthChange" in page_example("Did revenue grow last month?")
    assert "UI.monthChange" in page_example("Crecimiento del mes pasado")
    categories = [{"columns": [{"field": "country"}, {"field": "revenue"}]}]
    assert "TrendChart" not in page_example("Sales dashboard", categories)
    categories[0]["columns"].append({"field": "posted_at", "dtype": "datetime"})
    assert "TrendChart" in page_example("Sales dashboard", categories)


def test_recovery_is_scoped_to_new_direct_children_with_explicit_data():
    from app.ai.tools.implementations._artifact_refs import normalize_page_code

    src = '<SectionCard viz={source}> <RankChart rows={derived} /></SectionCard>'
    fixed, notes = normalize_page_code(src, ui_version=1)
    assert notes and fixed == src.replace(" rows=", " viz={source} rows=")
    assert normalize_page_code(src) == (src, [])
    assert normalize_page_code(src, ui_version=1, previous_code=src) == (src, [])
    for page in (fixed, repr(src), "// " + src, src.replace(" rows", " viz={null} rows"),
                 src.replace(" rows", " {...props} rows"), src.replace(" rows={derived}", ""),
                 src.replace("<RankChart", "<div><RankChart").replace("/>", "/></div>")):
        assert normalize_page_code(page, ui_version=1) == (page, [])


def test_only_finish_exact_interrupted_mount():
    from app.ai.tools.implementations._artifact_refs import normalize_page_code

    src = """<script type="text/babel">
function App() {
  return <main/>
}
ReactDOM.createRoot(document.getElementById('root'))."""
    complete, notes = normalize_page_code(src, ui_version=1)
    assert notes and complete == src + "render(<App />);\n</script>"
    assert normalize_page_code(complete, ui_version=1) == (complete, [])
    assert normalize_page_code(src)[0] != complete
    assert normalize_page_code(src + "render(", ui_version=1)[0] != complete


def test_budget_line_exception_does_not_hide_unrelated_plain_charts():
    from app.ai.tools.implementations._artifact_refs import raw_chart_errors

    kit = {"runtime": {"version": 11, "ui_version": 1}}
    marker = "markLine:{label:{formatter:'$85k'}, data:[{yAxis: LIMIT}]}"
    chart = "<EChart option={{series:[{type:'bar', " + marker + "}]}}/>"
    assert not raw_chart_errors(chart, kit)
    assert raw_chart_errors(chart, {"runtime": {"version": 11}})
    for fake in ("", "/*" + marker + "*/", 'name:"' + marker + '"', "markLine:{}"):
        assert raw_chart_errors(chart + chart.replace(marker, fake), kit, previous_code=chart)


def test_truncated_script_feedback_rechecks_repair_and_respects_planner_budget(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from app.ai.tools.implementations._artifact_refs import INCOMPLETE_PAGE_HINT

    tool = CreateArtifactTool()
    partial = '<script type="text/babel">\nfunction App(){return <main'
    full = partial + '/>}\nReactDOM.createRoot(document.getElementById("root")).render(<App/>);</script>'
    repair = AsyncMock(return_value=full)
    preview = AsyncMock(side_effect=[(None, ["SyntaxError"])] * 2 + [("shot", [])])
    monkeypatch.setattr(tool, "_fix_code", repair)
    monkeypatch.setattr(tool, "_take_preview_screenshot", preview)
    monkeypatch.setattr(tool, "_build_thumbnail_html", lambda data, code, mode: code)

    async def run(budget):
        stream = tool._validate_and_repair_stream(
            partial, {"runtime": {"ui_version": 1}}, "page", {}, max_repairs=budget,
        )
        return [item async for item in stream][-1]

    assert not asyncio.run(run(0))["clean"]
    repair.assert_not_called()
    result = asyncio.run(run(1))
    assert result["clean"] and result["code"] == full and result["screenshot"] == "shot"
    repair.assert_awaited_once()
    assert INCOMPLETE_PAGE_HINT in repair.await_args.args[1]


def test_new_page_default_rebuild_and_rollback(monkeypatch):
    from app.services.artifact_ui import page_versions

    monkeypatch.delenv("BOW_ARTIFACT_UI_V1", raising=False)
    current = {"runtime_version": 11, "ui_version": 1}
    assert page_versions(11, None) == current
    assert page_versions(11, {}) == {"runtime_version": 11}
    assert page_versions(11, {"runtime_version": 10}, upgrade=True) == current
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "0")
    assert page_versions(11, None) == {"runtime_version": 11}
    assert page_versions(11, {"runtime_version": 10}, upgrade=True) == {"runtime_version": 11}
    assert page_versions(11, current) == current


def test_planner_contract_follows_saved_ui_after_rollback(monkeypatch):
    monkeypatch.delenv("BOW_ARTIFACT_UI_V1", raising=False)
    request = SimpleNamespace(user_message="A support dashboard", active_artifact=None)
    assert UI_REFERENCE in planner_example(request)
    request.user_message = "Rename the title"
    request.active_artifact = {"ui_version": 1}
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "0")
    assert planner_example(request) == UI_REFERENCE


def test_ambiguous_keywords_do_not_override_intent():
    assert 'edition="monitor"' in page_example("Support tickets dashboard for last month")
    assert 'edition="scorecard"' in page_example("Spend goals dashboard")
    assert 'edition="monitor"' in page_example("Support tickets explorer with gaps")
    assert page_example("Stock price dashboard") == ""
    assert page_example("Mom asked for a dashboard") == ""


def test_layout_hints_do_not_trigger_future_repairs():
    hint = "[ui-layout] add space"
    assert CreateArtifactTool.stored_render_errors([hint]) == []
    assert CreateArtifactTool.stored_render_errors([hint, "broken"]) == ["broken"]


def test_thumbnails_reject_unknown_zero_version(monkeypatch):
    import pytest
    from app.services import thumbnail_service

    monkeypatch.setattr(thumbnail_service, "get_inline_scripts", lambda mode: "")
    service = thumbnail_service.ThumbnailService()
    with pytest.raises(FileNotFoundError, match="UI version unavailable"):
        service._build_thumbnail_html("demo", None, None, "", [], ui_version=0)


def test_browser_bridge_preserves_legacy_source_and_current_precompile(monkeypatch):
    from starlette.responses import Response
    from app.services import artifact_precompile
    from app.services.artifact_ui import prepare_browser_page

    monkeypatch.setenv("BOW_ARTIFACT_PRECOMPILE", "1")
    monkeypatch.setattr(artifact_precompile, "get_cached", lambda code: "compiled")
    code = '<script type="text/babel">render()</script>'
    original = {"code": code, "ui_version": 1}
    for content, headers, needs_script in [
        ({"code": code}, {"sec-fetch-dest": "empty"}, False),
        (original, {}, False),
        (original, {"sec-fetch-dest": "empty", "x-artifact-ui": "1"}, False),
        (original, {"sec-fetch-dest": "empty"}, True),
    ]:
        page = SimpleNamespace(mode="page", content=content, compiled_js=None)
        prepare_browser_page(page, SimpleNamespace(headers=headers), Response())
        if needs_script:
            assert page.compiled_js is None
            assert page.content["code"].startswith('<script src="/libs/artifact-ui-v1.js?')
        else:
            assert page.compiled_js == "compiled"
            assert page.content["code"] == code
        assert content["code"] == code
