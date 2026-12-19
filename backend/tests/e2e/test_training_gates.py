"""The checks a training run has to clear before data is trained on and before a model ships."""

import asyncio
import uuid

import numpy as np

from app.ai.tools.implementations.model_training import DatasetTool, TrainingRunTool
from app.dependencies import async_session_maker
from app.models.llm_model import LLMModel
from app.models.organization import Organization
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.user import User
from tests.e2e.rbac import conftest as rbac

invite_member = rbac.invite_user_to_org


def test_training_gates(
    test_client, create_user, login_user, whoami, create_report, create_data_source, monkeypatch, invite_member
):
    from app.ai.code_execution.sandbox_llm import SandboxLLM
    from app.services.model_training import decision, jobs, service

    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}
    agent = create_data_source(name="Support", type="sqlite", user_token=token, org_id=org_id)["id"]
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
                return step.id

            async def call(tool, context=ctx, **args):
                events = [event async for event in tool.run_stream(args, context)]
                return events[-1]

            async def ok(tool, **args):
                event = await call(tool, **args)
                assert event.type == "tool.end", event.payload
                return event.payload["output"]

            async def refused(tool, context=ctx, **args):
                event = await call(tool, context, **args)
                assert event.type == "tool.error", event.payload
                return event.payload["error"]

            async def train(run_id):
                await ok(TrainingRunTool(), action="train", run_id=run_id)
                await asyncio.gather(*tuple(jobs._tasks))
                return await ok(TrainingRunTool(), action="status", run_id=run_id)

            def draft(step, **extra):
                return {
                    "step_id": step,
                    "model_type": "decision",
                    "agent_ids": [agent],
                    "input_columns": ["prompt"],
                    "target_column": "topic",
                    "question": "Topic?",
                    **extra,
                }

            learnable = await save(
                [
                    {
                        "prompt": f"{'refund' if i % 2 else 'shipping'} ticket {i}",
                        "topic": "billing" if i % 2 else "delivery",
                    }
                    for i in range(120)
                ]
            )

            # 1. The simple engine trains, ships and answers with no transformer at all.
            def no_transformer(_):
                raise AssertionError("the words engine must not touch the encoder")

            monkeypatch.setattr(decision, "encode_batch", no_transformer)
            words = await ok(DatasetTool(), name="Topics", engine="words", **draft(learnable))
            assert words["engine"] == "words" and words["gate"] is None
            assert words["primary_metric"] == "accuracy"
            assert set(words["metrics"]["baselines"]) == {"majority", "words"}
            assert "tokens" not in words["metrics"] and "length_check" not in words["metrics"]
            trained = await train(words["id"])
            assert trained["status"] == "trained", trained
            assert trained["gate"]["passed"] and trained["gate"]["basis"] == "cv", trained["gate"]
            ready = await ok(TrainingRunTool(), action="deploy", run_id=words["id"])
            assert ready["gate"]["override"] is None
            helper = SandboxLLM(organization_id=org.id, user_id=user.id, report_id=report.id)
            answers = await helper.acall(
                "decide",
                {
                    "values": [{"prompt": "refund for order"}, {"prompt": "shipping delay"}],
                    "model": ready["output_model_id"],
                    "spec": {
                        "questions": {"topic": {"q": "Topic?", "type": "choice", "choices": ["billing", "delivery"]}}
                    },
                },
            )
            assert [a["topic"]["a"] for a in answers["answers"]] == ["billing", "delivery"]

            # 2. A model that learned nothing is not deployable on the planner's say-so.
            monkeypatch.setattr(decision, "encode_batch", lambda rows: (np.ones((len(rows), 2)), len(rows)))
            noise = await save(
                [
                    {"prompt": f"ticket {i}", "topic": "billing" if (i * 7919) % 13 < 6 else "delivery"}
                    for i in range(120)
                ]
            )
            monkeypatch.setattr(decision, "token_counts", lambda records: [12] * len(records))
            # LoRA-style settings a planner may add out of habit do not shrink the head's budget.
            weak = await ok(DatasetTool(), name="Guess", recipe={"epochs": 2, "learning_rate": 0.0002}, **draft(noise))
            stored = (await service.get_run(db, org, user, weak["id"])).recipe
            assert stored["max_epochs"] > 5 and len(stored["learning_rates"]) > 1 and "epochs" not in stored
            assert weak["metrics"]["tokens"]["max"] == 12
            weak_trained = await train(weak["id"])
            assert weak_trained["status"] == "trained" and weak_trained["gate"]["passed"] is False, weak_trained["gate"]
            assert "override_reason" in await refused(TrainingRunTool(), action="deploy", run_id=weak["id"])
            assert (await ok(TrainingRunTool(), action="status", run_id=weak["id"]))["status"] == "trained"
            assert await db.get(LLMModel, weak["id"]) is None
            # Someone who cannot manage the agent cannot sign the override either.
            viewer = await db.get(User, member["user_id"])
            await refused(
                TrainingRunTool(),
                {**ctx, "user": viewer},
                action="deploy",
                run_id=weak["id"],
                override_reason="I would like this deployed",
            )
            assert await db.get(LLMModel, weak["id"]) is None
            forced = await ok(
                TrainingRunTool(), action="deploy", run_id=weak["id"], override_reason="Shadow test against the queue"
            )
            assert forced["status"] == "ready"
            override = forced["gate"]["override"]
            assert override["user_id"] == me["id"] and override["action"] == "deploy"
            assert override["verdict"] == weak_trained["gate"]["reason"]
            assert forced["gate"]["passed"] is False

            # 3. Examples the encoder would reject fail at the draft, with a count, not mid-training.
            monkeypatch.setattr(decision, "token_counts", lambda records: [40] * (len(records) - 3) + [5000] * 3)
            message = await refused(DatasetTool(), name="Long", **draft(learnable))
            assert "3 of 120" in message and "5000" in message
            monkeypatch.setattr(decision, "token_counts", lambda records: None)
            unchecked = await ok(DatasetTool(), name="Unchecked", **draft(learnable))
            assert unchecked["metrics"]["length_check"] == "unavailable"

            # 4. Run history that lost its provenance columns is refused: eval cases could not be held out.
            # The marker is what create_data leaves on a report that read builtin:bow;
            # set directly because no route writes it without running the sandbox.
            report.bow_source_access = {"organization_id": org.id, "scope_ids": [agent], "principal_id": user.id}
            await db.commit()
            assert "run_id or report_id" in await refused(DatasetTool(), name="Blind", **draft(learnable))
            traced = await save(
                [
                    {
                        "prompt": f"{'refund' if i % 2 else 'shipping'} ticket {i}",
                        "topic": "billing" if i % 2 else "delivery",
                        "report_id": f"conversation-{i // 2}",
                    }
                    for i in range(120)
                ]
            )
            kept = await ok(DatasetTool(), name="Traced", **draft(traced))
            assert kept["metrics"]["reserved_evals"] == 0
            return words["id"], weak["id"]

    words_id, weak_id = asyncio.run(exercise())
    listed = {run["id"]: run for run in test_client.get("/api/model-training/runs", headers=headers).json()}
    assert listed[words_id]["gate"]["passed"] is True
    assert listed[weak_id]["gate"]["override"]["reason"] == "Shadow test against the queue"
    outsider = {"Authorization": "Bearer " + member["token"], "X-Organization-Id": org_id}
    assert test_client.get(f"/api/model-training/runs/{weak_id}", headers=outsider).status_code == 403
