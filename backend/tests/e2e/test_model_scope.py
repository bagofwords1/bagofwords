"""Exercise grants and live assignments against a frozen training dataset."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.ai.model_router import assigned_agent_model
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.services.completion_service import CompletionService
from app.services.model_training import scope, service, tinker
from app.services.model_training.schema import PrepareDataset
from tests.e2e.rbac import conftest as rbac

invite_member = rbac.invite_user_to_org


def test_inherited_model_scope(
    test_client, create_user, login_user, whoami, create_report, create_data_source, invite_member, monkeypatch
):
    identity = create_user()
    admin = login_user(identity["email"], identity["password"])
    me = whoami(admin)
    org = me["organizations"][0]["id"]
    member = invite_member(org_id=org, admin_token=admin)
    trainer = member["token"]

    def request(token, method, path, status=200, **body):
        response = test_client.request(
            method,
            "/api/" + path,
            json=body or None,
            headers={"Authorization": "Bearer " + token, "X-Organization-Id": org},
        )
        assert response.status_code == status, response.text
        return response.json()

    preview = {"model_training": {"value": True}}
    request(admin, "GET", "model-training/runs", 403)
    with monkeypatch.context() as patch:
        patch.setattr(
            "app.ee.license.get_license_info",
            lambda: type("License", (), {"licensed": True, "features": ["custom_roles"]})(),
        )
        request(admin, "GET", "model-training/runs", 402)
        request(admin, "PUT", "organization/settings", 402, config=preview)
    request(admin, "PUT", "organization/settings", config=preview)

    def attach(name, folder):
        agent = create_data_source(name=name, type="sqlite", user_token=admin, org_id=org)["id"]
        request(admin, "PUT", f"folders/items/agent/{agent}/placement", parent_id=folder)
        return agent

    root = request(admin, "POST", "folders", name="Sales")["id"]
    branch = request(admin, "POST", "folders", name="Europe", parent_id=root)["id"]
    us, eu = attach("Orders", root), attach("Invoices", branch)
    report_id = create_report(user_token=admin, org_id=org, data_sources=[us, eu])["id"]
    grant = dict(resource_type="folder", resource_id=root, permissions=["view", "train_models"])
    roles = f"organizations/{org}/roles"
    role = request(admin, "POST", roles, name="Sales trainers", resource_grants=[grant])["id"]
    request(
        admin,
        "POST",
        f"organizations/{org}/role-assignments",
        role_id=role,
        principal_type="user",
        principal_id=member["user_id"],
    )
    base = next(iter(tinker.BASES))
    monkeypatch.setattr(
        tinker,
        "discover",
        AsyncMock(return_value=[dict(base_model=base, revision="fixture", training_rate=1, context_window=4096)]),
    )
    request(admin, "PUT", "model-training/tinker", api_key="fixture")
    monkeypatch.setattr(tinker, "probe", AsyncMock(return_value={"health": "healthy"}))

    async def draft():
        async with async_session_maker() as db:
            report = await db.get(Report, report_id)
            report.focused_data_source_ids = None
            assert await scope.selected_agents(db, report) == {us, eu}
            report.agent_folder_id = root
            report.focused_data_source_ids = []
            user = await db.get(User, member["user_id"])
            organization = await db.get(Organization, org)
            run = await service.prepare(
                db,
                organization,
                user,
                report,
                PrepareDataset(
                    name="Sales analyst",
                    folder_ids=[root],
                    base_model=base,
                    examples=[
                        dict(question=f"Annual revenue in {year}?", answer=str(year * 2)) for year in range(2017, 2024)
                    ],
                ),
            )
            assert set(run.agent_ids) == {us, eu}
            history = await scope.recent_runs(db, organization, user, report)
            assert [row["run_id"] for row in history] == [run.id]
            assert not await scope.recent_runs(db, organization, await db.get(User, me["id"]), report)
            # Substitute only the external training job and endpoint.
            run.status = "trained"
            run.metrics = {**run.metrics, "artifact": "fixture-checkpoint"}
            await db.commit()
            return run.id

    rid = asyncio.run(draft())
    path = f"model-training/runs/{rid}"
    original = request(trainer, "GET", path)
    assert original["can_train"] and not original["can_manage"]
    # The rows are the trainer's own conversations: an administrator with every grant cannot read them.
    rows = request(trainer, "GET", path + "/examples")
    assert rows["total"] == 7 and {row["split"] for row in rows["items"]} == {"train", "validation", "test"}
    found = request(trainer, "GET", path + "/examples?q=revenue%20in%202019")
    assert found["total"] == 1 and "2019" in found["items"][0]["messages"][0]["content"]
    held_out = request(trainer, "GET", path + "/examples?split=test")
    assert held_out["total"] == original["metrics"]["samples"]["test"]
    second = request(trainer, "GET", path + "/examples?offset=5&limit=5")["items"]
    assert [row["number"] for row in second] == [6, 7]
    assert original["metrics"]["sources"] == {"authored": 7}
    request(admin, "GET", path + "/examples", 403)
    request(trainer, "POST", path + "/deploy", 403)
    request(trainer, "GET", path + "/adapter", 403)
    request(admin, "PUT", roles + "/" + role, resource_grants=[dict(grant, permissions=["view", "manage_models"])])
    management = request(trainer, "GET", path)
    assert management["can_manage"] and not management["can_train"]
    request(trainer, "GET", path + "/examples", 403)
    request(trainer, "POST", path + "/deploy")
    request(trainer, "POST", path + "/assignments", folder_ids=[root])
    request(trainer, "POST", path + "/promotion", 403, general=True)

    # Viewers get the specialist on the agents they can open, and only there.
    viewer, outsider = (invite_member(org_id=org, admin_token=admin) for _ in range(2))
    reader = request(admin, "POST", roles, name="Readers", resource_grants=[dict(grant, permissions=["view"])])["id"]
    request(
        admin,
        "POST",
        f"organizations/{org}/role-assignments",
        role_id=reader,
        principal_type="user",
        principal_id=viewer["user_id"],
    )

    async def routed(member):
        async with async_session_maker() as db:
            report = await db.get(Report, report_id)
            report.mode, report.agent_folder_id, report.focused_data_source_ids = "chat", None, None
            model = await assigned_agent_model(
                db, await db.get(Organization, org), await db.get(User, member["user_id"]), report
            )
            return model and model.id

    assert asyncio.run(routed(viewer)) == rid
    assert asyncio.run(routed(outsider)) is None

    # Test in chat: only the people who train or manage the model may pin it, and only on its own agents.
    def listed(token, query="?include=" + rid):
        return rid in {model["id"] for model in request(token, "GET", "llm/models" + query)}

    reader_token = login_user(viewer["email"], viewer["password"])
    assert listed(trainer) and not listed(trainer, "")
    assert not listed(reader_token)
    pinned = dict(title="Try it", data_sources=[us, eu], model_id=rid)
    unrelated = create_data_source(name="Unrelated", type="sqlite", user_token=admin, org_id=org)["id"]
    chat = request(admin, "POST", "reports", **pinned)["id"]
    request(reader_token, "POST", "reports", 403, **pinned)
    request(admin, "POST", "reports", 403, **dict(pinned, data_sources=[us, unrelated]))
    request(admin, "POST", "reports", 403, **dict(pinned, data_sources=[]))

    async def runs_on(user_id, picked=None):
        async with async_session_maker() as db:
            organization, user = await db.get(Organization, org), await db.get(User, user_id)
            report = await db.get(Report, chat)
            model, _, routing = await CompletionService()._resolve_completion_models(
                db, organization, user, report, picked
            )
            assert not routing
            return model and model.id

    assert asyncio.run(runs_on(me["id"])) == asyncio.run(runs_on(me["id"], rid)) == rid
    assert asyncio.run(runs_on(viewer["user_id"])) != rid
    with pytest.raises(HTTPException):
        asyncio.run(runs_on(viewer["user_id"], rid))
    listing = next(run for run in request(admin, "GET", "model-training/runs") if run["id"] == rid)
    assert {agent["icon_token"] for agent in listing["agents"]} == {"type:sqlite"}
    request(admin, "POST", path + "/promotion", general=True)
    request(admin, "POST", path + "/assignments", agent_ids=[eu])
    assignments = {row["agent_id"]: row["inherited"] for row in request(trainer, "GET", "model-training/assignments")}
    assert assignments == {us: True, eu: False}
    request(admin, "DELETE", f"model-training/assignments/{eu}/{rid}")
    later = attach("New sales", branch)
    assert {row["agent_id"] for row in request(admin, "GET", "model-training/assignments")} == {us, eu}
    request(admin, "POST", path + "/assignments", folder_ids=[root], status=409)
    request(admin, "POST", path + "/assignments", agent_ids=[later], status=409)
    assert set(request(admin, "GET", path)["agent_ids"]) == {us, eu}
    request(admin, "PUT", roles + "/" + role, resource_grants=[dict(grant, resource_id=branch)])
    assert not request(trainer, "GET", "model-training/runs")
    request(trainer, "GET", path, 403)
    assert rid not in {m["id"] for m in request(trainer, "GET", "llm/models")}
    request(admin, "PUT", "organization/settings", config={"model_training": {"value": False}})
    request(admin, "GET", path, 403)
    assert rid not in {m["id"] for m in request(admin, "GET", "llm/models")}
    request(admin, "PUT", "organization/settings", config=preview)

    def health():
        return {row["health"] for row in request(admin, "GET", "model-training/assignments")}

    # A failed request disables the adapter only when it stays unreachable.
    asyncio.run(tinker._confirm(rid, org, delay=0))
    assert health() == {"healthy"}
    with monkeypatch.context() as patch:
        patch.setattr(tinker, "probe", AsyncMock(return_value={"health": "unavailable"}))
        asyncio.run(tinker._confirm(rid, org, delay=0))
    assert {r["health"] for r in request(admin, "GET", "model-training/assignments")} == {"unavailable"}
    request(admin, "POST", path + "/deploy")
    assert {r["health"] for r in request(admin, "GET", "model-training/assignments")} == {"healthy"}
    request(admin, "POST", path + "/promotion", general=False)
    request(admin, "POST", path + "/undeploy")
    assert not request(admin, "GET", "model-training/assignments")


def test_pii_policy_blocks_training_uploads(test_client, create_user, login_user, whoami):
    """Uploads never pass the prompt redactor, so a policy that applies must stop them."""
    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    org = whoami(token)["organizations"][0]["id"]

    def allowed(**policy):
        response = test_client.put(
            "/api/organization/settings",
            headers={"Authorization": "Bearer " + token, "X-Organization-Id": org},
            json={"config": {"pii_protection": policy}},
        )
        assert response.status_code == 200, response.text
        try:
            asyncio.run(service.check_privacy(org, "training-provider", ["agent"]))
        except HTTPException as error:
            assert error.status_code == 409
            return False
        return True

    assert allowed(enabled=False)
    assert not allowed(enabled=True)
    assert allowed(enabled=False)


def test_training_completion_delivery(
    test_client, create_user, login_user, whoami, create_report, create_data_source, monkeypatch
):
    """Real system SMTP, with both transports confined to loopback."""
    from datetime import datetime, timedelta

    from sqlalchemy import select

    from app.models.model_training import ModelTrainingRun
    from app.models.notification import Notification
    from app.services.model_training import notify
    from app.settings.config import settings
    from email_sandbox.relay import run_relay

    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}
    assert (
        test_client.put(
            "/api/organization/settings", headers=headers, json={"config": {"model_training": {"value": True}}}
        ).status_code
        == 200
    )
    agent = create_data_source(name="Sales", type="sqlite", user_token=token, org_id=org_id)["id"]
    report_id = create_report(user_token=token, org_id=org_id, data_sources=[agent])["id"]
    monkeypatch.setattr(settings, "email_client", None)

    async def exercise(relay):
        async with async_session_maker() as db:
            org = await db.get(Organization, org_id)
            smtp = dict(
                enabled=True, host=relay.host, port=relay.port, from_address="training@example.test", security="none"
            )
            org.settings.config = {**org.settings.config, "smtp": smtp}
            now = datetime.utcnow()
            for seconds, status, count in [
                (299, "trained", 0),
                (300, "trained", 0),
                (301, "stopped", 0),
                (301, "trained", 1),
                (301, "failed", 2),
            ]:
                run = ModelTrainingRun(
                    organization_id=org_id,
                    created_by=me["id"],
                    report_id=report_id,
                    name="Sales summary",
                    dataset=[],
                    recipe={},
                    agent_ids=[agent],
                    status=status,
                    started_at=now - timedelta(seconds=seconds),
                )
                db.add(run)
                await db.commit()
                await notify.finished(db, run.id, status, now)
                rows = (
                    await db.scalars(
                        select(Notification).where(
                            Notification.organization_id == org_id, Notification.source == "model_training"
                        )
                    )
                ).all()
                assert len(rows) == relay.count == count
                if count:
                    item = next(row for row in rows if row.source_id == run.id)
                    assert item.user_id == me["id"] and item.link == f"/agents/models/{run.id}"
                    assert item.link in relay.handler.body()
                    assert item.title == relay.handler.subjects()[-1]
                    assert identity["email"] in str(relay.handler.parsed()["To"])

    with run_relay() as relay:
        asyncio.run(exercise(relay))
