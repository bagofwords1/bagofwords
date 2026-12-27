import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from app.ai.model_router import RoutingController, assigned_agent_model
from app.ai.tools.implementations.model_training import DatasetTool, TrainingRunTool
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.services.completion_service import CompletionService
from app.services.model_training import aws


def test_train_deploy_and_route(
    test_client, create_user, login_user, whoami, create_report, create_data_source, monkeypatch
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
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}
    source = create_data_source(name="Triage", type="sqlite", user_token=token, org_id=org_id)
    report = create_report(user_token=token, org_id=org_id, data_sources=[source["id"]])
    config = {
        "region": "us-east-1",
        "bucket": "test-bucket",
        "endpoint": "shared",
        "base_component": "base",
        "revision": "f" * 40,
        "role_arn": "arn:aws:iam::123456789012:role/demo",
        "training_hourly_usd": 1,
        "endpoint_hourly_usd": 2,
        "access_key_id": "fixture-key",
        "secret_access_key": "fixture-secret",
    }
    res = test_client.put("/api/model-training/connection", headers=headers, json=config)
    assert res.status_code == 200, res.text
    assert "fixture-secret" not in res.text
    monkeypatch.setattr(aws, "hosting_rate", lambda _: 3.0)
    monkeypatch.setattr(aws, "serving_context_window", lambda _: 32768)
    submit = Mock()
    monkeypatch.setattr(aws, "submit", submit)
    monkeypatch.setattr(
        aws,
        "progress",
        lambda *_: (
            {
                "TrainingJobStatus": "Completed",
                "SecondaryStatus": "Completed",
                "BillableTimeInSeconds": 40,
                "ModelArtifacts": {"S3ModelArtifacts": "s3://test-bucket/adapter"},
            },
            [],
            {"correct": 1, "total": 1},
        ),
    )
    monkeypatch.setattr(aws, "attach", lambda *_: "InService")

    async def exercise():
        async with async_session_maker() as db:
            org = await db.get(Organization, org_id)
            user = await db.get(User, me["id"])
            conversation = await db.get(Report, report["id"])
            conversation.focused_data_source_ids = [source["id"]]
            await db.commit()
            ctx = {"mode": "training", "organization": org, "user": user, "report": conversation, "db": db}

            async def invoke(tool, args):
                events = [event async for event in tool.run_stream(args, ctx)]
                assert events[-1].type == "tool.end", events[-1].payload
                return events[-1].payload["output"]

            draft = await invoke(
                DatasetTool(),
                {
                    "name": "Triage v1",
                    "agent_ids": [source["id"]],
                    "examples": [{"question": f"Case {i}", "answer": "Review"} for i in range(5)],
                },
            )
            assert draft["metrics"]["samples"] == {"train": 3, "validation": 1, "test": 1}

            async def act(action):
                return await invoke(
                    TrainingRunTool(), {"action": action, "run_id": draft["id"], "agent_ids": [source["id"]]}
                )

            assert (await act("train"))["status"] == "training"
            await act("train")
            submit.assert_called_once()
            assert (await act("status"))["metrics"]["evaluation"]["correct"] == 1
            assert (await act("deploy"))["status"] == "ready"
            await act("enable")
            specialist = await assigned_agent_model(db, org, user, conversation)
            assert specialist.id == draft["id"]
            assert specialist.context_window_tokens == 32768
            completions = CompletionService()
            baseline = SimpleNamespace(id="org-default", model_id="general", model_kind="chat")
            monkeypatch.setattr(completions.llm_service, "get_default_model", AsyncMock(return_value=baseline))
            monkeypatch.setattr(
                type(completions.llm_service), "get_default_model_for_report", AsyncMock(return_value=baseline)
            )
            monkeypatch.setattr("app.ee.license.has_feature", lambda _: True)
            monkeypatch.setattr(
                Organization,
                "get_settings",
                AsyncMock(return_value=SimpleNamespace(get_config=lambda _: SimpleNamespace(value=True))),
            )
            resolved, _, metadata = await completions._resolve_completion_models(db, org, user, conversation, None)
            assert resolved.id == baseline.id and metadata["baseline_model_id"] == baseline.id
            from app.ai.model_router import build_routing_question, build_route_model_schema, resolve_routing_candidates
            choices = await resolve_routing_candidates(db, org, user, report=conversation)
            ids = {option["value"] for option in build_routing_question(choices)["choices"]}
            ref = f"agent-{str(specialist.id)[:8]}"
            assert {ref, baseline.model_id}.issubset(ids)
            from app.ai.context_profiles import shorten_schema
            schema = build_route_model_schema(choices)
            for profile in ("compact", "slim"):
                description = shorten_schema(schema, profile, "route_model")["properties"]["model"]["description"]
                assert "specialist" in description and ref in description
            assert set(build_route_model_schema(choices)["properties"]["model"]["enum"]) == ids
            monkeypatch.setattr(
                Organization,
                "get_settings",
                AsyncMock(return_value=SimpleNamespace(get_config=lambda _: SimpleNamespace(value=False))),
            )
            start, _, scoped = await completions._resolve_completion_models(db, org, user, conversation, None)
            assert start.id == baseline.id and scoped["specialist_only"]
            eligible = await resolve_routing_candidates(db, org, user, report=conversation, specialist_only=True)
            assert {m.id for m in eligible} == {specialist.id, baseline.id}
            conversation.model_id = "explicit-pin"
            resolved, _, metadata = await completions._resolve_completion_models(db, org, user, conversation, None)
            assert resolved.id == baseline.id and not metadata
            conversation.model_id = None
            agent = SimpleNamespace(
                db=db,
                organization=org,
                head_completion=SimpleNamespace(user=user),
                report=conversation,
                model=None,
                _apply_routed_model=Mock(),
            )
            controller = RoutingController(agent, [specialist])
            assert (await controller.apply(ref, "Agent specialist"))["routed"]
            conversation.focused_data_source_ids = []
            assert not (await controller.apply(specialist.model_id, "Scope changed"))["routed"]
            conversation.focused_data_source_ids = [source["id"]]
            with monkeypatch.context() as scope:
                no_manage = SimpleNamespace(has_resource_permission=lambda *_: False)
                scope.setattr(
                    "app.services.model_training.service.resolve_permissions", AsyncMock(return_value=no_manage)
                )
                denied = [
                    event
                    async for event in TrainingRunTool().run_stream({"run_id": draft["id"], "action": "status"}, ctx)
                ]
                assert denied[-1].type == "tool.error"
            monkeypatch.setattr(aws, "detach", lambda *_: True)
            assert (await act("undeploy"))["status"] == "retired"
            assert await assigned_agent_model(db, org, user, conversation) is None
            assert (await act("deploy"))["status"] == "ready"
            assert await assigned_agent_model(db, org, user, conversation) is None
            assert (await act("undeploy"))["status"] == "retired"
            monkeypatch.setattr(aws, "attach", lambda *_: "Failed")
            assert (await act("deploy"))["status"] == "deployment_failed"
            assert (await act("undeploy"))["status"] == "retired"
            return draft["id"]

    run_id = asyncio.run(exercise())
    res = test_client.get(f"/api/model-training/runs/{run_id}", headers=headers)
    assert res.status_code == 200 and res.json()["status"] == "retired"


def test_reviewed_trace_lineage(test_client, create_user, login_user, whoami, create_report, create_data_source):
    """A reviewed user prompt and terminal assistant decision form a pair only in authorized scope."""
    from sqlalchemy import insert

    from app.models.agent_execution import AgentExecution, execution_exposed_agents
    from app.models.completion import Completion
    from app.models.plan_decision import PlanDecision
    from app.services.model_training.service import reviewed_examples

    identity = create_user()
    token = login_user(identity["email"], identity["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    assert test_client.put(
        "/api/organization/settings",
        headers={"Authorization": f"Bearer {token}", "X-Organization-Id": org_id},
        json={"config": {"model_training": {"value": True}}},
    ).status_code == 200
    ds = create_data_source(name="Investigations", type="sqlite", user_token=token, org_id=org_id)
    report = create_report(user_token=token, org_id=org_id, data_sources=[ds["id"]])

    async def exercise():
        async with async_session_maker() as db:
            org, user = await db.get(Organization, org_id), await db.get(User, me["id"])
            head = Completion(
                report_id=report["id"],
                role="user",
                prompt={"content": "Case record"},
                response_score=5,
                judge_json={"response": {"score": 5}},
            )
            db.add(head)
            await db.flush()
            system = Completion(report_id=report["id"], parent_id=head.id, role="system")
            db.add(system)
            await db.flush()
            execution = AgentExecution(
                completion_id=system.id,
                user_id=user.id,
                report_id=report["id"],
                organization_id=org.id,
                status="success",
            )
            db.add(execution)
            await db.flush()
            db.add(PlanDecision(agent_execution_id=execution.id, analysis_complete=True, assistant="Escalate"))
            await db.execute(insert(execution_exposed_agents).values(execution_id=execution.id, agent_id=ds["id"]))
            await db.commit()

            async def extract():
                return await reviewed_examples(db, org, user, [ds["id"]])

            assert await extract() == [(report["id"], "Case record", "Escalate", execution.id)]
            execution.is_eval_run = True
            await db.commit()
            assert not await extract()
            execution.is_eval_run = False
            head.judge_json = {}
            await db.commit()
            assert not await extract()
            head.judge_json = {"response": {"score": 5}}
            await db.execute(
                insert(execution_exposed_agents).values(execution_id=execution.id, agent_id="outside-scope")
            )
            await db.commit()
            assert not await extract()

    asyncio.run(exercise())


def test_hosted_adapter_tool_schema_preserves_parameters():
    from app.ai.llm.clients.sagemaker_client import compact_tool_schema

    schema = {
        "type": "object",
        "title": "Tool arguments",
        "properties": {
            "description": {"type": "string", "maxLength": 32, "description": "Verbose documentation"},
            "kind": {"anyOf": [{"enum": ["close", "escalate"]}, {"type": "null"}]},
        },
        "required": ["description"],
        "additionalProperties": False,
    }
    compact = compact_tool_schema(schema)
    assert compact["properties"]["description"] == {"type": "string", "maxLength": 32}
    assert compact["properties"]["kind"] == schema["properties"]["kind"]
    assert compact["required"] == ["description"] and compact["additionalProperties"] is False


def test_adapter_context_retry_keeps_evidence_and_permissions():
    from botocore.exceptions import ClientError

    from app.ai.llm.clients.sagemaker_client import SageMakerClient
    from app.ai.llm.types import ToolSpec

    client = object.__new__(SageMakerClient)
    messages = [{"role": "user", "content": "Evidence from the selected agent"}]
    attempts = []

    def invoke(component, payload):
        assert component == "my-adapter" and payload["messages"] == messages
        attempts.append([tool["function"]["name"] for tool in payload["tools"]])
        if len(attempts) == 1:
            raise ClientError(
                {"Error": {"Code": "ModelError", "Message": "maximum context length is 32768"}}, "InvokeEndpoint"
            )
        return "ok"

    client._invoke = invoke
    tools = [
        ToolSpec(name=n, description=n, input_schema={"type": "object"})
        for n in ["route_model", "inspect_data", "other_action"]
    ]
    assert client._call("my-adapter", messages, tools) == "ok"
    assert attempts == [["route_model", "inspect_data", "other_action"], ["route_model", "inspect_data"]]
