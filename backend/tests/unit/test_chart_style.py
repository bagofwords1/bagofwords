"""The look the user asked for (create_data `style`) in the stored chart view."""
import pytest

from app.ai.tools.implementations.create_data import (
    apply_chart_style, build_view_from_data_model, sanitize_chart_style,
)
from app.ai.tools.schemas.create_data import CreateDataInput
from app.schemas.view_schema import ViewSchema


def _style(style):
    return CreateDataInput(title="t", interpreted_prompt="p", style=style).style


def _styled_view(chart_type, style):
    dm = {"type": chart_type, "series": [{"name": "Sales", "key": "region", "value": "sales"}]}
    payload = build_view_from_data_model(dm, title="t").model_dump(exclude_none=True)
    apply_chart_style(payload, sanitize_chart_style(_style(style))[0])
    # What is stored is what the schema keeps.
    return ViewSchema(**payload).model_dump(exclude_none=True)["view"]


@pytest.mark.parametrize("chart_type", ["bar_chart", "line_chart", "area_chart", "pie_chart"])
def test_colors_are_stored_with_the_chart(chart_type):
    view = _styled_view(chart_type, {"colors": ["green", "#ABC"], "value_colors": {"North": "#DC2626"}})
    assert view["palette"]["custom"] == ["#008000", "#aabbcc"]
    assert view["valueColors"] == {"North": "#dc2626"}


@pytest.mark.parametrize("orientation,horizontal", [("horizontal", True), ("vertical", False)])
def test_orientation_applies_to_bars_only(orientation, horizontal):
    view = _styled_view("bar_chart", {"orientation": orientation, "show_values": False})
    assert (view["orientation"], view["horizontal"], view["showValues"]) == (orientation, horizontal, False)
    assert "orientation" not in _styled_view("line_chart", {"orientation": orientation})


def test_a_chart_without_a_style_is_unchanged():
    view = _styled_view("bar_chart", None)
    assert not {"valueColors", "showValues", "orientation"} & set(view)
    assert "custom" not in view["palette"]


@pytest.mark.parametrize("bad", ["not json", 7, [], {"colors": 3, "orientation": "diagonal", "show_values": "maybe"}])
def test_a_malformed_style_never_fails_the_query(bad):
    assert _style(bad) is None


def test_invalid_colors_are_reported_and_the_rest_kept():
    fields, skipped = sanitize_chart_style(_style('{"colors": ["#16a34a", "url(x)"], "value_colors": {"A": "nope"}}'))
    assert fields == {"colors": ["#16a34a"]}
    assert skipped == ["url(x)", "A: nope"]
