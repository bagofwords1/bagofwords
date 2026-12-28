"""A rerun gives a saved step's code the files it was written for.

Generated code reaches its files by position (`excel_files[0].path`). When the
conversation holds several files and the agent named one, every later run (a
scheduled broadcast, a rerun, the query editor, a published dashboard) has to
pass that one too, not whichever the conversation lists first.

The step, its files and the create_data call that made it are written
directly: they come from the agent and have no public create API.
"""
import asyncio
import uuid

import pandas as pd
import pytest

from app.dependencies import async_session_maker
from app.models.agent_execution import AgentExecution
from app.models.completion import Completion
from app.models.file import File
from app.models.report_file_association import report_file_association
from app.models.step import Step
from app.models.tool_execution import ToolExecution
from app.services.step_files import source_files_record
from tests.e2e.dashboards.dashboard_setup import own
from tests.e2e.dashboards.test_dashboard_publish import (  # noqa: F401 -- fixtures
    _copies,
    _finish,
    _json,
    _post,
    _status,
    drawn,
    spawned,
)
from tests.e2e.rbac.conftest import bootstrap_admin, invite_user_to_org  # noqa: F401 -- fixtures
from tests.e2e.rbac.test_broadcasts import _create, _seed_step, cast, launched  # noqa: F401 -- fixtures
from tests.fixtures.http import auth_headers

CODE = ("def generate_df(ds_clients, excel_files):\n    import pandas as pd\n"
        "    return pd.read_excel(excel_files[0].path, sheet_name=0)\n")
MESSAGE = {"subject": "Hi", "template": "Target {{target}}"}


def _write_files(tmp_path, rows) -> list:
    """Two CSVs attached first, then the workbook the code reads."""
    for name in ("flat.csv", "groups.csv"):
        pd.DataFrame([{"other": 1}]).to_csv(tmp_path / name, index=False)
    pd.DataFrame(rows).to_excel(tmp_path / "targets.xlsx", index=False)
    return [str(tmp_path / n) for n in ("flat.csv", "groups.csv", "targets.xlsx")]


async def _attach(report_id, user_id, org_id, paths) -> list:
    ids = []
    async with async_session_maker() as db:
        for n, path in enumerate(paths):
            # Ids in the order attached, so whichever way the conversation
            # lists its files, the one the code reads is never first.
            f = File(id=f"{n}{str(uuid.uuid4())[1:]}", filename=path.rsplit("/", 1)[-1], path=path, content_type="text/plain",
                     user_id=user_id, organization_id=org_id)
            db.add(f)
            await db.flush()
            await db.execute(report_file_association.insert().values(report_id=report_id, file_id=str(f.id)))
            ids.append(str(f.id))
        await db.commit()
    return ids


async def _record(step_id, file_ids, *, only=True, column=True, code=CODE):
    """What create_data leaves behind: the step's own record, or (a step saved
    before the column existed) only the tool call's arguments."""
    async with async_session_maker() as db:
        step = await db.get(Step, step_id)
        step.code = code
        if column:
            files = [await db.get(File, i) for i in file_ids]
            step.source_files = source_files_record(files, only=only)
        else:
            from app.models.query import Query
            query = await db.get(Query, str(step.query_id))
            completion = Completion(prompt={"content": "x"}, completion={"content": ""}, status="success",
                                    role="system", report_id=query.report_id, user_id=query.user_id, turn_index=0)
            db.add(completion)
            await db.flush()
            run = AgentExecution(completion_id=completion.id, organization_id=query.organization_id,
                                 user_id=query.user_id, report_id=query.report_id, status="completed")
            db.add(run)
            await db.flush()
            db.add(ToolExecution(agent_execution_id=run.id, tool_name="create_data", status="success", success=True,
                                 arguments_json={"source_file_ids": file_ids}, created_step_id=step_id))
        await db.commit()


async def _get(model, row_id):
    async with async_session_maker() as db:
        return await db.get(model, row_id)


@pytest.fixture
def table(cast, tmp_path):  # noqa: F811
    """A recipients table read from the third file attached to its conversation."""
    c = cast()
    rows = [{"email": c["rep1"]["email"], "target": 10}, {"email": c["rep2"]["email"], "target": 20}]
    who = (c["report"]["id"], c["admin"]["user_id"], c["org"])
    step_id = asyncio.run(_seed_step(*who, rows))
    ids = asyncio.run(_attach(*who, _write_files(tmp_path, rows)))
    c.update(step=step_id, files=ids, query=str(asyncio.run(_get(Step, step_id)).query_id))
    return c


def _targets(data) -> list:
    return [r["target"] for r in (data or {}).get("rows", [])]


@pytest.mark.e2e
@pytest.mark.parametrize("column", [True, False], ids=["recorded", "saved_before_the_column"])
def test_a_scheduled_broadcast_reads_the_file_its_table_was_made_from(table, test_client, launched, column):  # noqa: F811
    from app.models.broadcast import BroadcastRun
    from app.services.broadcast_service import broadcast_service

    c = table
    asyncio.run(_record(c["step"], c["files"][2:], column=column))
    made = _create(test_client, c, c["admin"]["token"], recipients_step_id=c["step"], key_column="email",
                   message=MESSAGE)
    assert made.status_code == 200, made.text
    run_id = asyncio.run(broadcast_service.fire_scheduled(made.json()["broadcast"]["id"]))
    run = asyncio.run(_get(BroadcastRun, run_id))
    assert run.status != "failed", run.error
    assert run.to_send == 2


@pytest.mark.e2e
@pytest.mark.parametrize("column", [True, False], ids=["recorded", "saved_before_the_column"])
def test_the_query_editor_and_viewers_read_the_same_file(table, test_client, column):
    c = table
    asyncio.run(_record(c["step"], c["files"][2:], column=column))
    headers = auth_headers(c["admin"]["token"], c["org"])

    shown = test_client.post(f"/api/queries/{c['query']}/preview", json={"code": CODE}, headers=headers).json()
    assert shown.get("error") is None and _targets(shown["preview"]) == [10, 20]

    # Twice: the second save edits a step no tool call made.
    for _ in range(2):
        saved = test_client.post(f"/api/queries/{c['query']}/run", json={"code": CODE}, headers=headers).json()
        assert saved["step"]["status"] == "success", saved["step"]
        assert _targets(saved["step"]["data"]) == [10, 20]

    from app.services.step_service import StepService

    async def rerun():
        from app.models.user import User
        async with async_session_maker() as db:
            await StepService().rerun_step(db, saved["step"]["id"], current_user=await db.get(User, c["admin"]["user_id"]))
    asyncio.run(rerun())
    assert _targets(asyncio.run(_get(Step, saved["step"]["id"])).data) == [10, 20]


@pytest.mark.e2e
def test_files_attached_later_do_not_move_the_ones_the_code_had(table, test_client):
    """The agent named nothing: the code had the workbook alone, and still
    finds it first now that two more files are attached."""
    c = table
    asyncio.run(_record(c["step"], c["files"][2:], only=False))
    code = CODE.replace("    return pd", "    assert len(excel_files) == 3\n    return pd")
    body = test_client.post(f"/api/queries/{c['query']}/preview", json={"code": code},
                            headers=auth_headers(c["admin"]["token"], c["org"])).json()
    assert body.get("error") is None and _targets(body["preview"]) == [10, 20]


@pytest.mark.e2e
def test_a_file_that_is_gone_is_said_not_replaced_by_another(table, test_client):
    c = table

    async def detach():
        async with async_session_maker() as db:
            await db.execute(report_file_association.delete().where(
                report_file_association.c.file_id == c["files"][2]))
            await db.commit()
    asyncio.run(_record(c["step"], c["files"][2:]))
    asyncio.run(detach())
    headers = auth_headers(c["admin"]["token"], c["org"])
    url = f"/api/queries/{c['query']}/preview"
    assert "no longer available" in test_client.post(url, json={"code": CODE}, headers=headers).json()["error"]

    # Code that reads no file is not held up by it.
    plain = "def generate_df(ds_clients, excel_files):\n    import pandas as pd\n    return pd.DataFrame({'target': [1]})\n"
    body = test_client.post(url, json={"code": plain}, headers=headers).json()
    assert body.get("error") is None and _targets(body["preview"]) == [1]


@pytest.mark.e2e
@pytest.mark.parametrize("column", [True, False], ids=["recorded", "saved_before_the_column"])
def test_a_published_dashboard_reads_the_same_file(corpus, corpus_rows, test_client, spawned, tmp_path, column):  # noqa: F811
    aid = own(corpus_rows, corpus, "conv_three_dash/dash_sales")
    step_id = corpus.ids["conv_three_dash/q_sales/step"]

    async def report_of():
        from app.models.query import Query
        async with async_session_maker() as db:
            query = await db.get(Query, str((await db.get(Step, step_id)).query_id))
            return str(query.report_id), str(query.user_id), str(query.organization_id)
    files = asyncio.run(_attach(*asyncio.run(report_of()), _write_files(tmp_path, [{"target": 10}])))
    asyncio.run(_record(step_id, files[2:], column=column))

    release = _post(test_client, corpus, aid).json()["latest"]["id"]
    _finish(spawned)
    latest = _status(test_client, corpus, aid)["latest"]
    assert latest["status"] == "ready", latest["error"]
    (copy,) = _copies(corpus_rows, release)
    assert _targets(_json(copy["data"])) == [10]
    kept = _json(asyncio.run(_get(Step, copy["step"])).source_files)
    assert kept["ids"] == files[2:] and kept["only"] is True


@pytest.mark.e2e
def test_an_id_the_agent_made_up_reads_no_other_file(table, test_client):
    """Ids from an old tool call were never checked: one that names a file
    outside the conversation is skipped, never loaded."""
    c = table

    async def foreign(path):
        async with async_session_maker() as db:
            f = File(filename="private.xlsx", path=path, content_type="text/plain",
                     user_id=c["rep1"]["user_id"], organization_id=c["org"])
            db.add(f)
            await db.commit()
            return str(f.id)
    private = asyncio.run(foreign("/nowhere/private.xlsx"))
    asyncio.run(_record(c["step"], [private, c["files"][2]], column=False))
    body = test_client.post(f"/api/queries/{c['query']}/preview", json={"code": CODE},
                            headers=auth_headers(c["admin"]["token"], c["org"])).json()
    assert body.get("error") is None and _targets(body["preview"]) == [10, 20]


@pytest.mark.e2e
@pytest.mark.parametrize("named", [True, False], ids=["named", "not_named"])
def test_create_data_keeps_the_files_it_gave_the_code(table, tmp_path, monkeypatch, named):
    """The real tool and the write that saves its step; only the model that
    writes the code is a stand-in."""
    from app.ai.tools.implementations import create_data as create_data_module
    from app.project_manager import ProjectManager

    c = table
    program = CODE if named else CODE.replace("excel_files[0]", "excel_files[2]")

    class _Coder:
        reasoning_ms = None

        def __init__(self, **_kwargs):
            pass

        async def generate_code(self, **_kwargs):
            return program

    async def _no_audit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(create_data_module, "Coder", _Coder)
    monkeypatch.setattr(create_data_module, "log_tool_audit", _no_audit)

    async def create():
        async with async_session_maker() as db:
            files = [await db.get(File, i) for i in c["files"]]
            args = {"title": "Targets", "user_prompt": "targets", "interpreted_prompt": "targets"}
            if named:
                args["source_file_ids"] = [c["files"][2]]
            events = [e async for e in create_data_module.CreateDataTool().run_stream(
                args, {"ds_clients": {}, "excel_files": files})]
            output = events[-1].payload["output"]
            assert output["success"], output
            step = await db.get(Step, c["step"])
            await ProjectManager().finalize_tool_step(
                db, step, code=output["code"], data=output["data"], source_files=output["source_files"],
                organization_id=c["org"])
    asyncio.run(create())
    kept = asyncio.run(_get(Step, c["step"])).source_files
    assert kept == {"ids": c["files"][2:] if named else c["files"], "only": named}
