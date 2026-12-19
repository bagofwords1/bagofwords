"""The trace's conversation tells the viewer whether it may open the run's queries.

With read access to the report, a result card's Edit opens the query itself
(run only, no Save for anyone). Without it the card offers "Edit a copy"
(its code as the viewer's own saved query): the query routes 404 there.
Monitoring is mostly read by someone else (an admin, an agent manager), and
seeing a run there does not make its report readable. So the flag follows the
viewer's own access to the report, not their role or whether they see the run.

Cast:
    admin    — org admin: owns one report, reads every report
    member   — owns the other report
    manager  — `manage` on the agent the member's run used: sees the run in
               monitoring, cannot open the member's report
"""
import uuid
from datetime import datetime, timedelta

import pytest

pytestmark = pytest.mark.e2e


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _can_open_queries(test_client, token, org_id, report_id):
    r = test_client.get(f"/api/console/reports/{report_id}/conversation", headers=_headers(token, org_id))
    assert r.status_code == 200, r.text
    return r.json()["viewer_can_read_queries"]


@pytest.fixture
def world(bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource,
          create_report, seed_agent_executions):
    admin = bootstrap_admin("traceowner")
    org_id = admin["org_id"]
    agent = sqlite_data_source(name=f"sales_{uuid.uuid4().hex[:6]}", user_token=admin["token"], org_id=org_id)
    member = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    manager = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    g = grant_resource(resource_type="data_source", resource_id=agent["id"],
                       principal_type="user", principal_id=manager["user_id"],
                       permissions=["manage"], user_token=admin["token"], org_id=org_id)
    assert g.status_code in (200, 201), g.json()

    admins_report = create_report(title="admin's own", user_token=admin["token"], org_id=org_id)
    members_report = create_report(title="member's", user_token=member["token"], org_id=org_id)
    # A run on the manager's agent, so the member's report shows in their console.
    seed_agent_executions(org_id, members_report["id"], [{
        "user_id": member["user_id"], "prompt": "revenue by region",
        "created_at": datetime.utcnow().replace(microsecond=0) - timedelta(hours=1),
        "exposed": [agent["id"]], "used": [agent["id"]],
        "tools": [{"name": "create_data", "status": "success"}],
    }])
    return {"org_id": org_id, "admin": admin, "member": member, "manager": manager,
            "admins_report": admins_report["id"], "members_report": members_report["id"]}


def test_owner_may_open_queries(test_client, world):
    w = world
    assert _can_open_queries(test_client, w["admin"]["token"], w["org_id"], w["admins_report"]) is True


def test_admin_may_open_queries_of_someone_elses_report(test_client, world):
    w = world
    assert _can_open_queries(test_client, w["admin"]["token"], w["org_id"], w["members_report"]) is True


def test_agent_manager_sees_the_run_but_may_not_open_its_queries(test_client, world):
    w = world
    assert _can_open_queries(test_client, w["manager"]["token"], w["org_id"], w["members_report"]) is False
