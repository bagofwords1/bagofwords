"""What GET /api/c/{token} serves for the data tools' code and rows.

The cards of a shared conversation render code and rows from the Step a tool
made. A viewer without a session cannot fetch it, so the payload must carry it,
under the same rules as a published report: anonymous readers see the code, a
signed-in reader is held to their role, and rows withheld from a reader take
their code with them.
"""
import json
import uuid

import pytest
from sqlalchemy import select

from app.dependencies import async_session_maker
from app.models.agent_execution import AgentExecution
from app.models.completion import Completion
from app.models.completion_block import CompletionBlock
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.tool_execution import ToolExecution
from app.models.visualization import Visualization
from app.services.report_service import ReportService
from tests.e2e.test_html_export_offline import REGIONS, _seed
from tests.e2e.test_public_output_parity import IDENTITY_PARAMS, _owner
from tests.e2e.test_public_queries_with_steps import _readers

pytestmark = pytest.mark.e2e

STEP_CODE = "SELECT region, amount FROM step_source"
INSPECT_CODE = "SELECT DISTINCT region FROM inspect_source"
ENTITY_CODE = "SELECT region FROM entity_source"
ATTEMPT_CODE = "SELECT broken FROM attempt_source"
SOURCES = ("step_source", "inspect_source", "entity_source", "attempt_source")


async def _share(parameters=None, rows=None, include=True, answer=None):
    """A shared conversation whose reply ran the data tools. Direct DB writes:
    no API produces tool executions without running an LLM."""
    report_id, _ = await _seed(parameters=parameters)
    token = f"tok-{uuid.uuid4().hex}"
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        report.conversation_visibility = "public"
        report.conversation_share_token = token
        report.conversation_include_data = include
        query = (await db.execute(select(Query).where(Query.report_id == report_id))).scalars().first()
        viz = (await db.execute(select(Visualization).where(Visualization.query_id == query.id))).scalars().first()
        step = await db.get(Step, query.default_step_id)
        step.code = STEP_CODE
        if rows is not None:
            step.data = {"rows": rows, "columns": [{"field": "region"}]}
        reply = Completion(prompt={"content": "internal", "response_locale": "he"}, status="success", role="system", report_id=report_id, turn_index=0)
        db.add(reply)
        await db.flush()
        ae = AgentExecution(completion_id=reply.id, organization_id=report.organization_id,
                            report_id=report_id, status="success")
        db.add(ae)
        await db.flush()
        calls = [
            ("create_data", step.id, {
                "success": True, "query_id": str(query.id), "code": STEP_CODE,
                "errors": [[ATTEMPT_CODE, "no such column"]],
                "data_preview": {"rows": [{"region": REGIONS[0]}], "columns": [{"field": "region"}]},
                "query_timings": [{"index": 0, "query_ms": 5, "sql": STEP_CODE}],
            }),
            ("describe_entity", step.id, {
                "success": True, "title": "Regions", "code": ENTITY_CODE, "step_id": str(step.id),
                "data_profile": {"row_count": 1, "head_rows": [{"region": REGIONS[0]}]},
                "errors": ["could not refresh"],
            }),
            ("inspect_data", None, {"success": True, "code": INSPECT_CODE, "execution_log": "3 regions"}),
        ]
        for i, (name, step_id, result) in enumerate(calls):
            te = ToolExecution(
                agent_execution_id=ae.id, tool_name=name, arguments_json={"title": name},
                status="success", success=True, result_json=result, created_step_id=step_id,
                artifact_refs_json={"visualizations": [str(viz.id)]} if step_id else None,
            )
            db.add(te)
            await db.flush()
            db.add(CompletionBlock(
                completion_id=reply.id, agent_execution_id=ae.id, source_type="tool",
                tool_execution_id=te.id, block_index=i, title=name, status="completed",
            ))
        if answer:
            db.add(CompletionBlock(
                completion_id=reply.id, agent_execution_id=ae.id, source_type="decision",
                block_index=len(calls), title="answer", status="completed", content=answer.format(viz=viz.id),
            ))
        await db.commit()
    return report_id, token


async def _read(token, user=None):
    async with async_session_maker() as db:
        payload = await ReportService().get_public_conversation(db, token, user=user)
    blocks = [b for c in payload["completions"] for b in c["completion_blocks"]]
    return payload, {b["tool_execution"]["tool_name"]: b["tool_execution"] for b in blocks if b.get("tool_execution")}


@pytest.mark.asyncio
async def test_anonymous_viewer_gets_code_and_rows():
    _, token = await _share()
    payload, tools = await _read(token)

    assert payload["can_view_code"] is True
    for name in ("create_data", "describe_entity"):
        step = tools[name]["created_step"]
        assert step["code"] == STEP_CODE
        assert [r["region"] for r in step["data"]["rows"]] == list(REGIONS)
        assert tools[name]["created_visualizations"][0]["view"]["type"] == "bar_chart"
    assert tools["describe_entity"]["result_json"]["code"] == ENTITY_CODE
    assert tools["inspect_data"]["result_json"]["code"] == INSPECT_CODE
    assert tools["inspect_data"]["result_json"]["execution_log"]
    json.dumps(payload)


@pytest.mark.asyncio
async def test_signed_in_viewer_without_view_code_gets_rows_but_no_code():
    report_id, token = await _share()
    # Holds no role in the sharing organization, hence no view_code there.
    outsider = (await _readers(report_id))["outsider"]
    payload, tools = await _read(token, outsider)

    assert payload["can_view_code"] is False
    text = json.dumps(payload)
    assert not [s for s in SOURCES if s in text]
    assert tools["create_data"]["created_step"]["data"]["rows"]
    assert tools["inspect_data"]["result_json"]["execution_log"]
    # Plain messages, not code: the card's failed state depends on them.
    assert tools["describe_entity"]["result_json"]["errors"]


@pytest.mark.asyncio
async def test_rows_withheld_from_a_viewer_take_their_code_with_them():
    report_id, token = await _share(parameters=IDENTITY_PARAMS)
    _, tools = await _read(token)
    for name in ("create_data", "describe_entity"):
        text = json.dumps(tools[name])
        assert tools[name]["created_step"]["snapshot_withheld"] is True
        assert not [r for r in REGIONS if r in text]
        assert not [s for s in SOURCES if s in text]

    _, own = await _read(token, await _owner(report_id))
    assert own["create_data"]["created_step"]["data"]["rows"]


@pytest.mark.asyncio
async def test_large_results_ship_as_a_marked_preview():
    total = 500
    _, token = await _share(rows=[{"region": f"r{i}"} for i in range(total)])
    _, tools = await _read(token)
    data = tools["create_data"]["created_step"]["data"]
    assert 0 < len(data["rows"]) < total
    assert data["truncated"] is True
    assert data["total_rows"] == total


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["anonymous", "owner"])
async def test_link_shared_without_code_and_data_carries_neither(reader):
    report_id, token = await _share(include=False)
    payload, tools = await _read(token, await _owner(report_id) if reader == "owner" else None)

    assert payload["include_data"] is False and payload["can_view_code"] is False
    text = json.dumps(payload)
    assert not [s for s in (*SOURCES, *REGIONS, "3 regions") if s in text]
    # The steps are still listed, by name and status.
    assert set(tools) == {"create_data", "describe_entity", "inspect_data"}
    assert all(t["status"] == "success" for t in tools.values())


@pytest.mark.asyncio
async def test_a_chart_the_answer_shows_keeps_its_rows_without_code():
    _, token = await _share(include=False, answer="Here it is.\n\n{{{{show:{viz}}}}}")
    payload, tools = await _read(token)
    assert tools["create_data"]["result_json"]["data_preview"]["rows"]
    text = json.dumps(payload)
    assert not [s for s in SOURCES if s in text]


def _set_sharing(test_client, report_id, headers, **body):
    r = test_client.put(f"/api/reports/{report_id}/visibility/conversation", headers=headers, json=body)
    assert r.status_code == 200, r.text
    stored = test_client.get(f"/api/reports/{report_id}", headers=headers).json()["conversation_include_data"]
    assert r.json()["conversation_include_data"] == stored
    return stored


def test_code_and_data_default_follows_the_audience_and_an_explicit_choice_wins(
    test_client, create_user, login_user, whoami, create_report,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    rid = create_report(title="Shared", user_token=token, org_id=org_id, data_sources=[])["id"]

    assert _set_sharing(test_client, rid, headers, visibility="internal") is True
    # Colleagues had it; anyone with the link must not get it silently.
    assert _set_sharing(test_client, rid, headers, visibility="public") is False
    assert _set_sharing(test_client, rid, headers, visibility="public", include_code_data=True) is True
    # Re-saving the same audience changes nothing.
    assert _set_sharing(test_client, rid, headers, visibility="public") is True
    assert _set_sharing(test_client, rid, headers, visibility="none") is True
    assert _set_sharing(test_client, rid, headers, visibility="public") is False
    assert _set_sharing(test_client, rid, headers, visibility="internal", include_code_data=False) is False


@pytest.mark.asyncio
async def test_reply_carries_its_language_and_nothing_else_of_its_prompt():
    _, token = await _share()
    payload, _ = await _read(token)
    assert [c["prompt"] for c in payload["completions"] if c["role"] == "system"] == [{"response_locale": "he"}]
