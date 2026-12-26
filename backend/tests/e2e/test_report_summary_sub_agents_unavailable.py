"""The report summary degrades when its sub-agent rows cannot be read.

Contract (GET /api/reports/{id}/summary): sub-agents are an optional section.
If reading them fails, the rest of the summary is still served with an empty
``sub_agents`` list - the summary panel must not turn into a server error.
"""
import pytest


@pytest.mark.e2e
@pytest.mark.parametrize("failure", [RuntimeError("waves unreadable"), KeyError("sub_agent_id")])
def test_the_summary_is_served_without_sub_agents_when_they_cannot_be_read(
    test_client, create_user, login_user, whoami, create_report, monkeypatch, failure,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    report = create_report(title="Summary without sub-agents", user_token=token, org_id=org_id)

    healthy = test_client.get(f"/api/reports/{report['id']}/summary", headers=headers)
    assert healthy.status_code == 200, healthy.text

    from app.services.sub_agent_service import sub_agent_service

    async def _unreadable(*args, **kwargs):
        raise failure

    # Failure injection at the sub-agent read; the rest of the summary runs for real.
    monkeypatch.setattr(sub_agent_service, "list_for_report", _unreadable)

    degraded = test_client.get(f"/api/reports/{report['id']}/summary", headers=headers)
    assert degraded.status_code == 200, degraded.text
    body = degraded.json()
    assert body["sub_agents"] == []
    assert {k: v for k, v in body.items() if k != "sub_agents"} == \
        {k: v for k, v in healthy.json().items() if k != "sub_agents"}
