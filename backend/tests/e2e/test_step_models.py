import asyncio
import uuid

from app.ai.tools.implementations.model_training import DatasetTool, PredictTool, TrainingRunTool
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.user import User


def test_step_decision_lifecycle(
    test_client, create_user, login_user, whoami, create_report, create_data_source, monkeypatch
):
    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    agent = create_data_source(name="Orders", type="sqlite", user_token=token, org_id=org_id)["id"]
    report_id = create_report(user_token=token, org_id=org_id, data_sources=[agent])["id"]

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
            trained = await invoke(TrainingRunTool(), action="train", run_id=run_id)
            assert trained["metrics"]["evaluation"]["auc"] > 0.95
            await invoke(TrainingRunTool(), action="deploy", run_id=run_id)
            future = await save([{"days": 1}, {"days": 490}])
            prediction = await invoke(PredictTool(), step_id=future.id, run_id=run_id)
            result = await db.get(Step, prediction["step_id"])
            assert [r["prediction"] for r in result.data["rows"]] == ["False", "True"]
            assert result.widget_id and result.widget_id == result.query.widget_id
            assert result.query.default_step_id == result.id
            await invoke(TrainingRunTool(), action="undeploy", run_id=run_id)
            events = [e async for e in PredictTool().run_stream({"step_id": future.id, "run_id": run_id}, ctx)]
            assert events[-1].type == "tool.error"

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
            for action in ("train", "deploy", "enable"):
                await invoke(TrainingRunTool(), run_id=router["id"], action=action, agent_ids=[agent])
            pick = await model_router.trained_router_pick(db, org, user, report, options, "investigation", 0.6)
            assert pick.model == options[1]
            withheld = await model_router.trained_router_pick(db, org, user, report, options[:1], "investigation", 0.6)
            assert withheld.model is None
            await invoke(TrainingRunTool(), run_id=router["id"], action="undeploy")
            assert await model_router.trained_router_pick(db, org, user, report, options, "lookup", 0.6) is None

    asyncio.run(exercise())
