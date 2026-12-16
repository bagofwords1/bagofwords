"""Exercise the real planner loop with only the LLM and embedding boundaries scripted."""

from datetime import datetime, timedelta

import numpy as np

from tests.e2e import test_forced_build_turn as scripted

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
    monkeypatch,
):
    from app.services.model_training import decision

    env, provider = training_env, training_provider
    client, h = test_client, env["h"]
    kw = {"user_token": env["token"], "org_id": env["org_id"]}
    agent = create_data_source(name="Invoices", type="sqlite", **kw)["id"]
    me = client.get("/api/users/whoami", headers=h).json()["id"]
    for i in range(8):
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
        "/api/organization/settings", headers=h, json={"config": {"enable_sandbox_llm": {"value": True}}}
    )
    assert settings.status_code == 200, settings.text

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
    assert len(step["data"]["rows"]) == 16
    runs = ask(
        "Prepare a decision model from the runs table.",
        (
            "train_model",
            {
                "name": "Outcomes",
                "step_id": step["id"],
                "input_columns": ["prompt"],
                "question": "Outcome?",
                "target_column": "status",
                "model_type": "decision",
            },
        ),
    )
    assert len(runs) == 1 and runs[0]["status"] == "draft", runs
    assert sum(runs[0]["metrics"]["samples"].values()) == 16
    monkeypatch.setattr(
        decision,
        "encode_batch",
        lambda rows: (np.array([[float("success" in row["prompt"]), 1.0] for row in rows]), len(rows)),
    )

    def action(name):
        return ask(name, ("model_training_run", {"run_id": runs[0]["id"], "action": name}))[0]

    assert not any("predict" in names for names, _ in provider.offered)
    run = action("train")
    if run["status"] == "training":
        run = action("status")
    assert run["status"] == "trained", run
    model = action("deploy")["output_model_id"]
    assert model
    code = f"""def generate_df(ds_clients, excel_files, llm):
    df = ds_clients["bow"].execute_query({{"dataset":"runs","query":"agent:Invoices","columns":["prompt"]}})
    return llm.decide(df[["prompt"]], {{"outcome":{{"type":"choice","choices":["success","error"],"q":"Outcome?"}}}},model={model!r},with_proba=True)
"""
    ask("Score the runs", table("Score outcomes"))
    scores = saved("Score outcomes")["data"]["rows"]
    assert len(scores) == 16
    assert {r["outcome"] for r in scores} == {"success", "error"}
    assert all(0.5 <= r["outcome_p"] <= 1 for r in scores)
    assert action("undeploy")["status"] == "retired"
