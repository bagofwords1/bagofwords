"""inspect_data keeps what the inspection code printed.

The inspection prompt tells the coder that "the print() output is the primary
deliverable" and that generate_df may return the frame *or None*. Two things
used to lose that output on the way back to the planner:

1. The executor treated a None / non-DataFrame return as a soft failure even
   for inspection, discarded the attempt (its printed rows included) and
   regenerated. On the default two-attempt budget this either burnt a retry
   (backend log: ``rows=None`` then ``rows=1``) or failed the whole inspection
   on correct SQL ("Inspection failed for: ...").
2. After a retry, the tool kept whichever log was *longer* — the streamed
   retry-feedback text or the final attempt's stdout. The retry feedback is
   long, so the observation showed only "Code executed but returned None ..."
   and the planner concluded nothing had come back.

Real code execution (the subprocess sandbox) against a real SQLite file; only
the LLM is scripted.
"""
import sqlite3

import pytest

from app.ai.agents.coder.coder import Coder
from app.ai.llm.types import TextDeltaEvent
from app.ai.tools.implementations import inspect_data as inspect_data_module
from app.ai.tools.implementations.inspect_data import InspectDataTool
from app.data_sources.clients.sqlite_client import SqliteClient

CLIENT_KEY = "Sales Agent:sqlite-1"

PRINTS_AND_RETURNS_NONE = f'''def generate_df(ds_clients, excel_files):
    df = ds_clients["{CLIENT_KEY}"].execute_query("SELECT region, amount FROM orders ORDER BY region LIMIT 3")
    print(df.head(3))
    print("distinct regions:", sorted(df["region"].unique()))
    return None
'''

PRINTS_AND_RETURNS_DICT = f'''def generate_df(ds_clients, excel_files):
    orders = ds_clients["{CLIENT_KEY}"].execute_query("SELECT region, amount FROM orders ORDER BY region LIMIT 3")
    print(orders.head(3))
    print("distinct regions:", sorted(orders["region"].unique()))
    return {{"orders": orders}}
'''

FAILS = f'''def generate_df(ds_clients, excel_files):
    return ds_clients["{CLIENT_KEY}"].execute_query("SELECT no_such_column FROM orders LIMIT 3")
'''

PRINTS_AND_RETURNS_FRAME = f'''def generate_df(ds_clients, excel_files):
    df = ds_clients["{CLIENT_KEY}"].execute_query("SELECT region, amount FROM orders ORDER BY region LIMIT 3")
    print(df.head(3))
    print("distinct regions:", sorted(df["region"].unique()))
    return df
'''

RETURNS_FRAME_SILENTLY = f'''def generate_df(ds_clients, excel_files):
    return ds_clients["{CLIENT_KEY}"].execute_query("SELECT region, amount FROM orders ORDER BY region LIMIT 3")
'''

NEVER_QUERIES = '''def generate_df(ds_clients, excel_files):
    print("nothing to inspect")
    return None
'''


class _ScriptedLLM:
    """Stands in for the provider: answers each codegen call with the next script."""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.prompts = []

    async def inference_stream_v2(self, messages, **kwargs):
        self.prompts.append(messages[0].content)
        yield TextDeltaEvent(text=self.scripts[min(len(self.prompts), len(self.scripts)) - 1])


@pytest.fixture
def sales_client(tmp_path):
    path = tmp_path / "sales.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE orders (region TEXT, amount INTEGER)")
        db.executemany("INSERT INTO orders VALUES (?, ?)", [("east", 10), ("north", 20), ("west", 30)])
    return SqliteClient(database=str(path))


def _scripted_coder(monkeypatch, scripts):
    llm = _ScriptedLLM(scripts)

    class ScriptedCoder(Coder):
        def __init__(self, **kwargs):  # the real __init__ builds a live provider
            self.llm = llm
            self.organization_settings = None
            self.enable_llm_see_data = True
            self.instruction_context_builder = None
            self.context_hub = None
            self.reasoning_callback = None
            self.reasoning_effort = None

    monkeypatch.setattr(inspect_data_module, "Coder", ScriptedCoder)
    return llm


async def _inspect(client):
    events = [event async for event in InspectDataTool().run_stream(
        {"user_prompt": "Check the regions in orders"},
        {"ds_clients": {CLIENT_KEY: client}, "excel_files": []},
    )]
    return events[-1].payload


@pytest.mark.asyncio
@pytest.mark.parametrize("script", [PRINTS_AND_RETURNS_NONE, PRINTS_AND_RETURNS_DICT], ids=["none", "dict"])
async def test_printed_inspection_is_the_result_even_without_a_returned_frame(monkeypatch, sales_client, script):
    llm = _scripted_coder(monkeypatch, [script])

    payload = await _inspect(sales_client)

    observation = payload["observation"]
    assert observation["success"] is True
    assert len(llm.prompts) == 1, "a printed inspection must not be thrown away and regenerated"
    for value in ("east", "north", "west", "distinct regions"):
        assert value in observation["details"]
    assert "returned None or an empty DataFrame" not in observation["details"]
    assert "north" in payload["output"]["execution_log"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [PRINTS_AND_RETURNS_FRAME, PRINTS_AND_RETURNS_NONE], ids=["frame", "none"])
async def test_after_a_failed_attempt_the_observation_carries_the_retrys_output(monkeypatch, sales_client, retry):
    llm = _scripted_coder(monkeypatch, [FAILS, retry])

    payload = await _inspect(sales_client)

    observation = payload["observation"]
    assert len(llm.prompts) == 2
    assert observation["success"] is True
    for value in ("east", "north", "west", "distinct regions"):
        assert value in observation["details"]
    assert "north" in payload["output"]["execution_log"]


@pytest.mark.asyncio
async def test_a_returned_frame_reaches_the_planner_when_nothing_was_printed(monkeypatch, sales_client):
    _scripted_coder(monkeypatch, [RETURNS_FRAME_SILENTLY])

    observation = (await _inspect(sales_client))["observation"]

    assert observation["success"] is True
    for value in ("region", "east", "north", "west"):
        assert value in observation["details"]


@pytest.mark.asyncio
async def test_stub_code_that_never_queries_is_still_retried(monkeypatch, sales_client):
    llm = _scripted_coder(monkeypatch, [NEVER_QUERIES, PRINTS_AND_RETURNS_FRAME])

    observation = (await _inspect(sales_client))["observation"]

    assert len(llm.prompts) == 2, "a stub that never touched the data source must still be regenerated"
    assert "returned None or an empty DataFrame" in llm.prompts[1]
    assert observation["success"] is True
    assert "north" in observation["details"]
