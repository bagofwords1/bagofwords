"""create_data refuses the built-in BOW source outside authorized training.

The run's clients carry a ``bow`` client only when the user may read BOW's own
data (training mode with the permission). A call that names ``builtin:bow``
without it must end the tool with a FORBIDDEN error event - before any code is
generated or run - rather than crash the stream.
"""
import asyncio

import pytest

from app.ai.tools.implementations.create_data import CreateDataTool


def _events(tool_input, runtime_ctx):
    async def _collect():
        return [e async for e in CreateDataTool().run_stream(tool_input, runtime_ctx)]

    return asyncio.run(_collect())


def _input(tables):
    return {
        "title": "Agent run history",
        "interpreted_prompt": "List recent runs",
        "tables_by_source": [{"data_source_id": "builtin:bow", "tables": tables}],
    }


@pytest.mark.parametrize("tables", [["runs"], ["runs", "users"]])
@pytest.mark.parametrize("clients", [{}, {"warehouse": object()}])
def test_bow_tables_without_a_bow_client_end_in_a_forbidden_error(tables, clients):
    # A file in context lets the tool proceed past table resolution without a
    # schema builder, which is all this guard needs.
    runtime_ctx = {"ds_clients": clients, "excel_files": [object()]}

    events = _events(_input(tables), runtime_ctx)

    assert events[-1].type == "tool.error"
    assert events[-1].payload["code"] == "FORBIDDEN"
    assert not any(e.type == "tool.end" for e in events)
