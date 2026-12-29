"""Replacing the content of an agent's file.

Saved queries name their files by id. A replaced file keeps its id, so what
was built on it (here: a scheduled broadcast) reads the new content on its
next run, and the version before it can be brought back.

Steps are written directly: they come from the agent and have no public
create API.
"""
import asyncio
import io
import os
import uuid
from datetime import UTC, datetime

import pandas as pd
import pytest
from sqlalchemy import select

from app.dependencies import async_session_maker
from app.models.broadcast import BroadcastDelivery, BroadcastRun
from app.models.file import File
from app.models.report_file_association import report_file_association
from app.models.step import Step
from app.services.step_files import source_files_record
from tests.e2e.rbac.conftest import bootstrap_admin, grant_resource, invite_user_to_org  # noqa: F401 -- fixtures
from tests.e2e.rbac.test_broadcasts import _create, _seed_step, cast, launched  # noqa: F401 -- fixtures
from tests.fixtures.http import auth_headers

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CODE = ("def generate_df(ds_clients, excel_files):\n    import pandas as pd\n"
        "    return pd.read_excel(excel_files[0].path, sheet_name=0)\n")


def _workbook(rows) -> bytes:
    out = io.BytesIO()
    pd.DataFrame(rows).to_excel(out, index=False)
    return out.getvalue()


async def _row(model, row_id):
    async with async_session_maker() as db:
        return await db.get(model, row_id)


async def _bodies(run_id) -> list:
    async with async_session_maker() as db:
        rows = (await db.execute(select(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run_id).order_by(BroadcastDelivery.position))).scalars().all()
        return [d.body for d in rows]


@pytest.fixture
def agent_file(cast, create_data_source, create_report, test_client, tmp_path):  # noqa: F811
    """An agent with a targets workbook in its library, and requests on it."""
    c = cast()
    token, org = c["admin"]["token"], c["org"]
    db_path = tmp_path / "empty.sqlite"
    db_path.touch()
    ds = create_data_source(name=f"agent_{uuid.uuid4().hex[:6]}", type="sqlite",
                            config={"database": str(db_path)}, credentials={}, user_token=token, org_id=org)
    c["ds"] = ds["id"]
    # Shared with everyone, so the recipients can be sent its data.
    shared = test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=auth_headers(token, org))
    assert shared.status_code == 200, shared.text
    c["report"] = create_report(title="Targets", user_token=token, org_id=org, data_sources=[ds["id"]])
    c["rows"] = lambda a, b: [{"email": c["rep1"]["email"], "target": a}, {"email": c["rep2"]["email"], "target": b}]

    def call(method, path="", who=None, **kw):
        return test_client.request(method, f"/api/data_sources/{c['ds']}/files{path}",
                                   headers=auth_headers((who or c["admin"])["token"], org), **kw)

    def send(method, path, rows, name="targets.xlsx", who=None):
        return call(method, path, who, files={"file": (name, io.BytesIO(_workbook(rows)), XLSX)})

    c["call"], c["send"] = call, send
    made = send("POST", "", c["rows"](10, 20))
    assert made.status_code == 200, made.text
    c["file"] = made.json()["id"]
    return c


def _broadcast(test_client, c, *, recorded=True) -> str:
    """A broadcast whose recipients table is read from the agent's file."""
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], c["rows"](10, 20)))

    async def record():
        async with async_session_maker() as db:
            step = await db.get(Step, step_id)
            step.code = CODE
            if recorded:
                step.source_files = source_files_record([await db.get(File, c["file"])], only=True)
            else:  # it reads the conversation's own files
                await db.execute(report_file_association.insert().values(
                    report_id=c["report"]["id"], file_id=c["file"]))
            await db.commit()
    asyncio.run(record())
    made = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                   message={"subject": "Hi", "template": "Target {{target}}"})
    assert made.status_code == 200, made.text
    return made.json()["broadcast"]["id"]


def _fire(broadcast_id) -> list:
    from app.services.broadcast_service import broadcast_service
    run_id = asyncio.run(broadcast_service.fire_scheduled(broadcast_id))
    run = asyncio.run(_row(BroadcastRun, run_id))
    assert run.status != "failed", run.error
    return asyncio.run(_bodies(run_id))


@pytest.mark.e2e
def test_a_scheduled_broadcast_reads_the_replaced_content_and_the_restored_one(agent_file, test_client, launched):  # noqa: F811
    c = agent_file
    broadcast = _broadcast(test_client, c)
    assert c["call"]("GET", f"/{c['file']}/usage").json() == {
        "broadcasts": 1, "dashboards": 0, "other_agents": 0, "can_replace": True}
    before = _fire(broadcast)

    replaced = c["send"]("PUT", f"/{c['file']}/content", c["rows"](333, 444))
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["id"] == c["file"]
    assert replaced.json()["replaced_at"] and replaced.json()["restored"] is False
    after = _fire(broadcast)
    assert ["333" in after[0], "444" in after[1]] == [True, True] and after != before
    assert "333" in str(asyncio.run(_row(File, c["file"])).preview)

    assert c["call"]("POST", f"/{c['file']}/restore").json()["restored"] is True
    assert _fire(broadcast) == before
    assert c["call"]("GET").json()[0]["restored"] is True

    # Restoring again undoes the restore.
    assert c["call"]("POST", f"/{c['file']}/restore").json()["restored"] is False
    assert _fire(broadcast) == after


@pytest.mark.e2e
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "saved_before_files_were_recorded"])
def test_new_samples_read_the_replaced_content(agent_file, test_client, launched, recorded):  # noqa: F811
    c = agent_file
    broadcast = _broadcast(test_client, c, recorded=recorded)
    url, headers = f"/api/broadcasts/{broadcast}/sample", auth_headers(c["admin"]["token"], c["org"])

    def samples():
        made = test_client.post(url, json={}, headers=headers)
        assert made.status_code == 200, made.text
        return " ".join(d["body"] for d in made.json()["samples"])
    assert "10" in samples()
    assert c["send"]("PUT", f"/{c['file']}/content", c["rows"](333, 444)).status_code == 200
    assert "333" in samples()
    assert c["call"]("POST", f"/{c['file']}/restore").status_code == 200
    assert "333" not in samples()


@pytest.mark.e2e
@pytest.mark.parametrize("saved", [True, False], ids=["after_the_commit", "before_the_commit"])
def test_an_interrupted_replace_never_loses_the_live_content(agent_file, saved):
    """A client that goes away cancels the request at any await."""
    from fastapi import UploadFile

    from app.models.organization import Organization
    from app.models.user import User
    from app.services.file_replace import replace_file

    c = agent_file
    before = asyncio.run(_row(File, c["file"])).path
    folder = os.path.dirname(before)
    stored = set(os.listdir(folder))

    async def interrupted():
        async with async_session_maker() as db:
            user, org = await db.get(User, c["admin"]["user_id"]), await db.get(Organization, c["org"])
            commit = db.commit

            async def cut():
                if saved:
                    await commit()
                raise asyncio.CancelledError
            db.commit = cut
            upload = UploadFile(io.BytesIO(_workbook(c["rows"](7, 8))), filename="targets.xlsx")
            try:
                await replace_file(db, c["ds"], c["file"], upload, user, org)
            except asyncio.CancelledError:
                return True
    assert asyncio.run(interrupted())
    file = asyncio.run(_row(File, c["file"]))
    assert (file.path != before) is saved
    assert all(os.path.exists(p) for p in file.stored_paths)
    added = {n for n in set(os.listdir(folder)) - stored if n.endswith("_targets.xlsx")}
    assert (os.path.basename(file.path) in added) is saved
    assert saved or not any(_holds(os.path.join(folder, n), 7) for n in added)


def _holds(path, target) -> bool:
    return target in pd.read_excel(path)["target"].tolist()


@pytest.mark.e2e
def test_only_dashboards_whose_live_release_reads_the_file_are_counted(agent_file):
    from app.models.artifact import Artifact
    from app.models.artifact_release import ArtifactRelease, artifact_release_file_association
    from app.models.query import Query

    c = agent_file
    org, user = c["org"], c["admin"]["user_id"]

    def count():
        return c["call"]("GET", f"/{c['file']}/usage").json()["dashboards"]

    async def release(db, artifact, reads):
        """A release that lists the file; only its query says if it is read."""
        made = ArtifactRelease(artifact_id=artifact.id, organization_id=org, content={}, status="ready")
        db.add(made)
        await db.flush()
        await db.execute(artifact_release_file_association.insert().values(
            artifact_release_id=made.id, file_id=c["file"]))
        query = Query(title="Q", artifact_release_id=made.id, organization_id=org, user_id=user)
        db.add(query)
        await db.flush()
        step = Step(title="Q", slug=uuid.uuid4().hex, status="success", query_id=query.id, code=CODE,
                    source_files={"ids": [c["file"] if reads else "another"], "only": True})
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        return made.id

    async def publish(artifact_id, reads):
        async with async_session_maker() as db:
            artifact = await db.get(Artifact, artifact_id) if artifact_id else Artifact(
                organization_id=org, created_by=user, title="D")
            db.add(artifact)
            await db.flush()
            artifact.published_release_id = await release(db, artifact, reads)
            await db.commit()
            return artifact.id

    async def delete(artifact_id):
        async with async_session_maker() as db:
            (await db.get(Artifact, artifact_id)).deleted_at = datetime.now(UTC).replace(tzinfo=None)
            await db.commit()

    first = asyncio.run(publish(None, True))
    second = asyncio.run(publish(None, False))
    assert count() == 1
    asyncio.run(publish(second, True))
    assert count() == 2
    asyncio.run(publish(first, False))  # its older release still reads the file
    assert count() == 1
    asyncio.run(delete(second))
    assert count() == 0


@pytest.mark.e2e
def test_uploading_the_same_name_again_still_adds_a_separate_file(agent_file):
    c = agent_file
    again = c["send"]("POST", "", c["rows"](1, 2))
    assert again.status_code == 200 and again.json()["id"] != c["file"]
    assert len(c["call"]("GET").json()) == 2


@pytest.mark.e2e
def test_only_one_version_back_is_kept_and_deleting_the_file_removes_it(agent_file, test_client):
    c = agent_file
    paths = [asyncio.run(_row(File, c["file"])).path]
    for n in (2, 3):
        assert c["send"]("PUT", f"/{c['file']}/content", c["rows"](n, n)).status_code == 200
        paths.append(asyncio.run(_row(File, c["file"])).path)
    assert [os.path.exists(p) for p in paths] == [False, True, True]

    gone = test_client.delete(f"/api/files/{c['file']}", headers=auth_headers(c["admin"]["token"], c["org"]))
    assert gone.status_code == 204, gone.text
    assert not any(os.path.exists(p) for p in paths)


@pytest.mark.e2e
def test_a_replacement_of_another_type_and_a_restore_with_nothing_before_are_refused(agent_file):
    c = agent_file
    path = asyncio.run(_row(File, c["file"])).path
    other = c["send"]("PUT", f"/{c['file']}/content", c["rows"](1, 1), name="targets.csv")
    assert (other.status_code, other.json()["error_code"]) == (400, "file.replace_type")
    none = c["call"]("POST", f"/{c['file']}/restore")
    assert (none.status_code, none.json()["error_code"]) == (409, "file.no_previous_version")
    assert asyncio.run(_row(File, c["file"])).path == path


@pytest.mark.e2e
def test_replacing_needs_manage_on_every_agent_that_holds_the_file(agent_file, create_data_source, grant_resource,  # noqa: F811
                                                                    tmp_path):
    c = agent_file
    member = c["plain"]
    put = lambda who=None: c["send"]("PUT", f"/{c['file']}/content", c["rows"](5, 5), who=who)  # noqa: E731
    assert put(member).status_code == 403
    assert c["call"]("GET", f"/{c['file']}/usage", member).status_code == 403

    grant_resource(resource_type="data_source", resource_id=c["ds"], principal_type="user",
                   principal_id=member["user_id"], permissions=["manage"],
                   user_token=c["admin"]["token"], org_id=c["org"])
    assert put(member).status_code == 200

    # A copied agent shares the file (agent_clone_service); the link is
    # written directly to keep the copy itself out of this test.
    copy = create_data_source(name=f"copy_{uuid.uuid4().hex[:6]}", type="sqlite",
                              config={"database": str(tmp_path / "empty.sqlite")}, credentials={},
                              user_token=c["admin"]["token"], org_id=c["org"])

    async def link():
        from app.models.data_source_file_association import data_source_file_association as links
        async with async_session_maker() as db:
            await db.execute(links.insert().values(data_source_id=copy["id"], file_id=c["file"]))
            await db.commit()
    asyncio.run(link())
    assert c["call"]("GET", f"/{c['file']}/usage", member).json()["can_replace"] is False
    refused = put(member)
    assert (refused.status_code, refused.json()["error_code"]) == (403, "file.replace_shared")
    assert c["call"]("POST", f"/{c['file']}/restore", member).status_code == 403
    assert put().status_code == 200


@pytest.mark.e2e
def test_a_file_of_another_agent_is_not_found(agent_file, create_data_source, tmp_path):
    c = agent_file
    other = create_data_source(name=f"other_{uuid.uuid4().hex[:6]}", type="sqlite",
                               config={"database": str(tmp_path / "empty.sqlite")}, credentials={},
                               user_token=c["admin"]["token"], org_id=c["org"])
    c["ds"] = other["id"]
    assert c["send"]("PUT", f"/{c['file']}/content", c["rows"](1, 1)).status_code == 404
