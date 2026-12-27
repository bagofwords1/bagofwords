import asyncio
import uuid

from app.ai.tools.implementations.model_training import DatasetTool, TrainingRunTool
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.user import User
from tests.e2e.rbac import conftest as rbac

invite_member = rbac.invite_user_to_org


def test_step_decision_lifecycle(
    test_client, create_user, login_user, whoami, create_report, create_data_source, monkeypatch, invite_member
):
    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    assert test_client.put(
        "/api/organization/settings",
        headers={"Authorization": f"Bearer {token}", "X-Organization-Id": org_id},
        json={"config": {"model_training": {"value": True}}},
    ).status_code == 200
    agent = create_data_source(name="Orders", type="sqlite", user_token=token, org_id=org_id)["id"]
    report_id = create_report(user_token=token, org_id=org_id, data_sources=[agent])["id"]

    member = invite_member(org_id=org_id, admin_token=token)

    async def exercise():
        async with async_session_maker() as db:
            org = await db.get(Organization, org_id)
            user = await db.get(User, me["id"])
            report = await db.get(Report, report_id)
            report.focused_data_source_ids = [agent]
            ctx = {"db": db, "user": user, "organization": org, "report": report, "mode": "training"}

            async def save(rows):
                query = Query(report_id=report.id, organization_id=org.id, user_id=user.id)
                db.add(query)
                await db.flush()
                step = Step(slug="step-" + uuid.uuid4().hex, query_id=query.id, data={"rows": rows}, status="success")
                db.add(step)
                await db.flush()
                query.default_step_id = step.id
                await db.commit()
                return step

            async def invoke(tool, **args):
                events = [event async for event in tool.run_stream(args, ctx)]
                assert events[-1].type == "tool.end", events[-1].payload
                return events[-1].payload["output"]

            history = await save([{"days": i, "late": i > 250} for i in range(500)])
            from unittest.mock import AsyncMock

            import pandas as pd

            from app.services.step_service import StepService

            full = pd.DataFrame(history.data["rows"])
            history.data = {"rows": history.data["rows"][:20], "info": {"total_rows": 500}}
            await db.commit()
            frame = AsyncMock(return_value=full)
            monkeypatch.setattr(StepService, "full_step_frame", frame)
            draft = await invoke(
                DatasetTool(),
                step_id=history.id,
                model_type="decision",
                name="Delay",
                agent_ids=[agent],
                input_columns=["days"],
                target_column="late",
            )
            frame.assert_awaited_once()
            assert sum(draft["metrics"]["samples"].values()) == 500
            history.data = {"rows": []}
            await db.commit()
            run_id = draft["id"]
            import numpy as np
            import pytest

            from app.ai.code_execution.sandbox_llm import SandboxLLM, SandboxLLMError
            from app.services.model_training import decision, jobs

            def encode(records):
                xs = [float(r["days"] > 250 if "days" in r else "investigation" in r["prompt"]) for r in records]
                return np.array([[x, 1 - x] for x in xs]), len(records)

            monkeypatch.setattr(decision, "encode_batch", encode)

            async def train(rid):
                await invoke(TrainingRunTool(), action="train", run_id=rid)
                await asyncio.gather(*tuple(jobs._tasks))
                return await invoke(TrainingRunTool(), action="status", run_id=rid)

            trained = await train(run_id)
            assert trained["status"] == "trained", trained
            assert trained["metrics"]["evaluation"]["correct"] > trained["metrics"]["evaluation"]["base"]["correct"]
            ready = await invoke(TrainingRunTool(), action="deploy", run_id=run_id)
            helper = SandboxLLM(organization_id=org.id, user_id=user.id, report_id=report.id)
            payload = {
                "values": [{"days": 1}, {"days": 490}],
                "model": ready["output_model_id"],
                "spec": {"questions": {"late": {"q": "late", "type": "predicate"}}},
            }
            result = await helper.acall("decide", payload)
            assert [a["late"]["a"] for a in result["answers"]] == [False, True]
            assert (await helper.acall("decide", payload))["cached"] == 2
            from fastapi import HTTPException

            from app.services.model_training import service

            viewer = await db.get(User, member["user_id"])
            with pytest.raises(HTTPException) as denied:
                await service.get_run(db, org, viewer, run_id, with_dataset=True)
            assert denied.value.status_code == 403
            other = SandboxLLM(organization_id=org.id, user_id=viewer.id, report_id=report.id)
            with pytest.raises(SandboxLLMError):
                await other.acall("decide", payload)
            report.focused_data_source_ids = []
            await db.commit()
            with pytest.raises(SandboxLLMError):
                await helper.acall("decide", payload)
            report.focused_data_source_ids = [agent]
            await db.commit()
            await invoke(TrainingRunTool(), action="undeploy", run_id=run_id)
            with pytest.raises(SandboxLLMError):
                await helper.acall("decide", payload)

            from types import SimpleNamespace

            from app.ai import model_router

            options = [SimpleNamespace(model_id="cheap"), SimpleNamespace(model_id="premium")]
            monkeypatch.setattr(model_router, "resolve_routing_candidates", AsyncMock(return_value=options))
            prompts = await save(
                [
                    {
                        "prompt": f"{'lookup' if i % 2 else 'investigation'} {i}",
                        "model": "cheap" if i % 2 else "premium",
                    }
                    for i in range(300)
                ]
            )
            router = await invoke(
                DatasetTool(),
                name="Route",
                model_type="decision",
                step_id=prompts.id,
                agent_ids=[agent],
                input_columns=["prompt"],
                target_column="model",
            )
            await train(router["id"])
            for action in ("deploy", "enable"):
                await invoke(TrainingRunTool(), run_id=router["id"], action=action, agent_ids=[agent])
            pick = await model_router.trained_router_pick(db, org, user, report, options, "investigation", 0.6)
            assert pick.model == options[1]
            withheld = await model_router.trained_router_pick(db, org, user, report, options[:1], "investigation", 0.6)
            assert withheld.model is None
            await invoke(TrainingRunTool(), run_id=router["id"], action="undeploy")
            assert await model_router.trained_router_pick(db, org, user, report, options, "lookup", 0.6) is None

    asyncio.run(exercise())


def test_tinker_drafts_pin_harness_and_only_expose_authorized_choices(
    test_client, create_user, login_user, whoami, create_report, create_data_source, invite_member, monkeypatch
):
    import httpx

    from app.ai.tools.implementations.model_training import TrainingModelsTool
    from app.services.model_training import tinker

    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    assert test_client.put(
        "/api/organization/settings",
        headers={"Authorization": f"Bearer {token}", "X-Organization-Id": org_id},
        json={"config": {"model_training": {"value": True}}},
    ).status_code == 200
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}
    member = invite_member(org_id=org_id, admin_token=token)
    limited = {**headers, "Authorization": "Bearer " + member["token"]}
    agents = [
        create_data_source(name=n, type="sqlite", user_token=token, org_id=org_id)["id"]
        for n in ("Billing", "Contracts")
    ]
    report_id = create_report(user_token=token, org_id=org_id, data_sources=agents[:1])["id"]
    ids = []
    for name, scope in [("General", []), ("Billing", agents[:1]), ("Contracts", agents[1:])]:
        response = test_client.post("/api/harnesses", headers=headers, json={"name": name, "data_source_ids": scope})
        assert response.status_code == 200, response.text
        ids.append(response.json()["id"])

    async def inventory(self, url, **kwargs):
        models = [
            {"model_name": name, "max_context_length": 32768, "trainable": True, "sampleable": True}
            for name in tinker.BASES
        ]
        models.append(dict(models[0], model_name="unsupported", trainable=False))
        return httpx.Response(200, json={"supported_models": models}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", inventory)
    connection = "/api/model-training/tinker"
    assert test_client.get(connection, headers=limited).status_code == 403
    response = test_client.put(connection, headers=headers, json={"api_key": "sensitive-fixture"})
    assert response.status_code == 200, response.text
    assert "sensitive-fixture" not in response.text
    assert "sensitive-fixture" not in test_client.get(connection, headers=headers).text
    assert {m["base_model"] for m in response.json()["models"]} == set(tinker.BASES)

    async def exercise():
        async with async_session_maker() as db:
            org = await db.get(Organization, org_id)
            admin = await db.get(User, me["id"])
            report = await db.get(Report, report_id)
            report.focused_data_source_ids = agents[:1]
            await db.commit()
            ctx = dict(db=db, user=admin, organization=org, report=report, mode="training")

            async def invoke(tool, **kwargs):
                events = [event async for event in tool.run_stream(kwargs, ctx)]
                return events[-1]

            choices = (await invoke(TrainingModelsTool())).payload["output"]
            assert choices["selected"]["harness_id"] == ids[1]
            assert ids[2] not in [h["id"] for h in choices["harnesses"]]
            draft = dict(
                name="Billing assistant", examples=[{"question": str(uuid.uuid4()), "answer": "Paid"} for _ in range(5)]
            )
            assert (await invoke(DatasetTool(), **draft, harness_id=ids[2])).type == "tool.error"
            assert (await invoke(DatasetTool(), **draft, base_model="unsupported")).type == "tool.error"
            runs = []
            for model in choices["providers"][0]["models"]:
                event = await invoke(DatasetTool(), **draft, harness_id=ids[0], base_model=model["base_model"])
                assert event.type == "tool.end", event.payload
                result = event.payload["output"]
                assert result["harness_id"] == ids[0] and result["base_model"] == model["base_model"]
                runs.append(result)
            assert len({r["id"] for r in runs}) == len(tinker.BASES)
            assert len({r["dataset_version"] for r in runs}) == 1
            ctx["user"] = await db.get(User, member["user_id"])
            assert (await invoke(TrainingModelsTool())).type == "tool.error"
            assert (await invoke(TrainingRunTool(), action="train", run_id=runs[0]["id"])).type == "tool.error"
            return runs[0]["id"]

    rid = asyncio.run(exercise())
    assert test_client.get(f"/api/model-training/runs/{rid}", headers=limited).status_code == 403
    assert test_client.get(f"/api/model-training/runs/{rid}/adapter", headers=limited).status_code == 403
    assert test_client.delete(f"/api/model-training/assignments/{agents[0]}/{rid}", headers=limited).status_code == 403
    assert test_client.get(f"/api/model-training/runs/{rid}", headers=headers).json()["status"] == "draft"
