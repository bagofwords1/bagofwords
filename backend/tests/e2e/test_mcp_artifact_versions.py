"""MCP artifacts: one stable id, edits on the latest version, version guard.

An artifact keeps one id (artifact_id) across its versions; each save is a
version (number + version_id). Through MCP:

- edit_artifact accepts the stable id or any version id, and always builds on
  the conversation's latest version: naming an older version never drops the
  edits made since;
- expected_latest_version rejects a stale edit without saving anything, and
  hands back the latest version and code to build on;
- get_artifact (model-visible) and get_artifact_data (the viewer) read the
  latest version by the stable id, or a given version;
- another user's artifact reads as missing.

Render validation is stubbed (it needs Playwright); the rows the tools mint
and the ids they return are what is under test.

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_mcp_artifact_versions.py --db=sqlite
"""
import asyncio
import json
import uuid

import pytest

from app.dependencies import async_session_maker
from app.models.report import Report
from tests.fixtures.artifact import seed_artifact


def _code(marker: str) -> str:
    return (
        '<script type="text/babel">function App() { return <div className="p-4">'
        + marker + "</div> }</script>"
    )


@pytest.fixture()
def stub_preview(monkeypatch):
    """Skip Playwright: the edited page renders cleanly."""
    from app.ai.tools.implementations.create_artifact import CreateArtifactTool

    async def _clean(self, html, *args, **kwargs):
        return None, []

    monkeypatch.setattr(CreateArtifactTool, "_take_preview_screenshot", _clean)


@pytest.fixture()
def mcp_user(enable_mcp, create_api_key, create_user, login_user, whoami, create_report, test_client):
    """The first call makes the org's admin; later calls invite a member of
    the same organization (the case access control is about: a colleague)."""
    admin: dict = {}

    def _make():
        if not admin:
            user = create_user()
            token = login_user(user["email"], user["password"])
            org_id = whoami(token)["organizations"][0]["id"]
            enable_mcp(user_token=token, org_id=org_id)
            admin.update(token=token, org_id=org_id)
        else:
            org_id = admin["org_id"]
            email = f"mcp-member-{uuid.uuid4().hex[:8]}@example.com"
            r = test_client.post(f"/api/organizations/{org_id}/members",
                                 json={"organization_id": org_id, "email": email, "role": "member"},
                                 headers={"Authorization": f"Bearer {admin['token']}", "X-Organization-Id": org_id})
            assert r.status_code == 200, r.text
            user = create_user(email=email)
            token = login_user(user["email"], user["password"])
        key = create_api_key(user_token=token, org_id=org_id)["key"]
        report = create_report(title=f"Versions {uuid.uuid4().hex[:6]}", user_token=token,
                               org_id=org_id, data_sources=[])

        def call(name, arguments):
            r = test_client.post("/api/mcp", json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }, headers={"X-API-Key": key})
            assert r.status_code == 200, r.text
            return json.loads(r.json()["result"]["content"][0]["text"])

        return {"report_id": report["id"], "call": call}
    return _make


def _seed_two_versions(report_id: str, first: str, second: str):
    async def go():
        async with async_session_maker() as db:
            report = await db.get(Report, report_id)
            latest = await seed_artifact(
                db, report_id=report_id, user_id=str(report.user_id),
                organization_id=str(report.organization_id),
                contents=[{"code": _code(first), "visualization_ids": []},
                          {"code": _code(second), "visualization_ids": []}],
            )
            await db.commit()
            from sqlalchemy import select
            from app.models.artifact import ArtifactVersion
            v1 = (await db.execute(select(ArtifactVersion).where(
                ArtifactVersion.artifact_id == latest.artifact_id, ArtifactVersion.version == 1,
            ))).scalar_one()
            return {"artifact_id": str(latest.artifact_id), "v1_id": str(v1.id), "v2_id": str(latest.id)}
    return asyncio.run(go())


@pytest.mark.e2e
@pytest.mark.parametrize("name_by", ["artifact_id", "old_version_id", "latest_version_id"])
def test_edit_always_builds_on_the_latest_version(mcp_user, stub_preview, name_by):
    u = mcp_user()
    first, second = f"first-{uuid.uuid4().hex[:6]}", f"second-{uuid.uuid4().hex[:6]}"
    ids = _seed_two_versions(u["report_id"], first, second)
    ref = {"artifact_id": ids["artifact_id"], "old_version_id": ids["v1_id"],
           "latest_version_id": ids["v2_id"]}[name_by]

    out = u["call"]("edit_artifact", {
        "report_id": u["report_id"], "artifact_id": ref,
        "edits": [{"find": "p-4", "replace": "p-6"}],
    })

    assert out["success"] is True, out
    assert out["artifact_id"] == ids["artifact_id"]  # stable across edits
    assert out["version"] == 3 and out["based_on_version"] == 2
    assert out["version_id"] not in (ids["v1_id"], ids["v2_id"])
    assert (out.get("note") is not None) == (name_by == "old_version_id")

    latest = u["call"]("get_artifact", {"artifact_id": ids["artifact_id"]})
    assert latest["version"] == 3 and latest["is_latest"] is True
    # v2's change survives and the edit is applied on top of it.
    assert second in latest["code"] and first not in latest["code"]
    assert "p-6" in latest["code"]


@pytest.mark.e2e
def test_stale_expected_version_changes_nothing_and_returns_latest(mcp_user, stub_preview):
    u = mcp_user()
    first, second = f"first-{uuid.uuid4().hex[:6]}", f"second-{uuid.uuid4().hex[:6]}"
    ids = _seed_two_versions(u["report_id"], first, second)

    out = u["call"]("edit_artifact", {
        "report_id": u["report_id"], "artifact_id": ids["artifact_id"],
        "expected_latest_version": 1, "edits": [{"find": "p-4", "replace": "p-8"}],
    })

    assert out["success"] is False and out["conflict"] is True
    assert out["latest_version"] == 2 and second in out["latest_code"]
    after = u["call"]("get_artifact", {"artifact_id": ids["artifact_id"]})
    assert after["version"] == 2 and "p-8" not in after["code"]

    retried = u["call"]("edit_artifact", {
        "report_id": u["report_id"], "artifact_id": ids["artifact_id"],
        "expected_latest_version": out["latest_version"], "edits": [{"find": "p-4", "replace": "p-8"}],
    })
    assert retried["success"] is True and retried["version"] == 3


@pytest.mark.e2e
def test_get_artifact_reads_latest_or_a_given_version(mcp_user):
    u = mcp_user()
    first, second = f"first-{uuid.uuid4().hex[:6]}", f"second-{uuid.uuid4().hex[:6]}"
    ids = _seed_two_versions(u["report_id"], first, second)

    latest = u["call"]("get_artifact", {"artifact_id": ids["artifact_id"]})
    assert latest["success"] is True
    assert latest["artifact_id"] == ids["artifact_id"] and latest["version_id"] == ids["v2_id"]
    assert [v["version"] for v in latest["versions"]] == [2, 1]

    older = u["call"]("get_artifact", {"artifact_id": ids["artifact_id"], "version": 1})
    assert older["version"] == 1 and older["is_latest"] is False and first in older["code"]

    by_version_id = u["call"]("get_artifact", {"artifact_id": ids["v1_id"]})
    assert by_version_id["version"] == 1 and by_version_id["latest_version"] == 2

    # The viewer's data call takes the stable id too, and serves the latest code.
    data = u["call"]("get_artifact_data", {"artifact_id": ids["artifact_id"]})
    assert second in data["code"]


@pytest.mark.e2e
def test_another_users_artifact_reads_as_missing(mcp_user, stub_preview):
    owner, other = mcp_user(), mcp_user()
    ids = _seed_two_versions(owner["report_id"], "a", "b")

    assert other["call"]("get_artifact", {"artifact_id": ids["artifact_id"]})["success"] is False
    assert "error" in other["call"]("get_artifact_data", {"artifact_id": ids["artifact_id"]})
    edit = other["call"]("edit_artifact", {
        "report_id": other["report_id"], "artifact_id": ids["artifact_id"],
        "edits": [{"find": "p-4", "replace": "p-6"}],
    })
    assert edit["success"] is False
