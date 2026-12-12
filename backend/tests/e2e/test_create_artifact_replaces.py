"""create_artifact + replaces_artifact_id — new artifact vs next version.

Decision D3: the tool's default is a NEW artifact (its own parent, v1, its
own row in the chat summary) even when the report already has one. Only an
explicit `replaces_artifact_id` — the planner passes it for "rebuild from
scratch" asks — makes the result the next VERSION of that artifact. A target
that doesn't match this report+mode falls back to a new artifact and says so
in the observation, so the planner is never silently misled.

Render validation is stubbed out (it needs Playwright + a repair LLM);
these tests are about which row the tool mints, not about rendering.

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_create_artifact_replaces.py --db=sqlite
"""
import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.user import User
from app.models.visualization import Visualization
from app.models.widget import Widget


def _run(coro):
    return asyncio.run(coro)


PAGE_CODE = '<script type="text/babel">function App() { return null }</script>'


def _make_report(create_report, create_user, login_user, whoami, title):
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]
    report = create_report(title=title, user_token=user_token, org_id=org_id, data_sources=[])
    return report, user_token, org_id


async def _seed_viz(report_id: str):
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        widget = Widget(title=f"W {suffix}", slug=f"w-{suffix}", report_id=report_id)
        db.add(widget)
        await db.flush()
        query = Query(
            title="Q", report_id=report_id, widget_id=widget.id,
            organization_id=report.organization_id, user_id=report.user_id,
        )
        db.add(query)
        await db.flush()
        step = Step(
            title="S", slug=f"s-{suffix}", status="success",
            widget_id=widget.id, query_id=query.id, code="",
            data={"rows": [{"artist": "Queen", "revenue": 10}],
                  "columns": [{"field": "artist"}, {"field": "revenue"}]},
            created_at=datetime.utcnow() - timedelta(hours=1),
        )
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        viz = Visualization(
            title="Viz", status="success", report_id=report_id,
            query_id=query.id, view={"type": "bar_chart"},
        )
        db.add(viz)
        await db.flush()
        await db.commit()
        return str(viz.id)


@pytest.fixture()
def stub_render_validation(monkeypatch):
    """Skip Playwright: report the authored code as rendering cleanly."""
    from app.ai.tools.implementations.create_artifact import CreateArtifactTool

    async def _clean(self, code, artifact_data, mode, runtime_ctx, **kwargs):
        yield {"code": code, "clean": True, "screenshot": None,
               "errors": [], "repair_attempts": 0}

    monkeypatch.setattr(CreateArtifactTool, "_validate_and_repair_stream", _clean)


async def _run_create(report_id: str, tool_input: dict):
    from app.ai.tools.implementations.create_artifact import CreateArtifactTool

    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        user = await db.get(User, report.user_id)
        organization = await db.get(Organization, report.organization_id)
        runtime_ctx = {"db": db, "report": report, "user": user, "organization": organization}
        events = []
        async for evt in CreateArtifactTool().run_stream(tool_input, runtime_ctx):
            events.append(evt)
    ends = [e for e in events if e.type == "tool.end"]
    assert ends, f"no tool.end event in {[e.type for e in events]}"
    return ends[-1].payload


async def _version_row(version_id: str):
    from app.services.artifact_service import ArtifactService
    async with async_session_maker() as db:
        row = await ArtifactService().get(db, version_id)
        assert row is not None
        return {"artifact_id": str(row.artifact_id), "version": row.version,
                "title": row.title, "mode": row.mode}


@pytest.mark.e2e
def test_without_replaces_every_call_starts_a_new_artifact(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation
):
    report, _token, _org = _make_report(create_report, create_user, login_user, whoami, "D3 default")
    viz_id = _run(_seed_viz(report["id"]))

    base = {"prompt": "build", "mode": "page", "code": PAGE_CODE, "visualization_ids": [viz_id]}
    first = _run(_run_create(report["id"], {**base, "title": "Sales"}))
    second = _run(_run_create(report["id"], {**base, "title": "Inventory"}))
    assert first["output"].get("artifact_id"), first
    assert second["output"].get("artifact_id"), second

    a = _run(_version_row(first["output"]["artifact_id"]))
    b = _run(_version_row(second["output"]["artifact_id"]))
    assert a["version"] == 1 and b["version"] == 1
    assert a["artifact_id"] != b["artifact_id"], (
        "two create calls without replaces_artifact_id must mint two artifacts"
    )


@pytest.mark.e2e
def test_replaces_makes_the_next_version_of_that_artifact(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation
):
    report, _token, _org = _make_report(create_report, create_user, login_user, whoami, "Rebuild")
    viz_id = _run(_seed_viz(report["id"]))

    base = {"prompt": "build", "mode": "page", "code": PAGE_CODE, "visualization_ids": [viz_id]}
    first = _run(_run_create(report["id"], {**base, "title": "Sales"}))
    v1_id = first["output"]["artifact_id"]

    rebuild = _run(_run_create(report["id"], {
        **base, "title": None, "replaces_artifact_id": v1_id,
    }))
    assert rebuild["output"].get("artifact_id"), rebuild

    v1 = _run(_version_row(v1_id))
    v2 = _run(_version_row(rebuild["output"]["artifact_id"]))
    assert v2["artifact_id"] == v1["artifact_id"], "the rebuild must join the same artifact"
    assert v2["version"] == 2
    assert v2["title"] == "Sales", "no title passed — the parent's title carries over"
    assert "v2" in rebuild["observation"]["summary"]


@pytest.mark.e2e
def test_mismatched_replaces_falls_back_to_a_new_artifact(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation
):
    report_a, token, org_id = _make_report(create_report, create_user, login_user, whoami, "Report A")
    report_b = create_report(title="Report B", user_token=token, org_id=org_id, data_sources=[])
    viz_a = _run(_seed_viz(report_a["id"]))
    viz_b = _run(_seed_viz(report_b["id"]))

    first = _run(_run_create(report_a["id"], {
        "prompt": "build", "mode": "page", "code": PAGE_CODE,
        "visualization_ids": [viz_a], "title": "A's dashboard",
    }))
    foreign_version_id = first["output"]["artifact_id"]

    # Rebuild in report B naming report A's artifact: refused, falls back.
    fallback = _run(_run_create(report_b["id"], {
        "prompt": "build", "mode": "page", "code": PAGE_CODE,
        "visualization_ids": [viz_b], "title": "B's dashboard",
        "replaces_artifact_id": foreign_version_id,
    }))
    assert fallback["output"].get("artifact_id"), fallback

    foreign = _run(_version_row(foreign_version_id))
    minted = _run(_version_row(fallback["output"]["artifact_id"]))
    assert minted["artifact_id"] != foreign["artifact_id"]
    assert minted["version"] == 1
    assert "NEW artifact was created instead" in fallback["observation"]["summary"], (
        "the fallback must be stated in the observation so the planner is not misled"
    )


@pytest.mark.e2e
def test_duplicate_and_list_speak_artifact_id(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation
):
    """REST layer: the list carries artifact_id, and "Use this version"
    (duplicate) stays inside the source's own chain at max+1."""
    report, token, org_id = _make_report(create_report, create_user, login_user, whoami, "REST")
    viz_id = _run(_seed_viz(report["id"]))
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    base = {"prompt": "build", "mode": "page", "code": PAGE_CODE, "visualization_ids": [viz_id]}
    dash_v1 = _run(_run_create(report["id"], {**base, "title": "Dash"}))["output"]["artifact_id"]
    dash_v2 = _run(_run_create(report["id"], {
        **base, "replaces_artifact_id": dash_v1,
    }))["output"]["artifact_id"]
    other_v1 = _run(_run_create(report["id"], {**base, "title": "Other"}))["output"]["artifact_id"]

    listed = test_client.get(f"/api/artifacts/report/{report['id']}", headers=headers)
    assert listed.status_code == 200, listed.text
    by_id = {a["id"]: a for a in listed.json()}
    assert all("artifact_id" in a for a in by_id.values())
    assert by_id[dash_v1]["artifact_id"] == by_id[dash_v2]["artifact_id"]
    assert by_id[other_v1]["artifact_id"] != by_id[dash_v1]["artifact_id"]

    # Give Dash v1 a REAL thumbnail file first. The copy-thumbnail branch
    # issues a second UPDATE-flush on the new row, which used to expire the
    # title/mode read-throughs and crash response serialization with
    # MissingGreenlet — the exact "Use this version" failure seen on real
    # data, invisible while test artifacts had no thumbnail.
    async def _give_thumbnail():
        from app.services.thumbnail_service import ThumbnailService
        from sqlalchemy import update
        from app.models.artifact import ArtifactVersion
        path = ThumbnailService.UPLOADS_DIR / f"{dash_v1}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x89PNG\r\n\x1a\n")
        async with async_session_maker() as db:
            await db.execute(
                update(ArtifactVersion)
                .where(ArtifactVersion.id == dash_v1)
                .values(thumbnail_path=f"thumbnails/{dash_v1}.png")
            )
            await db.commit()
    _run(_give_thumbnail())

    # Revert to Dash v1: continues DASH's chain (v3), untouched by Other.
    reverted = test_client.post(f"/api/artifacts/{dash_v1}/duplicate", headers=headers)
    assert reverted.status_code == 200, reverted.text
    body = reverted.json()
    assert body["artifact_id"] == by_id[dash_v1]["artifact_id"]
    assert body["version"] == 3
    assert body["title"] == "Dash", "title must survive the thumbnail-copy flush (expire_on_flush)"


@pytest.mark.e2e
@pytest.mark.parametrize('with_resources', [False, True])
def test_non_analytical_pages_keep_a_stable_resource_identity(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation,
    update_organization_settings, with_resources,
):
    report, token, org = _make_report(create_report, create_user, login_user, whoami, 'Non analytical app')
    update_organization_settings({'enable_artifact_resources': {'value': True}}, user_token=token, org_id=org)
    definitions = [{'name': 'notes', 'fields': {'title': {'type': 'string', 'required': True}}}] if with_resources else []
    result = _run(_run_create(report['id'], {'prompt': 'A small app', 'code': PAGE_CODE, 'resources': definitions}))
    output = result['output']
    assert output.get('artifact_id'), result.get('observation')
    saved = _run(_version_row(output['artifact_id']))
    assert output['resource_artifact_id'] == saved['artifact_id']
    response = test_client.get(f"/api/artifacts/{saved['artifact_id']}/runtime/resources",
        headers={'Authorization': 'Bearer '+token, 'X-Organization-Id': org})
    assert response.status_code == 200
    assert {item['name'] for item in response.json()['items']} == ({'notes'} if with_resources else set())

@pytest.mark.e2e
@pytest.mark.parametrize('resupply', [False, True])
def test_resource_rebuild_preserves_definitions_data_and_sdk_metadata(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation,
    update_organization_settings, resupply,
):
    report, token, org = _make_report(create_report, create_user, login_user, whoami, 'Rebuild app')
    update_organization_settings({'enable_artifact_resources': {'value': True}}, user_token=token, org_id=org)
    definitions = [{'name': 'n' * 63, 'fields': {'title': {'type': 'string', 'required': True}}}]
    first = _run(_run_create(report['id'], {'prompt': 'Notes', 'code': PAGE_CODE, 'resources': definitions}))
    assert first['output'].get('artifact_id'), first
    version = first['output']['artifact_id']
    parent = first['output']['resource_artifact_id']
    headers = {'Authorization': 'Bearer '+token, 'X-Organization-Id': org}
    base = f'/api/artifacts/{parent}/runtime'
    created = test_client.post(base+'/collections/'+definitions[0]['name']+'/records', headers=headers, json={'action':'create','data':{'title':'Retain this'},'idempotency_key':str(uuid.uuid4())})
    assert created.status_code == 200, created.text
    second = _run(_run_create(report['id'], {'prompt':'Rebuild the layout','code':PAGE_CODE,'replaces_artifact_id':version,'resources':definitions if resupply else []}))
    assert second['output'].get('artifact_id'), second
    saved = test_client.get('/api/artifacts/'+second['output']['artifact_id'],headers=headers).json()
    assert saved['artifact_id'] == parent
    assert saved['content']['sdk_version'] == 1
    assert definitions[0]['name'] in saved['content']['resource_requirements']
    rows = test_client.post(base+'/collections/'+definitions[0]['name']+'/records',headers=headers,json={'action':'list'}).json()['items']
    assert rows[0]['data']['title'] == 'Retain this'
    assert test_client.get(base+'/resources',headers=headers).json()['items'][0]['revision'] == 1
    changed = [{**definitions[0], 'permissions': {'read': {'audience': 'public'}}}]
    rejected = _run(_run_create(report['id'], {'prompt':'Rebuild','code':PAGE_CODE,'replaces_artifact_id':saved['id'],'resources':changed}))
    assert not rejected['output'].get('success')
    assert test_client.get(base+'/resources',headers=headers).json()['items'][0]['permissions']['read']['audience'] != 'public'


@pytest.mark.parametrize("enabled", [False, True])
def test_page_ui_remains_pinned_across_rollout(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation, monkeypatch, enabled
):
    report, _, _ = _make_report(create_report, create_user, login_user, whoami, "UI history")
    base = {"prompt": "build", "mode": "page", "code": PAGE_CODE,
            "visualization_ids": [_run(_seed_viz(report["id"]))]}
    if enabled:
        monkeypatch.delenv("BOW_ARTIFACT_UI_V1", raising=False)
    else:
        monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "0")
    first = _run(_run_create(report["id"], base))["output"]["artifact_id"]
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", str(int(not enabled)))
    second = _run(_run_create(report["id"], {**base, "replaces_artifact_id": first}))["output"]["artifact_id"]

    async def read(version_id):
        from app.services.artifact_service import ArtifactService
        from app.services.artifact_payload import collect_artifact_payload
        async with async_session_maker() as db:
            row = await ArtifactService().get(db, version_id)
            return row.content, await collect_artifact_payload(db, row)

    if not enabled:
        upgraded = _run(_run_create(report["id"], {**base, "replaces_artifact_id": second, "upgrade_ui": True}))
        _, new_payload = _run(read(upgraded["output"]["artifact_id"]))
        assert new_payload["runtime"]["ui_version"] == 1

    for version in (first, second):
        content, payload = _run(read(version))
        assert content.get("ui_version") == (1 if enabled else None)
        assert payload["runtime"].get("ui_version") == content.get("ui_version")


@pytest.mark.e2e
def test_ui_page_can_be_edited_and_exported_after_rollback(
    create_report, create_user, login_user, whoami, test_client, monkeypatch, tmp_path,
):
    from tests.e2e.test_html_export_offline import BROWSER_AVAILABLE, _export, _open_offline
    if not BROWSER_AVAILABLE:
        pytest.skip("Requires vendored libraries and Chromium")
    from playwright.async_api import async_playwright
    from tests.e2e.test_edit_artifact_chart_viz import _edit

    report, _, _ = _make_report(create_report, create_user, login_user, whoami, "UI lifecycle")
    viz_id = _run(_seed_viz(report["id"]))
    code = '''<script type="text/babel">
setTheme('ledger');
function App() {
  const v = vizById("VIZ_ID");
  return <UI.Dashboard title="Annual report">
    <UI.MetricGroup><UI.Metric label="Revenue" viz={v} value={v.rows[0].revenue}/></UI.MetricGroup>
  </UI.Dashboard>
}
ReactDOM.createRoot(document.getElementById("root")).render(<App/>);
</script>'''.replace("VIZ_ID", viz_id)
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "1")
    created = _run(_run_create(report["id"], {
        "prompt": "review", "mode": "page", "code": code, "visualization_ids": [viz_id],
    }))
    assert created["output"].get("render_checked"), created["observation"]
    original = created["output"]["artifact_id"]
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "0")
    edited = _edit(report["id"], original, "Annual report", "Revised report")
    assert edited["output"].get("success"), edited["observation"]
    assert edited["output"]["render_checked"]

    async def check():
        async with async_playwright() as pw:
            for version, title in [(original, "Annual report"), (edited["output"]["artifact_id"], "Revised report")]:
                browser, ctx = await _open_offline(pw, await _export(version), tmp_path)
                try:
                    assert await ctx.page.locator("h1").inner_text() == title
                    assert "10" in await ctx.page.inner_text("#root")
                    assert not ctx.blocked
                    assert not ctx.console_errors
                finally:
                    await browser.close()
    _run(check())


def test_first_open_across_client_versions(
    create_report, create_user, login_user, whoami, test_client, stub_render_validation, monkeypatch,
):
    import json
    import os
    from pathlib import Path

    from tests.e2e.dashboards.dashboard_setup import publish

    report, token, org = _make_report(create_report, create_user, login_user, whoami, "First open")
    monkeypatch.setenv("BOW_ARTIFACT_UI_V1", "1")
    code = """<script type="text/babel">
setTheme("ledger");
ReactDOM.createRoot(document.getElementById("root")).render(
  <UI.Dashboard title="Quarterly overview" eyebrow="Sales">
    <UI.MetricGroup>
      <UI.Metric label="Revenue" value="$42,600"/>
      <UI.Metric label="Orders" value="710"/>
      <UI.Metric label="Average order" value="$60"/>
    </UI.MetricGroup>
  </UI.Dashboard>
);
</script>"""
    result = _run(_run_create(report["id"], {"prompt": "Quarterly overview", "mode": "page", "code": code}))
    vid = result["output"]["artifact_id"]
    headers = {"Authorization": "Bearer " + token, "X-Organization-Id": org}
    browser = {**headers, "Sec-Fetch-Dest": "empty"}
    aid = result["output"]["resource_artifact_id"]
    publish(aid)
    for path in (
        f"/api/artifacts/report/{report['id']}/latest", f"/api/artifacts/{vid}",
        f"/api/d/{aid}/draft/content", f"/api/d/{aid}/content",
    ):
        responses = [test_client.get(path, headers=h) for h in (
            browser, {**browser, "X-Artifact-UI": "1"}, headers,
        )]
        assert all(r.status_code == 200 for r in responses)
        old, current, raw = (r.json() for r in responses)
        if (folder := os.getenv("BOW_FIRST_OPEN")) and path.endswith("/latest"):
            for name, page in (("old", old), ("current", current)):
                payload = {k: page.get(k) for k in ("compiled_js", "compiled_js_key")}
                payload["code"] = page["content"]["code"]
                (Path(folder) / f"{name}.json").write_text(json.dumps(payload))
        assert current["content"] == raw["content"]
        assert current["content"]["ui_version"] == 1
        assert old["content"]["code"].endswith(current["content"]["code"])
        assert old["content"]["code"] != current["content"]["code"]
        assert not old.get("compiled_js")
        for response in responses:
            assert "X-Artifact-UI" in response.headers["vary"]
            assert "Sec-Fetch-Dest" in response.headers["vary"]
