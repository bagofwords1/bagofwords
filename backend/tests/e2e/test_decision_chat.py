"""Exercise the real planner loop with only the LLM and embedding boundaries scripted."""

import json
from datetime import datetime, timedelta

import numpy as np

from tests.e2e import test_forced_build_turn as scripted
from tests.e2e.rbac import conftest as rbac

invite_member = rbac.invite_user_to_org

training_provider = scripted.provider
training_env = scripted.env


def test_chat_can_draft_from_bow_history(
    test_client,
    training_env,
    training_provider,
    create_data_source,
    create_report,
    seed_agent_executions,
    rollup_agent_executions,
    invite_member,
    monkeypatch,
):
    from app.services.model_training import decision

    env, provider = training_env, training_provider
    client, h = test_client, env["h"]
    kw = {"user_token": env["token"], "org_id": env["org_id"]}
    agent = create_data_source(name="Invoices", type="sqlite", **kw)["id"]
    me = client.get("/api/users/whoami", headers=h).json()["id"]
    # Enough conversations for the pooled cross-validation to clear the deployment gate.
    conversations = 20
    for i in range(conversations):
        report = create_report(title=f"Invoices {i}", data_sources=[agent], **kw)
        seed_agent_executions(
            env["org_id"],
            report["id"],
            [
                {
                    "user_id": me,
                    "prompt": f"payment {i} {status}",
                    "status": status,
                    "duration_ms": 150,
                    "created_at": datetime.utcnow() - timedelta(hours=i + 1),
                }
                for status in ("success", "error")
            ],
        )
    rollup_agent_executions()
    rid = client.post(
        "/api/reports", headers=h, json={"title": "Train", "mode": "training", "data_sources": [agent]}
    ).json()["id"]
    assert client.put(f"/api/reports/{rid}", headers=h, json={"mode": "training"}).status_code == 200
    from app.ai.llm.llm import LLM
    from app.ai.llm.types import MessageStopEvent, TextDeltaEvent

    original = LLM.inference_stream_v2

    async def emit(self, **kwargs):
        if kwargs.get("usage_scope") == "create_data.code_gen":
            yield TextDeltaEvent(text=code)
            yield MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")
        else:
            async for event in original(self, **kwargs):
                yield event

    monkeypatch.setattr(LLM, "inference_stream_v2", emit)
    settings = client.put(
        "/api/organization/settings",
        headers=h,
        # With background runs on, a train or compare call stays with its job
        # until it settles. Without it the job would have to win a race with
        # the end of the request that started it.
        json={"config": {"enable_sandbox_llm": {"value": True}, "enable_background_tools": {"value": True}}},
    )
    assert settings.status_code == 200, settings.text

    requests = []
    original_inference = LLM.ainference

    async def classify(self, prompt, *args, **kwargs):
        if "ITEMS:\n" not in str(prompt):
            return await original_inference(self, prompt, *args, **kwargs)
        items = json.loads(prompt.split("ITEMS:\n", 1)[1])
        requests.extend(item["v"] for item in items)
        return json.dumps(
            {"answers": {str(item["i"]): ("error" if "success" in item["v"] else "success") for item in items}}
        )

    monkeypatch.setattr(LLM, "ainference", classify)

    def saved(title):
        queries = client.get("/api/queries", headers=h, params={"report_id": rid}).json()
        query = next((q for q in queries if q["title"] == title), None)
        assert query, queries
        return client.get("/api/queries/" + query["id"], headers=h).json()["default_step"]

    def table(title):
        return (
            "create_data",
            {
                "title": title,
                "interpreted_prompt": title,
                "tables_by_source": [{"data_source_id": "builtin:bow", "tables": ["bow.runs"]}],
            },
        )

    def ask(text, *calls):
        provider.script = [("tool", name, args) for name, args in calls]
        provider.offered.clear()
        response = client.post(
            f"/api/reports/{rid}/completions",
            headers=h,
            params={"background": False},
            json={"prompt": {"content": text, "mode": "training"}},
        )
        assert response.status_code == 200, response.text
        for i, (name, _) in enumerate(calls):
            assert name in provider.offered[i][0], (name, provider.offered[i][0])
        return client.get("/api/model-training/runs", headers=h).json()

    code = """def generate_df(ds_clients, excel_files):
    return ds_clients["bow"].execute_query({"dataset":"runs","query":"agent:Invoices","columns":["prompt","status","run_id","report_id"]})
"""
    ask("Show run history", ("set_report_agents", {"agent_ids": [agent]}), table("Run history"))
    step = saved("Run history")
    assert len(step["data"]["rows"]) == 2 * conversations
    runs = ask(
        "Prepare a decision model from the runs table and compare it with GPT-6.2 Sol.",
        (
            "train_model",
            {
                "compare_models": ["gpt-6.2-sol"],
                "name": "Outcomes",
                "monthly_cases": 10000,
                "compute_hourly_usd": 1,
                "step_id": step["id"],
                "input_columns": ["prompt"],
                "question": "Outcome?",
                "target_column": "status",
                "model_type": "decision",
            },
        ),
    )
    assert len(runs) == 1 and runs[0]["status"] == "draft", runs
    assert sum(runs[0]["metrics"]["samples"].values()) == 2 * conversations
    # The draft already says what a model has to beat, before anything is trained.
    references = runs[0]["metrics"]["baselines"]
    assert references["majority"]["cv"]["total"] == references["words"]["cv"]["total"] == 2 * conversations
    assert references["words"]["cv"]["correct"] > references["majority"]["cv"]["correct"]
    assert runs[0]["gate"] is None
    monkeypatch.setattr(
        decision,
        "encode_batch",
        lambda rows: (np.array([[float("success" in row["prompt"]), 1.0] for row in rows]), len(rows)),
    )

    assert len(runs[0]["metrics"]["comparison_estimates"]) == 1
    assert not requests

    def action(name):
        return ask(name, ("model_training_run", {"run_id": runs[0]["id"], "action": name}))[0]

    assert not any("predict" in names for names, _ in provider.offered)
    run = action("train")
    # One call: the step followed the job and the comparison scheduled after it.
    assert run["status"] == "trained", run
    assert run["metrics"]["comparisons"]
    assert all(row["status"] == "complete" for row in run["metrics"]["comparisons"].values()), run["metrics"][
        "comparisons"
    ]
    assert run["gate"]["passed"] and run["gate"]["basis"] == "cv", run["gate"]
    assert run["metrics"]["evaluation"]["cv"]["total"] == 2 * conversations
    url = "/api/model-training/runs/" + run["id"]
    available = client.get(url + "/comparison-models", headers=h).json()
    first, second = [
        next(m for m in available if m["model_id"] == name)["id"] for name in ("gpt-6.2-sol", "gpt-6-luna")
    ]

    def completed(model_id):
        for _ in range(30):
            result = client.get(url, headers=h).json()
            assert "_predictions" not in result["metrics"]
            row = result["metrics"]["comparisons"][model_id]
            if row["status"] not in ("queued", "running"):
                break
        assert row["status"] == "complete", row
        assert row["answered"] == row["total"] == result["metrics"]["samples"]["test"]
        assert row["correct"] == 0
        return row

    model = action("deploy")["output_model_id"]
    initial = completed(first)
    assert len(requests) == initial["total"]
    assert initial["disagreements"] > 0
    differences = client.get(url + "/disagreements/" + first, headers=h).json()
    assert differences and all(item["student"] != item["other"] for item in differences)
    op = ("model_training_run", {"action": "compare", "run_id": run["id"], "compare_models": [first, second]})
    compared = ask("Compare both models", op)[0]
    assert compared["status"] == "ready" and compared["output_model_id"] == model
    assert completed(first) == initial
    assert completed(second)["total"] == initial["total"]
    assert len(requests) == initial["total"] * 2
    assert requests[: initial["total"]] == requests[initial["total"] :]
    ask("Compare again", op)
    assert len(requests) == initial["total"] * 2
    member = invite_member(org_id=env["org_id"], admin_token=env["token"])
    headers = {"Authorization": "Bearer " + member["token"], "X-Organization-Id": env["org_id"]}
    for path in ("/comparison-models", "/disagreements/" + first):
        assert client.get(url + path, headers=headers).status_code == 403
    assert model
    code = f"""def generate_df(ds_clients, excel_files, llm):
    df = ds_clients["bow"].execute_query({{"dataset":"runs","query":"agent:Invoices","columns":["prompt"]}})
    return llm.decide(df[["prompt"]], {{"outcome":{{"type":"choice","choices":["success","error"],"q":"Outcome?"}}}},model={model!r},with_proba=True)
"""
    ask("Score the runs", table("Score outcomes"))
    scores = saved("Score outcomes")["data"]["rows"]
    assert len(scores) == 2 * conversations
    assert {r["outcome"] for r in scores} == {"success", "error"}
    assert all(0.5 <= r["outcome_p"] <= 1 for r in scores)
    assert action("undeploy")["status"] == "retired"
