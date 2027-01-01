import uuid
import pytest


def _setup_owner_and_member(create_user, login_user, whoami, test_client):
    """Create two users in the same org: owner + member. Returns (owner_token, member_token, org_id)."""
    owner = create_user()
    owner_token = login_user(owner["email"], owner["password"])
    owner_info = whoami(owner_token)
    org_id = owner_info["organizations"][0]["id"]

    # Invite member by email first (registration may be restricted)
    member_email = f"member_{uuid.uuid4().hex[:6]}@test.com"
    invite_resp = test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": member_email, "role": "member"},
        headers={"Authorization": f"Bearer {owner_token}", "X-Organization-Id": org_id},
    )
    assert invite_resp.status_code == 200, invite_resp.json()

    member = create_user(email=member_email, password="test123")
    member_token = login_user(member_email, "test123")

    return owner_token, member_token, org_id


@pytest.mark.e2e
def test_create_scheduled_prompt(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
):
    """Test creating a scheduled prompt for a report."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Test Report", user_token=user_token, org_id=org_id)

    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Check for anomalies"},
        cron_schedule="0 8 * * *",
        user_token=user_token,
        org_id=org_id,
    )

    assert sp["report_id"] == report["id"]
    assert sp["prompt"]["content"] == "Check for anomalies"
    assert sp["cron_schedule"] == "0 8 * * *"
    assert sp["is_active"] is True
    assert sp["id"] is not None


@pytest.mark.e2e
def test_list_scheduled_prompts(
    create_scheduled_prompt,
    list_scheduled_prompts,
    create_report,
    create_user,
    login_user,
    whoami,
):
    """Test listing scheduled prompts for a report."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP List Report", user_token=user_token, org_id=org_id)

    create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Prompt A"},
        cron_schedule="0 8 * * *",
        user_token=user_token,
        org_id=org_id,
    )
    create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Prompt B"},
        cron_schedule="0 12 * * *",
        user_token=user_token,
        org_id=org_id,
    )

    prompts = list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id)
    assert len(prompts) == 2
    contents = {p["prompt"]["content"] for p in prompts}
    assert contents == {"Prompt A", "Prompt B"}


@pytest.mark.e2e
def test_update_scheduled_prompt(
    create_scheduled_prompt,
    update_scheduled_prompt,
    list_scheduled_prompts,
    create_report,
    create_user,
    login_user,
    whoami,
):
    """Test updating a scheduled prompt's cron, prompt, and active state."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Update Report", user_token=user_token, org_id=org_id)

    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Original prompt"},
        cron_schedule="0 8 * * *",
        user_token=user_token,
        org_id=org_id,
    )

    updated = update_scheduled_prompt(
        report_id=report["id"],
        sp_id=sp["id"],
        prompt={"content": "Updated prompt"},
        cron_schedule="0 12 * * 1",
        is_active=False,
        user_token=user_token,
        org_id=org_id,
    )

    assert updated["prompt"]["content"] == "Updated prompt"
    assert updated["cron_schedule"] == "0 12 * * 1"
    assert updated["is_active"] is False

    # Verify via list
    prompts = list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id)
    assert len(prompts) == 1
    assert prompts[0]["is_active"] is False


@pytest.mark.e2e
def test_delete_scheduled_prompt(
    create_scheduled_prompt,
    delete_scheduled_prompt,
    list_scheduled_prompts,
    create_report,
    create_user,
    login_user,
    whoami,
):
    """Test soft-deleting a scheduled prompt removes it from the list."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Delete Report", user_token=user_token, org_id=org_id)

    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "To be deleted"},
        cron_schedule="0 8 * * *",
        user_token=user_token,
        org_id=org_id,
    )

    delete_scheduled_prompt(
        report_id=report["id"],
        sp_id=sp["id"],
        user_token=user_token,
        org_id=org_id,
    )

    prompts = list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id)
    assert len(prompts) == 0


@pytest.mark.e2e
def test_archiving_report_deletes_scheduled_prompts(
    create_scheduled_prompt,
    list_scheduled_prompts,
    delete_report,
    create_report,
    create_user,
    login_user,
    whoami,
):
    """Archiving a report should soft-delete its nested scheduled prompts."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Archive Report", user_token=user_token, org_id=org_id)

    create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Prompt A"},
        cron_schedule="0 8 * * *",
        user_token=user_token,
        org_id=org_id,
    )
    create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Prompt B"},
        cron_schedule="0 12 * * *",
        user_token=user_token,
        org_id=org_id,
    )

    # Sanity check: both prompts exist before archiving
    prompts = list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id)
    assert len(prompts) == 2

    # Archiving is exposed via DELETE /reports/{id}
    delete_report(report_id=report["id"], user_token=user_token, org_id=org_id)

    # After archiving, the nested scheduled prompts should be gone
    prompts = list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id)
    assert len(prompts) == 0


@pytest.mark.e2e
def test_create_scheduled_prompt_with_subscribers(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
):
    """Test creating a scheduled prompt with notification subscribers."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    user_info = whoami(user_token)
    org_id = user_info["organizations"][0]["id"]

    report = create_report(title="SP Subscribers Report", user_token=user_token, org_id=org_id)

    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Check data"},
        cron_schedule="0 8 * * *",
        notification_subscribers=[
            {"type": "email", "address": "test@example.com"},
            {"type": "user", "id": user_info["id"]},
        ],
        user_token=user_token,
        org_id=org_id,
    )

    assert sp["notification_subscribers"] is not None
    assert len(sp["notification_subscribers"]) == 2


@pytest.mark.e2e
@pytest.mark.parametrize("cron", ["bad cron", "61 * * * *", "0 25 * * *", "*/1 * * * * *", "0 0 31 2 *"])
def test_invalid_cron_is_refused_before_anything_is_saved(
    cron,
    create_scheduled_prompt,
    list_scheduled_prompts,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Creating or updating a task with a cron that cannot run is a 400 and
    leaves what is stored, and its job, as they were."""
    from app.core.scheduler import scheduler

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Invalid Cron", user_token=user_token, org_id=org_id)

    headers = {
        "Authorization": f"Bearer {user_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.post(
        f"/api/reports/{report['id']}/scheduled-prompts",
        json={"prompt": {"content": "test"}, "cron_schedule": cron},
        headers=headers,
    )
    assert response.status_code == 400
    assert list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id) == []

    sp = create_scheduled_prompt(report["id"], cron_schedule="0 8 * * *", user_token=user_token, org_id=org_id)
    job_before = str(scheduler.get_job(f"scheduled_prompt_{sp['id']}").trigger)
    response = test_client.put(
        f"/api/reports/{report['id']}/scheduled-prompts/{sp['id']}", json={"cron_schedule": cron}, headers=headers,
    )
    assert response.status_code == 400
    [stored] = list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id)
    assert stored["cron_schedule"] == "0 8 * * *"
    assert str(scheduler.get_job(f"scheduled_prompt_{sp['id']}").trigger) == job_before


# ============================================================================
# OWNER-ONLY PERMISSION TESTS
# ============================================================================


@pytest.mark.e2e
def test_non_owner_cannot_create_scheduled_prompt(
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that a non-owner member cannot create a scheduled prompt on someone else's report."""
    owner_token, member_token, org_id = _setup_owner_and_member(create_user, login_user, whoami, test_client)

    report = create_report(title="Owner's Report", user_token=owner_token, org_id=org_id)

    headers = {
        "Authorization": f"Bearer {member_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.post(
        f"/api/reports/{report['id']}/scheduled-prompts",
        json={"prompt": {"content": "sneaky"}, "cron_schedule": "0 8 * * *"},
        headers=headers,
    )
    assert response.status_code == 403


@pytest.mark.e2e
def test_non_owner_cannot_update_scheduled_prompt(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that a non-owner cannot update a scheduled prompt on someone else's report."""
    owner_token, member_token, org_id = _setup_owner_and_member(create_user, login_user, whoami, test_client)

    report = create_report(title="Owner's Report", user_token=owner_token, org_id=org_id)
    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Original"},
        cron_schedule="0 8 * * *",
        user_token=owner_token,
        org_id=org_id,
    )

    headers = {
        "Authorization": f"Bearer {member_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.put(
        f"/api/reports/{report['id']}/scheduled-prompts/{sp['id']}",
        json={"is_active": False},
        headers=headers,
    )
    assert response.status_code == 403


@pytest.mark.e2e
def test_non_owner_cannot_delete_scheduled_prompt(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that a non-owner cannot delete a scheduled prompt on someone else's report."""
    owner_token, member_token, org_id = _setup_owner_and_member(create_user, login_user, whoami, test_client)

    report = create_report(title="Owner's Report", user_token=owner_token, org_id=org_id)
    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Do not delete me"},
        cron_schedule="0 8 * * *",
        user_token=owner_token,
        org_id=org_id,
    )

    headers = {
        "Authorization": f"Bearer {member_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.delete(
        f"/api/reports/{report['id']}/scheduled-prompts/{sp['id']}",
        headers=headers,
    )
    assert response.status_code == 403


@pytest.mark.e2e
def test_trigger_scheduled_prompt(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
    monkeypatch,
):
    """Owner can manually trigger ("Run now") a scheduled prompt.

    The run is launched in the background, so we stub the executor to keep the
    test fast and assert only the endpoint contract (202-style ack).
    """
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Trigger Report", user_token=user_token, org_id=org_id)
    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Run me now"},
        cron_schedule="0 8 * * *",
        user_token=user_token,
        org_id=org_id,
    )

    from app.services.scheduled_prompt_service import scheduled_prompt_service

    async def fake_run(sp_id, force=False):
        # Manual triggers must force past the cross-worker claim / paused check.
        assert force is True
        assert sp_id == sp["id"]

    monkeypatch.setattr(scheduled_prompt_service, "scheduled_run_prompt", fake_run)

    headers = {
        "Authorization": f"Bearer {user_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.post(
        f"/api/reports/{report['id']}/scheduled-prompts/{sp['id']}/trigger",
        headers=headers,
    )
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["status"] == "triggered"
    assert body["scheduled_prompt_id"] == sp["id"]


@pytest.mark.e2e
def test_trigger_nonexistent_scheduled_prompt_returns_404(
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Triggering a missing scheduled prompt returns 404 rather than a silent no-op."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]

    report = create_report(title="SP Trigger 404", user_token=user_token, org_id=org_id)

    headers = {
        "Authorization": f"Bearer {user_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.post(
        f"/api/reports/{report['id']}/scheduled-prompts/{uuid.uuid4()}/trigger",
        headers=headers,
    )
    assert response.status_code == 404


@pytest.mark.e2e
def test_non_owner_cannot_trigger_scheduled_prompt(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that a non-owner cannot trigger a scheduled prompt on someone else's report."""
    owner_token, member_token, org_id = _setup_owner_and_member(create_user, login_user, whoami, test_client)

    report = create_report(title="Owner's Report", user_token=owner_token, org_id=org_id)
    sp = create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Owner only"},
        cron_schedule="0 8 * * *",
        user_token=owner_token,
        org_id=org_id,
    )

    headers = {
        "Authorization": f"Bearer {member_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.post(
        f"/api/reports/{report['id']}/scheduled-prompts/{sp['id']}/trigger",
        headers=headers,
    )
    assert response.status_code == 403


@pytest.mark.e2e
def test_non_owner_cannot_list_scheduled_prompts(
    create_scheduled_prompt,
    create_report,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that a non-owner cannot list scheduled prompts on someone else's report."""
    owner_token, member_token, org_id = _setup_owner_and_member(create_user, login_user, whoami, test_client)

    report = create_report(title="Owner's Report", user_token=owner_token, org_id=org_id)
    create_scheduled_prompt(
        report_id=report["id"],
        prompt={"content": "Secret prompt"},
        cron_schedule="0 8 * * *",
        user_token=owner_token,
        org_id=org_id,
    )

    headers = {
        "Authorization": f"Bearer {member_token}",
        "X-Organization-Id": str(org_id),
    }
    response = test_client.get(
        f"/api/reports/{report['id']}/scheduled-prompts",
        headers=headers,
    )
    assert response.status_code == 403


@pytest.mark.e2e
def test_deleting_a_task_wins_over_a_job_store_that_refuses(
    create_scheduled_prompt, delete_scheduled_prompt, list_scheduled_prompts, create_report,
    create_user, login_user, whoami, monkeypatch,
):
    """The task is deleted even while its job cannot be removed (a locked
    SQLite); the job left behind starts nothing and removes itself."""
    import asyncio
    from sqlalchemy.exc import OperationalError
    from app.core.scheduler import scheduler
    from app.services.scheduled_prompt_service import scheduled_prompt_service

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]
    report = create_report(title="SP locked", user_token=user_token, org_id=org_id)
    sp = create_scheduled_prompt(report["id"], user_token=user_token, org_id=org_id)
    job_id = f"scheduled_prompt_{sp['id']}"

    def locked(*_a, **_k):
        raise OperationalError("DELETE", {}, Exception("database is locked"))

    with monkeypatch.context() as m:
        m.setattr(scheduler, "remove_job", locked)
        delete_scheduled_prompt(report["id"], sp["id"], user_token=user_token, org_id=org_id)
    assert list_scheduled_prompts(report_id=report["id"], user_token=user_token, org_id=org_id) == []
    assert scheduler.get_job(job_id) is not None

    asyncio.run(scheduled_prompt_service.scheduled_run_prompt(sp["id"]))
    assert scheduler.get_job(job_id) is None
