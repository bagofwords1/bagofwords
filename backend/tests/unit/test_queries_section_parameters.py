"""<queries> advertises each query's declared parameters.

Without this the planner cannot tell that an in-report query takes VALUES —
it would have to spend a read_query call to find out, and would reach for
create_data instead of run_query. <entities> has always rendered its params
for describe_entity; this is the same affordance for the report's own queries.

Run:
    cd backend && uv run pytest tests/unit/test_queries_section_parameters.py -v
"""
from app.ai.context.sections.queries_section import QueriesSection, QueryObservation


def _section(parameters):
    return QueriesSection(items=[QueryObservation(
        query_id="q1", query_title="Revenue by region",
        row_count=3, column_names=["region", "revenue"],
        parameters=parameters,
    )]).render()


def test_required_and_default_are_surfaced():
    xml = _section([
        {"name": "year", "type": "number", "source": "input", "required": True},
        {"name": "region", "type": "string", "source": "input", "default": "US"},
    ])
    assert 'name="year"' in xml and 'required="true"' in xml
    assert 'default="US"' in xml


def test_rows_without_a_name_are_skipped_not_fatal():
    xml = _section([{"name": "region", "type": "string"}, {"no_name": 1}])
    assert 'name="region"' in xml
    assert xml.count("<param ") == 1
