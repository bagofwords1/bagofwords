"""The conversation page receives a create_data result's `saved_queries`.

The page reads tool results through a bounded per-tool summary
(persisted_summary.build_tool_context_summary); a field the summary drops
never reaches the card, whatever the tool stored.
"""
import uuid
from datetime import datetime

import pytest

pytestmark = pytest.mark.e2e

SAVED = [{
    "id": str(uuid.uuid4()), "title": "Code Issue And Withdraw", "mode": "snapshot",
    "refreshed_at": "2026-12-13T09:00:00+00:00", "params": None, "rows": 2,
}]


def _hdr(actor):
    return {"Authorization": f"Bearer {actor['token']}", "X-Organization-Id": str(actor["org_id"])}


def _create_data_results(test_client, actor, report_id):
    r = test_client.get(f"/api/reports/{report_id}/completions", headers=_hdr(actor))
    assert r.status_code == 200, r.text
    found = []

    def walk(node):
        if isinstance(node, dict):
            te = node.get("tool_execution")
            if isinstance(te, dict) and te.get("tool_name") == "create_data":
                found.append(te.get("result_json") or {})
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(r.json())
    return found


def test_the_card_gets_the_saved_queries_a_result_read(test_client, bootstrap_admin, seed_agent_executions):
    admin = bootstrap_admin(f"sq{uuid.uuid4().hex[:6]}")
    report_id = test_client.post("/api/reports", json={"title": "chat"}, headers=_hdr(admin)).json()["id"]
    seed_agent_executions(admin["org_id"], report_id, [{
        "user_id": admin["user_id"], "prompt": "codes issued in the last hour", "created_at": datetime.utcnow(),
        "decisions": [
            {"token_usage": {}, "tool": "create_data", "result_json": {"success": True, "stats": {"total_rows": 0}, "saved_queries": SAVED}},
            {"token_usage": {}, "tool": "create_data", "result_json": {"success": True, "stats": {"total_rows": 3}}},
        ],
    }])
    results = _create_data_results(test_client, admin, report_id)
    assert len(results) == 2, results
    assert [r.get("saved_queries") for r in results] in ([SAVED, None], [None, SAVED])
