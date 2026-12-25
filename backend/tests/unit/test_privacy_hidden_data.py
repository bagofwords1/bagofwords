"""With "Allow LLM to see data" off, no raw cell value reaches the model through
history, compaction, the previous-queries context, a code retry, or the
write_csv and visualization-profile observations; with it on, nothing changes.

Every leak is checked with a sentinel cell (an SSN) that must be absent with
the setting off, while the structure (columns, row counts, references,
parameters, date ranges, safe aggregates) stays.
"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from app.ai.code_execution.code_execution import format_execution_failure
from app.ai.context.builders.message_context_builder import _compaction_observation_text
from app.ai.context.builders.query_context_builder import QueryContextBuilder
from app.ai.context.hidden_data import hide_data_for_replay
from app.ai.data_visibility import redact_error_text
from app.ai.persisted_summary import TOOL_CONTEXT_KIND_FIELD, TOOL_CONTEXT_OBSERVATION_KIND
from app.ai.tools.implementations.create_artifact import CreateArtifactTool

SSN = "078-05-1120"

# describe()-style stats: top/min/max are verbatim cells; mean/count are not.
STATS = {
    "total_rows": 2,
    "column_info": {
        "ssn": {"dtype": "object", "count": 2, "unique": 2, "top": SSN},
        "amount": {"dtype": "float64", "count": 2, "mean": 5.0, "min": 1.0, "max": 9.0},
        "day": {"dtype": "datetime64[ns]", "count": 2, "min": "2026-01-01", "max": "2026-01-31"},
    },
}

# Stored summaries as each tool writes them (context_summary_json), with a
# sentinel captured while data was still visible.
SUMMARIES = {
    "read_file": {"version": 2, "success": True, "file_name": "people.csv", "row_count": 2,
                  "rows_shown": 2, "csv": f"name,ssn\nJane,{SSN}\n", "text": f"Jane {SSN}"},
    "write_csv": {"version": 2, "success": True, "file_id": "f1", "row_count": 2, "columns": ["name", "ssn"],
                  "data_preview": {"columns": [{"field": "name"}, {"field": "ssn"}], "row_count": 2,
                                   "rows": [{"name": "Jane", "ssn": SSN}]},
                  "stats": STATS},
    "inspect_data": {"summary": "Inspection finished for: who is Jane", "success": True,
                     "details": f"   name          ssn\n0  Jane  {SSN}", "code": "print(df.head())"},
    "describe_entity": {"summary": "Described entity.", "entity_id": "e1", "title": "People",
                        "data_preview": {"columns": [{"field": "ssn"}], "row_count": 2,
                                         "rows": [{"ssn": SSN}]},
                        "data_profile": {"head_rows": [{"ssn": SSN}]},
                        "stats": STATS, "parameters": [{"name": "region", "type": "string"}]},
    "read_artifact": {"summary": "Read artifact", "artifact_id": "a1",
                      "visualization_profiles": [{
                          "id": "v1", "query_id": "q1", "row_count": 2,
                          "columns": [{"field": "ssn", "dtype": "object", "min": SSN, "max": SSN},
                                      {"field": "day", "dtype": "datetime64[ns]",
                                       "min": "2026-01-01", "max": "2026-01-31"}],
                          "sample_rows": [{"ssn": SSN}],
                          "column_stats": {"amount": {"min": 1.0, "max": 9.0}},
                      }]},
    # An older record with no purpose-built shape: rows nested anywhere.
    "legacy_tool": {"success": True, "result": {"data": {"rows": [{"ssn": SSN}], "row_count": 2}}},
}


def _execution(tool_name, summary, *, envelope=False):
    body = ({"version": 2, TOOL_CONTEXT_KIND_FIELD: TOOL_CONTEXT_OBSERVATION_KIND, "observation": summary}
            if envelope else summary)
    return SimpleNamespace(tool_name=tool_name, context_summary_json=body, result_json=None,
                           result_summary=summary.get("summary"), error_message=None)


@pytest.mark.parametrize("tool_name", sorted(SUMMARIES))
def test_replay_hides_every_cell_and_keeps_the_structure(tool_name):
    summary = SUMMARIES[tool_name]
    before = copy.deepcopy(summary)
    hidden = hide_data_for_replay(summary, tool_name)
    text = json.dumps(hidden)
    assert SSN not in text
    assert summary == before, "the stored summary is never changed"
    for key in ("row_count", "file_id", "entity_id", "artifact_id", "query_id", "parameters"):
        if key in json.dumps(before):
            assert key in text, key


def test_compaction_text_hides_what_it_captured_while_data_was_visible():
    execution = _execution("describe_entity", SUMMARIES["describe_entity"], envelope=True)
    assert SSN in _compaction_observation_text(execution)
    assert SSN in _compaction_observation_text(execution, True)
    assert SSN not in _compaction_observation_text(execution, False)


def test_previous_queries_context_gates_stats_when_previews_are_off():
    builder = QueryContextBuilder.__new__(QueryContextBuilder)
    step = {"id": "s1", "title": "People", "info": STATS, "columns": [{"field": "ssn"}]}
    query = {"id": "q1", "title": "People"}
    hidden = builder._build_query_observation(query, step, [], include_data_preview=False)
    assert SSN not in json.dumps(hidden.stats) and hidden.row_count == 2
    shown = builder._build_query_observation(query, step, [], include_data_preview=True)
    assert SSN in json.dumps(shown.stats)


def _Settings(allowed):
    """Real organization settings with "Allow LLM to see data" on or off and
    every other setting at its default."""
    from app.models.organization_settings import OrganizationSettings

    return OrganizationSettings(config={"allow_llm_see_data": {
        "name": "Allow LLM to see data", "description": "", "value": allowed}})


def test_visualization_profile_min_max_only_for_dates_when_hidden():
    viz = {"id": "v1", "columns": [{"field": "ssn"}, {"field": "day"}], "rows": [{"ssn": SSN, "day": "2026-01-01"}],
           "column_info": {"ssn": {"dtype": "object", "min": SSN, "max": SSN},
                           "day": {"dtype": "datetime64[ns]", "min": "2026-01-01", "max": "2026-01-31"}}}
    hidden = CreateArtifactTool._build_viz_profile(None, viz, False)
    assert SSN not in json.dumps(hidden)
    assert hidden["columns"][1]["min"] == "2026-01-01"
    shown = CreateArtifactTool._build_viz_profile(None, viz, True)
    assert shown["columns"][0]["min"] == SSN


def test_list_receipts_keep_their_ids_and_lose_their_keys():
    body = {"summary": "Saved 2 rows", "list_name": "Leads", "inserted": 1, "updated": 1,
            "rows": [{"row_id": "r1", "key": SSN, "action": "inserted"}, {"row_id": "r2", "key": None, "action": "updated"}]}
    hidden = hide_data_for_replay(body, "submit_list")
    assert hidden["rows"] == [{"row_id": "r1", "action": "inserted"}, {"row_id": "r2", "action": "updated"}]
    assert SSN not in json.dumps(hidden)


CELL = "alice@acme.com"


def _driver_errors():
    """Real driver errors that quote the cell, as a failed query raises them."""
    import psycopg2.errors
    import sqlalchemy.exc

    bad_text = psycopg2.errors.InvalidTextRepresentation(f'invalid input syntax for type integer: "{CELL}"')
    yield bad_text
    yield sqlalchemy.exc.DataError("SELECT email::int FROM people", {}, bad_text)
    snowflake = type("ProgrammingError", (Exception,), {})
    yield snowflake(f"100038 (22018): Numeric value '{CELL}' is not recognized")
    bad_request = type("BadRequest", (Exception,), {})
    yield bad_request(f"400 Bad int64 value: {CELL}")
    yield KeyError(CELL)


@pytest.mark.parametrize("exc", list(_driver_errors()), ids=["psycopg", "sqlalchemy-wrapped", "snowflake", "bigquery", "key-error"])
def test_a_driver_error_that_quotes_a_cell_is_cut(exc):
    message = f"Execution error: {exc}"
    assert CELL in format_execution_failure(exc, message)
    hidden = format_execution_failure(exc, message, False)
    assert CELL not in hidden and "hidden>" in hidden
    assert CELL not in redact_error_text(str(exc), type(exc).__name__)


def test_replay_cuts_error_text_recorded_while_data_was_visible():
    raw = f'(psycopg2.errors.InvalidTextRepresentation) invalid input syntax for type integer: "{CELL}"'
    observation = {
        "success": False, "terminal_execution_error": True, "final_answer": raw,
        "error": {"type": "infrastructure_failure", "message": f"Execution error: {raw}",
                  "detail": raw, "db_message": raw, "failed_sql": "SELECT email::int FROM people"},
        "retry_summary": {"attempts": 2, "last_error_message": raw},
        "query_timings": [{"sql": "SELECT email::int FROM people", "error": raw}],
    }
    for body in (observation, {"observation": observation}):
        hidden = hide_data_for_replay(body, "create_data")
        assert CELL not in json.dumps(hidden)
        assert "invalid input syntax for type integer" in json.dumps(hidden)
        assert "SELECT email::int FROM people" in json.dumps(hidden)


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False], ids=["visible", "hidden"])
async def test_write_csv_run_shows_the_model_cells_only_when_allowed(tmp_path, monkeypatch, allowed):
    """Through the tool's public stream (fake coder and DB, as in
    test_write_csv_output.py): the observation follows the setting; the
    output the UI renders keeps the rows either way."""
    import os

    from app.ai.tools.implementations import write_csv as write_csv_module

    code = (
        "def generate_df(ds_clients, excel_files):\n"
        f"    return pd.DataFrame({{'name': ['Jane', 'Joe'], 'ssn': ['{SSN}', '219-09-9999']}})\n"
    )

    class _Coder:
        def __init__(self, **_kwargs):
            pass

        async def generate_transform_code(self, **_kwargs):
            return code

    class _Db:
        def add(self, obj):
            obj.id = obj.id or "file-1"

        async def flush(self):
            pass

        async def execute(self, *_args, **_kwargs):
            pass

    async def _no_audit(*_args, **_kwargs):
        pass

    monkeypatch.chdir(tmp_path)
    os.makedirs(os.path.join("uploads", "files"))
    monkeypatch.setattr("app.ai.agents.coder.coder.Coder", _Coder)
    monkeypatch.setattr(write_csv_module, "log_tool_audit", _no_audit)
    runtime_ctx = {"settings": _Settings(allowed), "db": _Db(), "ds_clients": {}, "excel_files": []}
    events = [e async for e in write_csv_module.WriteCsvTool().run_stream(
        {"user_prompt": "People", "title": "People"}, runtime_ctx)]
    end = events[-1].payload
    assert end["output"]["success"], end["output"].get("error_message")
    assert SSN in json.dumps(end["output"], default=str)
    assert (SSN in json.dumps(end["observation"], default=str)) is allowed
    assert end["observation"]["row_count"] == 2
