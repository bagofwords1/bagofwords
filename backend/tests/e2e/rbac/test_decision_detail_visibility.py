"""Who can read what an organization's own checks asked, how each one scored
and which model answered: the people who write them, on every surface.

An agent manager reads the runs on their agents, but gets of a decision step
only its public side (app/core/decision_visibility.py). That must hold where
the chat queries monitoring data (the BOW source) and on the diagnosis page,
not only in the conversation: otherwise the rules can be read, and probed,
from there. An admin gets the full record on the same surfaces.
"""
import uuid
from datetime import datetime, timedelta

import pytest

from tests.e2e.rbac.test_bow_chat_lookup import _service

pytestmark = pytest.mark.e2e

NOW = datetime.utcnow().replace(microsecond=0)


@pytest.fixture
def world(bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource, create_report,
          seed_agent_executions, rollup_agent_executions):
    from app.ai import custom_decisions as cd
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    ds = sqlite_data_source(name=f"agent-{uuid.uuid4().hex[:4]}", user_token=admin["token"], org_id=org_id)
    manager = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                   principal_id=manager["user_id"], permissions=["manage"], user_token=admin["token"], org_id=org_id)
    report = create_report(title="Checked", user_token=admin["token"], org_id=org_id, data_sources=[ds["id"]])

    secret, model = f"hiddenrule{uuid.uuid4().hex[:6]}", f"Decider {uuid.uuid4().hex[:6]}"
    shown = f"shownrule{uuid.uuid4().hex[:6]}"
    rules = [cd.CustomDecision(id="s", question=f"Is it about {secret}?", action=cd.ACTION_BLOCK),
             cd.CustomDecision(id="t", question=f"Is it about {shown}?", action=cd.ACTION_TELL, show=True)]
    results = cd.outcomes(rules, {f"custom_{n}": {"type": "predicate", "probability": 0.9731} for n in range(2)})
    record = {**cd.to_json(results, cd.blocking(results), None, {r.id: cd.Answerer(model, "decision") for r in rules}),
              "decision": cd.DECISION_CUSTOM, "latency_ms": 120}
    run_id, = seed_agent_executions(org_id, report["id"], [dict(
        user_id=admin["user_id"], prompt="tell me", created_at=NOW - timedelta(hours=2), status="success", tools=[
            {"name": "decide", "kind": "decision", "action": cd.DECISION_CUSTOM, "result_json": record,
             "summary": cd.summary(results)},
            {"name": "execute_mcp", "result_json": {"message": "plain result"}, "summary": "plain summary"},
        ])])
    rollup_agent_executions()
    return {"org_id": org_id, "admin": admin, "manager": manager, "run": run_id,
            "secret": secret, "shown": shown, "model": model}


def _rows(world, actor, query, columns):
    return _service(world, actor, {"dataset": "tool_calls", "query": query, "columns": columns})


def _decision(rows):
    return rows[rows.tool == "decide"].iloc[0]


def test_a_manager_reads_only_the_public_side_of_a_check_from_the_chat(world):
    q, cols = f"run_id:{world['run']}", ["tool", "output", "output_preview"]
    row = _decision(_rows(world, "manager", q, cols))
    text = f"{row.output} {row.output_preview}"
    for hidden in (world["secret"], world["model"], "0.97", "probability", "answer", "latency_ms"):
        assert hidden not in text, hidden
    assert world["shown"] in row.output, "a check marked to show is not a secret"
    other = _rows(world, "manager", q, cols)
    assert "plain result" in other[other.tool == "execute_mcp"].iloc[0].output


def test_an_admin_reads_the_whole_record_from_the_chat(world):
    row = _decision(_rows(world, "admin", f"run_id:{world['run']}", ["tool", "output", "output_preview"]))
    for part in (world["secret"], world["shown"], world["model"], "0.97"):
        assert part in row.output, part
    assert world["secret"] in row.output_preview


@pytest.mark.parametrize("term", ["secret", "model"])
def test_a_search_does_not_confirm_what_a_check_says(world, term):
    """Not reading the text is not enough: a hit would tell it, one guess at a
    time."""
    q = f'tool.output:"{world[term]}"'
    assert len(_rows(world, "manager", q, ["call_id"])) == 0
    assert len(_rows(world, "admin", q, ["call_id"])) == 1
    assert len(_rows(world, "manager", 'tool.output:"plain result"', ["call_id"])) == 1


@pytest.mark.parametrize("actor", ["manager", "admin"])
def test_the_diagnosis_page_follows_the_same_rule(test_client, world, actor):
    headers = {"Authorization": f"Bearer {world[actor]['token']}", "X-Organization-Id": world["org_id"]}
    calls = test_client.get("/api/console/diagnosis/runs/tool_calls", params={"run_ids": world["run"]}, headers=headers)
    assert calls.status_code == 200, calls.text
    assert "plain summary" in calls.text
    assert (world["secret"] in calls.text) is (actor == "admin")
    found = test_client.get("/api/console/diagnosis/runs", headers=headers, params={
        "q": f'tool.output:"{world["secret"]}"', "start": (NOW - timedelta(days=2)).isoformat() + "Z",
        "end": (NOW + timedelta(days=1)).isoformat() + "Z"})
    assert found.status_code == 200, found.text
    assert found.json()["total"] == (1 if actor == "admin" else 0)
