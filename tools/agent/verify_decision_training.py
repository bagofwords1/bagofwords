"""Local feedback loop with real history. Run against a disposable BOW DB copy.

The teacher only receives tool usage buckets or tool names. The local head sees prompts.
Optional comparison models receive the held-out prompts.
The report owner, agent permissions and query execution policy still apply.
"""

import argparse
import asyncio
import json

import main  # noqa: F401  register all application mappers
from app.ai.registry import ToolRegistry
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.report import Report
from app.models.step import Step
from app.models.user import User
from app.schemas.query_schema import QueryCreate, QueryRunRequest
from app.services.model_training import service
from app.services.query_service import QueryService


async def exercise(args):
    async with async_session_maker() as db:
        report = await db.get(Report, args.report)
        if not report or report.mode != "training" or not report.focused_data_source_ids:
            raise ValueError("Choose a private Train chat with the contributing agents in focus")
        org = await db.get(Organization, report.organization_id)
        user = await db.get(User, report.user_id)
        await service.authorize(db, org, user, report.focused_data_source_ids)
        ctx = {"report": report, "user": user, "organization": org, "mode": "training", "db": db}
        registry = ToolRegistry()
        queries = QueryService()

        async def table(title, code):
            query = await queries.create_query(db, QueryCreate(report_id=report.id, title=title), org.id, user.id)
            _, result = await queries.run_query_new_step(
                db, query.id, QueryRunRequest(code=code, title=title), org.id, user.id
            )
            if result["status"] != "success":
                raise RuntimeError(result.get("status_reason") or "Query failed")
            return await db.get(Step, result["id"])

        async def invoke(tool_name, **params):
            events = [event async for event in registry.get(tool_name).run_stream(params, ctx)]
            if events[-1].type != "tool.end":
                raise RuntimeError(events[-1].payload.get("error"))
            return events[-1].payload["output"]

        # A plumbing check. The historical outcome supplies the answer to the teacher.
        # The student has to infer it from the user's prompt alone.
        source = {
            "dataset": "runs",
            "query": args.filter,
            "time_range": {"relative": "90d"},
            "columns": ["run_id", "report_id", "prompt", "tool_count", "eval"],
        }
        query_code = f"""def generate_df(ds_clients, excel_files, llm):
    df = ds_clients['bow'].execute_query({source!r})
    df = df.loc[(df['eval']==False) & df.prompt.notna() & df.tool_count.notna()].drop_duplicates('prompt').copy()
"""
        if args.outcome:
            calls = dict(source, dataset="tool_calls", columns=["run_id", "tool", "status"])
            query_code += f"""
    calls = ds_clients['bow'].execute_query({calls!r})
    counts = df.run_id.map(calls.run_id.value_counts()).fillna(0)
    df = df.loc[counts == df.tool_count].copy()
    df['target'] = df.run_id.isin(calls.loc[calls.tool=='create_data','run_id']).map({{True:'yes',False:'no'}})
    qs = {{'depth':{{'type':'choice','q':'Does this tool create a new data table? Answer yes for create_data and no for other tools.','choices':['yes','no']}}}}
    calls['vote'] = llm.decide(calls[['tool']], qs, model={args.teacher!r})['depth']
    df['teacher'] = df.run_id.isin(calls.loc[calls.vote=='yes','run_id']).map({{True:'yes',False:'no'}})
    df.loc[df.run_id.isin(calls.loc[calls.vote.isna(),'run_id']), 'teacher'] = None
    return df[['run_id','report_id','prompt','target','teacher']]
"""
            question = "Will the agent call create_data for this prompt?"
            choices = ["yes", "no"]
        else:
            query_code += f"""
    df['evidence'] = df.tool_count.map(lambda n: 'Multiple tool calls' if n>=3 else 'Simple tool usage')
    qs = {{'depth':{{'type':'choice','q':'Is tool usage multi or simple? Multiple tool calls => multi, simple tool usage => simple.','choices':['multi','simple']}}}}
    df['teacher'] = llm.decide(df[['evidence']], qs, model={args.teacher!r})['depth']
    return df[['run_id','report_id','prompt','teacher']]
"""
            question = "Will this prompt require three or more tool calls?"
            choices = ["simple", "multi"]
        step = await table("Tool usage labels", query_code)
        draft = await invoke(
            "prepare_training",
            step_id=step.id,
            model_type="decision",
            name="Data creation" if args.outcome else "Tool usage",
            input_columns=["prompt"],
            target_column="target" if args.outcome else "teacher",
            teacher_column="teacher" if args.outcome else None,
            label_source="outcome" if args.outcome else "teacher",
            group_column="report_id",
            question=question,
            compute_hourly_usd=args.hourly,
            monthly_cases=args.volume,
            baseline_cost_per_case_usd=args.baseline,
            compare_models=args.compare_model,
        )

        async def action(name):
            return await invoke("model_training_run", run_id=draft["id"], action=name)

        state = await action("train")
        while state["status"] == "training":
            await asyncio.sleep(1)
            state = await action("status")
        if state["status"] != "trained":
            raise RuntimeError(state["failure"] or state["status"])
        if args.compare_model:
            while any(r["status"] in {"queued", "running"} for r in state["metrics"]["comparisons"].values()):
                await asyncio.sleep(1)
                state = await action("status")
            rows = state["metrics"]["comparisons"]
            if not rows or not all(r["status"] == "complete" for r in rows.values()):
                raise RuntimeError("A comparison did not complete")
            repeated = await invoke(
                "model_training_run", run_id=draft["id"], action="compare", compare_models=args.compare_model
            )
            if repeated["metrics"]["comparisons"] != rows:
                raise RuntimeError("Repeated comparison was not reused")
        print(json.dumps(state["metrics"], indent=2))
        deployed = await action("deploy")
        try:
            spec = {"usage": {"type": "choice", "choices": choices, "q": question}}
            shadow = await table(
                "Shadow decisions",
                f"""def generate_df(ds_clients, excel_files, llm):
    df = ds_clients['bow'].execute_query({dict(source, limit=6)!r})
    return llm.decide(df[['prompt']], {spec!r}, model={deployed["output_model_id"]!r}, with_proba=True)
""",
            )
            rows = shadow.data["rows"]
            if not rows or not all(r["usage"] in choices and 0 <= r["usage_p"] <= 1 for r in rows):
                raise RuntimeError("Invalid shadow decisions")
            print("Decisions verified", len(rows))
        finally:
            if (await action("undeploy"))["status"] != "retired":
                raise RuntimeError("Failed to retire the deployment")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, help="Train report ID on the disposable copy")
    parser.add_argument("--filter", required=True, help="BOW Diagnosis filter")
    parser.add_argument("--teacher", required=True, help="Teacher model record or model ID")
    parser.add_argument("--outcome", action="store_true", help="Use observed create_data calls as the label")
    parser.add_argument("--compare-model", action="append", default=[], help="Send held-out prompts to this baseline")
    parser.add_argument("--hourly", type=float)
    parser.add_argument("--baseline", type=float)
    parser.add_argument("--volume", type=int)
    asyncio.run(exercise(parser.parse_args()))
