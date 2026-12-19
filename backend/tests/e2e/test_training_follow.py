"""A started training job is followed by the call that started it, where the harness lets a call outlive its turn."""

import asyncio
import threading
import uuid

import numpy as np

from app.ai.tools.implementations.model_training import DatasetTool, TrainingRunTool
from app.dependencies import async_session_maker
from app.models.model_training import ModelTrainingRun
from app.models.organization import Organization
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.user import User


def test_train_follows_its_job_and_stop_ends_it(
    test_client, create_user, login_user, whoami, create_report, create_data_source, monkeypatch
):
    from app.services.model_training import decision, jobs

    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    agent = create_data_source(name="Support", type="sqlite", user_token=token, org_id=org_id)["id"]
    report_id = create_report(user_token=token, org_id=org_id, data_sources=[agent])["id"]

    # The encoder is the slow part of a real job. Here it waits for the test,
    # so "still running" is a state the test controls, not a race.
    release = threading.Event()
    entered = threading.Event()

    def encode(records):
        entered.set()
        assert release.wait(30), "the test never released the encoder"
        return np.array([[float("refund" in r["prompt"]), 1.0] for r in records]), len(records)

    monkeypatch.setattr(decision, "encode_batch", encode)
    monkeypatch.setattr(decision, "token_counts", lambda records: [10] * len(records))

    async def exercise():
        async with async_session_maker() as db:
            org = await db.get(Organization, org_id)
            user = await db.get(User, me["id"])
            report = await db.get(Report, report_id)
            report.focused_data_source_ids = [agent]
            query = Query(report_id=report.id, organization_id=org.id, user_id=user.id)
            db.add(query)
            await db.flush()
            rows = [
                {
                    "prompt": f"{'refund' if i % 2 else 'shipping'} ticket {i}",
                    "topic": "billing" if i % 2 else "delivery",
                }
                for i in range(120)
            ]
            step = Step(slug="step-" + uuid.uuid4().hex, query_id=query.id, data={"rows": rows}, status="success")
            db.add(step)
            await db.flush()
            query.default_step_id = step.id
            await db.commit()
            base = {"db": db, "user": user, "organization": org, "report": report, "mode": "training"}

            async def draft(name):
                events = [
                    event
                    async for event in DatasetTool().run_stream(
                        {
                            "name": name,
                            "step_id": step.id,
                            "model_type": "decision",
                            "agent_ids": [agent],
                            "input_columns": ["prompt"],
                            "target_column": "topic",
                        },
                        base,
                    )
                ]
                assert events[-1].type == "tool.end", events[-1].payload
                return events[-1].payload["output"]["id"]

            async def status_of(run_id):
                async with async_session_maker() as fresh:
                    return (await fresh.get(ModelTrainingRun, run_id)).status

            # 1. Without a harness that can background the call, train returns at once, as before.
            plain = await draft("Plain")
            events = [e async for e in TrainingRunTool().run_stream({"action": "train", "run_id": plain}, dict(base))]
            assert events[-1].payload["output"]["status"] == "training"
            assert not [e for e in events if e.type == "tool.progress"]
            release.set()
            await asyncio.gather(*tuple(jobs._tasks))
            assert await status_of(plain) == "trained"

            # 2. With one, the same call stays with the job and ends with the scorecard.
            release.clear()
            entered.clear()
            followed = await draft("Followed")
            ready = asyncio.Event()
            ctx = {
                **base,
                "session_maker": async_session_maker,
                "sigkill_event": asyncio.Event(),
                "_background_hard_timeout_s": 600,
                "_background_ready": ready,
            }
            seen = []
            async for event in TrainingRunTool().run_stream({"action": "train", "run_id": followed}, ctx):
                seen.append(event)
                if event.type == "tool.progress" and not release.is_set():
                    # The call said it may leave the turn's session before it began waiting.
                    assert ready.is_set()
                    assert await status_of(followed) == "training"
                    # What the harness does at detach: the turn's session is gone.
                    ctx["db"] = None
                    release.set()
            assert [e.type for e in seen][0] == "tool.start" and seen[-1].type == "tool.end", seen[-1].payload
            assert any(e.type == "tool.progress" for e in seen)
            final = seen[-1].payload
            assert final["output"]["status"] == "trained"
            assert final["output"]["gate"]["passed"] is True
            assert final["output"]["metrics"]["evaluation"]["total"] > 0
            assert "guidance" in final["observation"]
            await asyncio.gather(*tuple(jobs._tasks))

            # 3. Stopping the step stops the job it was following.
            release.clear()
            entered.clear()
            halted = await draft("Halted")
            kill = asyncio.Event()
            ctx = {
                **base,
                "session_maker": async_session_maker,
                "sigkill_event": kill,
                "_background_hard_timeout_s": 600,
                "_background_ready": asyncio.Event(),
            }
            seen = []
            async for event in TrainingRunTool().run_stream({"action": "train", "run_id": halted}, ctx):
                seen.append(event)
                if event.type == "tool.progress":
                    kill.set()
            assert seen[-1].type == "tool.end" and seen[-1].payload["output"]["status"] == "stopped"
            assert await status_of(halted) == "stopped"
            release.set()
            await asyncio.gather(*tuple(jobs._tasks), return_exceptions=True)
            # The worker saw the stop and did not write a result over it.
            assert await status_of(halted) == "stopped"

    asyncio.run(exercise())


def test_the_training_tool_declares_a_budget_that_covers_its_longest_job():
    from app.services.model_training.comparisons import TIMEOUT
    from app.services.model_training.schema import Recipe

    spec = TrainingRunTool().metadata
    longest = Recipe.model_fields["max_seconds"].metadata
    ceiling = next(m.le for m in longest if hasattr(m, "le"))
    assert spec.backgroundable and spec.detach_after_setup
    assert spec.max_background_s >= ceiling + TIMEOUT
    assert spec.default_wait_s < 60
    # Drafting is quick and stays a plain call.
    assert not DatasetTool().metadata.backgroundable
