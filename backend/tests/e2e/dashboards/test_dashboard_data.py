"""What a reader gets through /d once they are in (phase 4, part B).

Everything comes from the published release: its content, its copied queries
(those the page shows and those its filters and loaded steps need), their
data, embedded files and slide previews. A row of the draft, of another
dashboard or of an older release answers "not found" like a missing one. The
data goes through today's viewer policy, keyed on the dashboard: the owner
sees the snapshot; a reader their own run, the snapshot, or nothing when the
snapshot is one identity's (a personal connection in viewer mode, RLS, an
identity parameter).
"""
import json
import uuid

import pytest
from sqlalchemy import text

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share


def _get(test_client, corpus, path, reader="member"):
    return test_client.get(path, headers=as_(corpus, reader))


def _rows(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _published(corpus, corpus_rows, test_client, key, visibility="internal", **own_kw):
    aid = own(corpus_rows, corpus, key, **own_kw)
    release = publish(aid)
    assert share(test_client, corpus, aid, visibility).status_code == 200
    return aid, release


def _copies(corpus_rows, release):
    return _rows(corpus_rows, "SELECT q.id, q.title, q.deleted_at, s.status, s.id AS step FROM queries q "
                              "LEFT JOIN steps s ON s.id = q.default_step_id WHERE q.artifact_release_id = :r",
                 r=release)


@pytest.mark.e2e
def test_the_page_gets_the_published_content_not_the_draft(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "conv_three_dash/dash_sales")
    published = _rows(corpus_rows, "SELECT content FROM artifact_releases WHERE id = :r", r=release)[0]["content"]
    body = _get(test_client, corpus, f"/api/d/{aid}/content").json()
    assert body["mode"] == "page"
    assert body["content"] == (published if isinstance(published, dict) else json.loads(published))
    corpus_rows.update("artifact_versions", corpus.ids["conv_three_dash/dash_sales/v1"],
                       content={"code": "function App() { return 'טיוטה חדשה' }", "visualization_ids": []})
    assert _get(test_client, corpus, f"/api/d/{aid}/content").json() == body


@pytest.mark.e2e
def test_queries_are_the_published_copies_including_what_filters_and_loaded_steps_need(
        corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "refs_in_code/dash")
    listed = _get(test_client, corpus, f"/api/d/{aid}/queries").json()
    copies = _copies(corpus_rows, release)
    servable = {c["id"] for c in copies if c["deleted_at"] is None and c["status"] == "success"}
    assert {q["id"] for q in listed} == servable
    assert {"רשימת אזורים", "נסתרת"} <= {q["title"] for q in listed}  # no chart, but needed
    drafts = {r["id"] for r in _rows(corpus_rows, "SELECT id FROM queries WHERE report_id = :r",
                                     r=corpus.reports["refs_in_code"])}
    assert not drafts & {q["id"] for q in listed}


@pytest.mark.e2e
def test_a_published_copy_serves_its_data_and_code(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "conv_three_dash/dash_sales")
    (copy,) = _copies(corpus_rows, release)
    data = _rows(corpus_rows, "SELECT data, code FROM steps WHERE id = :s", s=copy["step"])[0]
    body = _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/step").json()
    assert body["snapshot_withheld"] is False and body["id"] == copy["step"]
    assert body["data"]["rows"] and body["code"] == data["code"]


@pytest.mark.e2e
def test_only_the_live_releases_copies_are_served(corpus, corpus_rows, test_client):
    aid, first = _published(corpus, corpus_rows, test_client, "conv_three_dash/dash_sales")
    old_copy = _copies(corpus_rows, first)[0]["id"]
    second = publish(aid)
    new_copy = _copies(corpus_rows, second)[0]["id"]
    other, other_release = _published(corpus, corpus_rows, test_client, "conv_three_dash/dash_stock")
    elsewhere = _copies(corpus_rows, other_release)[0]["id"]
    draft = corpus.ids["conv_three_dash/q_sales"]
    assert _get(test_client, corpus, f"/api/d/{aid}/queries/{new_copy}/step").status_code == 200
    for qid in (old_copy, elsewhere, draft, str(uuid.uuid4()), "not-an-id"):
        for path in (f"/api/d/{aid}/queries/{qid}/step", f"/api/d/{aid}/queries/{qid}/export"):
            resp = _get(test_client, corpus, path)
            assert resp.status_code == 404, (qid, path)
            # A malformed id is answered by main's guard before the route, with a
            # plain 404 that names nothing; a well-formed one by the route.
            if qid != "not-an-id":
                assert resp.json()["error_code"] == "artifact.not_found", (qid, path)
    assert {q["id"] for q in _get(test_client, corpus, f"/api/d/{aid}/queries").json()} == {new_copy}


@pytest.mark.e2e
def test_editing_the_draft_changes_nothing_a_reader_sees(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "conv_three_dash/dash_sales")
    (copy,) = _copies(corpus_rows, release)
    resp = _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/step")
    assert resp.status_code == 200 and resp.json()["data"]["rows"]
    before = resp.json()
    corpus_rows.update("steps", corpus.ids["conv_three_dash/q_sales/step"],
                       data={"rows": [{"חודש": "טיוטה", "הכנסות": 0}], "columns": [{"field": "חודש"}]},
                       code="def generate_df(ds_clients, excel_files):\n    return None\n")
    corpus_rows.update("queries", corpus.ids["conv_three_dash/q_sales"], title="כותרת חדשה בטיוטה")
    assert _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/step").json() == before
    listed = _get(test_client, corpus, f"/api/d/{aid}/queries")
    assert listed.status_code == 200 and listed.json()
    assert "כותרת חדשה בטיוטה" not in listed.text


@pytest.mark.e2e
def test_a_personal_connection_withholds_the_owners_rows_from_readers(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "user_required/dash")
    (copy,) = _copies(corpus_rows, release)
    path = f"/api/d/{aid}/queries/{copy['id']}/step"
    member = _get(test_client, corpus, path).json()
    assert member["snapshot_withheld"] is True and member["data"] == {} and member["code"] == ""
    owner = _get(test_client, corpus, path, "owner").json()
    assert owner["snapshot_withheld"] is False and owner["data"]["rows"]
    assert _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/export").status_code == 403

    # A reader's own run of the published copy is theirs to see.
    corpus_rows.insert("step_user_results", step_id=copy["step"], user_id=corpus.cast.id("member"),
                       organization_id=corpus.cast.org_id, report_id=None, status="success",
                       executed_as="viewer", params_fingerprint="",
                       data={"rows": [{"שלי": 1}], "columns": [{"field": "שלי"}]})
    mine = _get(test_client, corpus, path).json()
    assert mine["data"]["rows"] == [{"שלי": 1}] and mine["viewer_result"]["status"] == "success"
    # Their run of the draft's step is not.
    assert _get(test_client, corpus, path, "has_results").json()["snapshot_withheld"] is True

    # "Run on my behalf" shares the owner's view on purpose.
    assert test_client.put(f"/api/artifacts/{aid}/settings", headers=as_(corpus, "owner"),
                           json={"shared_run_identity": "creator"}).status_code == 200
    assert _get(test_client, corpus, path, "no_creds").json()["data"]["rows"]


@pytest.mark.e2e
@pytest.mark.parametrize("key", ["rls/dash", "identity_param/dash"])
def test_one_identitys_snapshot_never_reaches_another_reader(corpus, corpus_rows, test_client, key):
    """RLS rows and identity-parameter rows are one person's slice: withheld
    from every other reader, with the identity values redacted."""
    aid, release = _published(corpus, corpus_rows, test_client, key)
    (copy,) = _copies(corpus_rows, release)
    if key == "identity_param/dash":
        corpus_rows.update("steps", copy["step"], applied_params={"UserEmail": "owner@corpus.com"})
    path = f"/api/d/{aid}/queries/{copy['id']}/step"
    body = _get(test_client, corpus, path).json()
    assert body["snapshot_withheld"] is True and body["data"] == {} and body["code"] == ""
    assert "owner@corpus.com" not in str(body)
    assert _get(test_client, corpus, path, "owner").json()["data"]["rows"]


@pytest.mark.e2e
def test_an_embedded_file_opens_only_if_the_published_version_holds_it(corpus, corpus_rows, test_client):
    aid, _ = _published(corpus, corpus_rows, test_client, "embedded_files/dash")
    new, old = corpus.ids["embedded_files/file_new"], corpus.ids["embedded_files/file_old"]
    resp = _get(test_client, corpus, f"/api/d/{aid}/files/{new}/embed_token")
    assert resp.status_code == 200 and resp.json()["file_id"] == new and resp.json()["token"]
    for fid in (old, str(uuid.uuid4()), "not-an-id"):
        assert _get(test_client, corpus, f"/api/d/{aid}/files/{fid}/embed_token").status_code == 404, fid
    assert _get(test_client, corpus, f"/api/d/{aid}/files/{new}/embed_token", "other_org").status_code == 403


@pytest.mark.e2e
def test_slide_previews_come_from_the_release(corpus, corpus_rows, test_client):
    """The deck's slide images, copied as the release's own files. A preview
    path the copy engine refused (outside the previews folder) is not served."""
    import shutil
    from pathlib import Path

    uploads = Path(__file__).resolve().parents[3] / "uploads"
    source = uploads / "pptx_previews" / f"corpus-{uuid.uuid4().hex[:8]}"
    source.mkdir(parents=True, exist_ok=True)
    (source / "slide-1.png").write_bytes(b"\x89PNG slide")
    corpus_rows.update("artifact_versions", corpus.ids["slides_previews/deck/v1"], content={
        "code": "from pptx import Presentation", "runtime_version": 1, "visualization_ids": [],
        # An entry the copy engine refuses keeps its path: "../../main.py"
        # reaches a real file outside the previews. The third resolves inside
        # them, so it is copied like the first.
        "preview_images": [f"pptx_previews/{source.name}/slide-1.png", "../../main.py",
                           f"../pptx_previews/{source.name}/slide-1.png"]})
    release = None
    try:
        aid, release = _published(corpus, corpus_rows, test_client, "slides_previews/deck")
        assert _get(test_client, corpus, f"/api/d/{aid}/previews").json() == {"count": 3}
        image = _get(test_client, corpus, f"/api/d/{aid}/previews/0")
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
        assert image.content == b"\x89PNG slide"
        assert _get(test_client, corpus, f"/api/d/{aid}/previews/2").content == b"\x89PNG slide"
        for index in (1, 3, 99, -1):  # 1: the refused path
            assert _get(test_client, corpus, f"/api/d/{aid}/previews/{index}").status_code == 404, index
    finally:
        shutil.rmtree(source, ignore_errors=True)
        if release:  # only this test's copies: other tests copy in parallel
            shutil.rmtree(uploads / "pptx_previews" / f"release-{release}", ignore_errors=True)


@pytest.mark.e2e
def test_the_data_tab_download_is_what_the_reader_sees(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "conv_three_dash/dash_sales", visibility="public")
    (copy,) = _copies(corpus_rows, release)
    csv = _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/export?format=csv", "anonymous")
    assert csv.status_code == 200 and "הכנסות" in csv.content.decode("utf-8-sig")
    xlsx = _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/export?format=xlsx")
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    assert _get(test_client, corpus, f"/api/d/{aid}/queries/{copy['id']}/export?format=pdf").status_code == 400


@pytest.mark.e2e
def test_every_data_route_is_closed_to_who_cannot_open_the_dashboard(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "embedded_files/dash", visibility="shared")
    (copy,) = [c for c in _copies(corpus_rows, release) if c["deleted_at"] is None]
    paths = [f"/api/d/{aid}/content", f"/api/d/{aid}/queries", f"/api/d/{aid}/queries/{copy['id']}/step",
             f"/api/d/{aid}/queries/{copy['id']}/export", f"/api/d/{aid}/previews",
             f"/api/d/{aid}/files/{corpus.ids['embedded_files/file_new']}/embed_token",
             f"/api/d/{aid}/export/html", f"/api/d/{aid}/export/pdf", f"/api/d/{aid}/export/pptx"]
    for reader, code in (("member", 403), ("anonymous", 401), ("other_org", 403)):
        for path in paths:
            resp = _get(test_client, corpus, path, reader)
            assert resp.status_code == code, (reader, path, resp.status_code)
            assert "הכנסות" not in resp.text


@pytest.mark.e2e
def test_a_release_without_sources_is_judged_by_the_organizations_like_its_conversation(
        corpus, corpus_rows, test_client):
    """A dashboard from an "Auto" conversation carries no data sources. Its
    code ran against the organization's, so the policy counts those (the ones
    the code names, else all of them): this organization has a personal
    connection, so the snapshot is withheld from readers -- as on /r."""
    aid, release = _published(corpus, corpus_rows, test_client, "auto_conv/dash")
    assert _rows(corpus_rows, "SELECT count(*) AS n FROM artifact_release_data_source_association "
                              "WHERE artifact_release_id = :r", r=release)[0]["n"] == 0
    (copy,) = _copies(corpus_rows, release)
    path = f"/api/d/{aid}/queries/{copy['id']}/step"
    assert _get(test_client, corpus, path).json()["snapshot_withheld"] is True
    assert _get(test_client, corpus, path, "owner").json()["snapshot_withheld"] is False
    rsp = test_client.get(f"/api/r/{corpus.reports['auto_conv']}/queries/"
                          f"{corpus.ids['auto_conv/q_sales']}/step", headers=as_(corpus, "member"))
    assert rsp.json()["snapshot_withheld"] is True  # the same answer the conversation gives


@pytest.mark.e2e
def test_slide_previews_picture_the_owners_data_so_withheld_readers_get_none(corpus, corpus_rows, test_client):
    import shutil
    from pathlib import Path

    uploads = Path(__file__).resolve().parents[3] / "uploads"
    source = uploads / "pptx_previews" / f"corpus-{uuid.uuid4().hex[:8]}"
    source.mkdir(parents=True, exist_ok=True)
    (source / "slide-1.png").write_bytes(b"\x89PNG slide")
    corpus_rows.update("artifact_versions", corpus.ids["slides_previews/deck/v1"], content={
        "code": "from pptx import Presentation", "runtime_version": 1, "visualization_ids": [],
        "preview_images": [f"pptx_previews/{source.name}/slide-1.png"]})
    release = None
    try:
        aid, release = _published(corpus, corpus_rows, test_client, "slides_previews/deck")
        personal = _rows(corpus_rows, "SELECT id FROM data_sources WHERE name = :n", n="מחסן אישי")[0]["id"]
        corpus_rows.insert("artifact_release_data_source_association", artifact_release_id=release,
                           data_source_id=personal)
        assert _get(test_client, corpus, f"/api/d/{aid}/previews").json() == {"count": 0}
        assert _get(test_client, corpus, f"/api/d/{aid}/previews/0").status_code == 404
        assert _get(test_client, corpus, f"/api/d/{aid}/previews", "owner").json() == {"count": 1}
        assert _get(test_client, corpus, f"/api/d/{aid}/previews/0", "owner").status_code == 200
    finally:
        shutil.rmtree(source, ignore_errors=True)
        if release:
            shutil.rmtree(uploads / "pptx_previews" / f"release-{release}", ignore_errors=True)


@pytest.mark.e2e
def test_an_owner_who_left_the_organization_gets_a_readers_view(corpus, corpus_rows, test_client, multi_org):
    """Ownership counts only while the owner is in the organization: on a
    public dashboard they are a reader like anyone, and the personal
    connection's rows are withheld from them too."""
    aid, release = _published(corpus, corpus_rows, test_client, "user_required/dash", visibility="public")
    (copy,) = _copies(corpus_rows, release)
    path = f"/api/d/{aid}/queries/{copy['id']}/step"
    assert _get(test_client, corpus, path, "owner").json()["snapshot_withheld"] is False
    membership = corpus.cast.people["owner"].membership_id
    assert test_client.delete(f"/api/organizations/{corpus.cast.org_id}/members/{membership}",
                              headers=as_(corpus, "admin")).status_code == 204
    assert _get(test_client, corpus, path, "owner").json()["snapshot_withheld"] is True
    assert _get(test_client, corpus, f"/api/d/{aid}/export/html", "owner").status_code == 409


@pytest.mark.e2e
def test_publishing_access_rules_leaves_an_existing_release_as_it_was(
        corpus, corpus_rows, test_client):
    """Access rules apply to new runs; content saved before them is not withheld."""
    aid, release = _published(corpus, corpus_rows, test_client, "user_required/dash")
    (copy,) = _copies(corpus_rows, release)
    step = f"/api/d/{aid}/queries/{copy['id']}/step"
    content = f"/api/d/{aid}/content"
    assert _get(test_client, corpus, step, "owner").json()["data"]["rows"]
    assert _get(test_client, corpus, content).status_code == 200
    connections = _rows(corpus_rows, """
        SELECT dc.connection_id FROM domain_connection dc
        JOIN artifact_release_data_source_association a ON dc.data_source_id = a.data_source_id
        WHERE a.artifact_release_id = :release
    """, release=release)
    assert connections
    for row in connections:
        corpus_rows.update("connections", row["connection_id"], active_company_policy={"tenant_id": "unresolved"})
    assert _get(test_client, corpus, step, "owner").json()["data"]["rows"]
    assert _get(test_client, corpus, content).status_code == 200


@pytest.mark.e2e
def test_workspace_withholds_detached_outputs_after_connection_removal(corpus, corpus_rows, test_client):
    aid, release = _published(corpus, corpus_rows, test_client, "user_required/dash")
    path = f"/api/d/{aid}"
    assert _get(test_client, corpus, path + "/content", "owner").status_code == 200
    association = corpus_rows.table("artifact_release_data_source_association")
    with corpus_rows.engine.begin() as connection:
        connection.execute(association.delete().where(association.c.artifact_release_id == release))
    # At this point even the connection that triggered the rollout may be gone.
    corpus_rows.update("organizations", corpus.cast.org_id, withhold_unverified_company_content=True)
    for reader in ("owner", "member"):
        for suffix in ("", "/content", "/export/html", "/export/pdf", "/previews/0"):
            assert _get(test_client, corpus, path + suffix, reader).status_code == 404


@pytest.mark.e2e
def test_held_share_and_schedule_never_reach_mail(corpus, corpus_rows, test_client, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from app.schemas.notification_schema import NotificationChannel, NotificationType
    from app.services.notification_service import NotificationService

    corpus_rows.update("organizations", corpus.cast.org_id, withhold_unverified_company_content=True)
    service = NotificationService()
    send = AsyncMock(side_effect=AssertionError("Protected mail reached its transport"))
    attachment = AsyncMock(side_effect=AssertionError("Protected attachment was built"))
    monkeypatch.setattr(service, "_resolved_send", send)

    async def deliver():
        result = await service.dispatch(
            NotificationType.SHARE_DASHBOARD, [NotificationChannel.EMAIL], ["reader@example.invalid"],
            "https://example.invalid/report", "Stored title", "Publisher",
            organization_id=str(corpus.cast.org_id), attachment_builder=attachment,
        )
        assert result.skipped and not result.dispatched
        await service.send_scheduled_prompt_results(
            str(uuid.uuid4()), "Stored title", [{"type": "email", "address": "reader@example.invalid"}],
            "https://example.invalid/report", {"last_content": "stored"}, organization_id=str(corpus.cast.org_id),
        )
    asyncio.run(deliver())
    attachment.assert_not_awaited()
    send.assert_not_awaited()


@pytest.mark.e2e
def test_protected_agent_schema_excludes_cached_values_and_uncategorized_tables(
        corpus, corpus_rows, test_client):
    import asyncio
    from sqlalchemy import select
    from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.organization import Organization

    row = _rows(corpus_rows, """
        SELECT dt.datasource_id, ct.id AS table_id, ct.name, ct.connection_id
        FROM datasource_tables dt JOIN connection_tables ct ON ct.id = dt.connection_table_id
        WHERE dt.is_active AND dt.deleted_at IS NULL AND ct.deleted_at IS NULL LIMIT 1
    """)[0]
    qualified = "warehouse.sales"
    corpus_rows.update("organizations", corpus.cast.org_id, withhold_unverified_company_content=True)
    corpus_rows.update("connections", row["connection_id"], active_company_policy={
        "tenant_id": str(uuid.uuid4()), "grants_table": "security.grants", "employee_column": "employee",
        "source_column": "source", "company_column": "company", "tables": [
            {"table": qualified, "source": "sales", "company_column": "company_id"}]})
    corpus_rows.update("connection_tables", row["table_id"], name=qualified, description="PRIVATE_OLD_SAMPLE",
                       columns=[{"name": "company_id", "dtype": "int", "metadata": {"sample": "PRIVATE_OLD_SAMPLE"}}])

    async def render():
        async with async_session_maker() as db:
            org = await db.get(Organization, corpus.cast.org_id)
            source = await db.get(DataSource, row["datasource_id"])
            schema = await SchemaContextBuilder(db, [source], org, None).build()
            assert [t.name for s in schema.data_sources for t in s.tables] == [qualified]
            rendered = schema.render()
            assert "company_id" in rendered and "PRIVATE_OLD_SAMPLE" not in rendered

    asyncio.run(render())


@pytest.mark.parametrize("connector", ["MSSQL", "sqlite"])
def test_live_cls_keeps_independent_chart_and_export_available(
        corpus, corpus_rows, test_client, create_data_source, connector, tmp_path):
    import os
    import sqlite3

    if connector == "MSSQL" and not os.getenv("BOW_ACCESS_MSSQL"):
        pytest.skip("Requires disposable SQL Server")
    if connector == "sqlite":
        file = tmp_path / "dashboard.db"
        with sqlite3.connect(file) as db:
            db.executescript("CREATE TABLE sales(company TEXT, amount INTEGER); INSERT INTO sales VALUES ('101',10),('202',90)")
        config, credentials, table = {"database": str(file)}, {}, "sales"
    else:
        config = json.loads(os.environ["BOW_ACCESS_MSSQL"])
        credentials = {k: config.pop(k) for k in ("user", "password")}
        table = os.environ["BOW_ACCESS_MSSQL_TABLE"]
    admin = corpus.cast.people["admin"]
    member = corpus.cast.people["member"]
    aid, release = _published(corpus, corpus_rows, test_client, "refs_in_code/dash")
    copies = [q for q in _copies(corpus_rows, release) if q["step"] and not q["deleted_at"]]
    restricted, independent = copies[:2]
    name = "CLS sales"
    source = create_data_source(name=name, type=connector, config=config, credentials=credentials,
                                user_token=admin.token, org_id=corpus.cast.org_id)
    # The corpus's copy fixture freezes the artifact graph. Populate its verified
    # manifest from a real saved entity and use the reader API for each assertion.
    corpus_rows.update("data_sources", source["id"], is_public=True)
    cid = source["connections"][0]["id"]
    known = _rows(corpus_rows, "SELECT id FROM connection_tables WHERE connection_id=:cid AND name=:name",
                  cid=cid, name=table)
    table_id = known[0]["id"] if known else corpus_rows.insert(
        "connection_tables", connection_id=cid, name=table, pks=[], fks=[], no_rows=2,
        columns=[{"name": "company", "dtype": "varchar"}, {"name": "amount", "dtype": "int"}])
    linked = _rows(corpus_rows, "SELECT id FROM datasource_tables WHERE datasource_id=:ds AND connection_table_id=:t",
                   ds=source["id"], t=table_id)
    if linked:
        corpus_rows.update("datasource_tables", linked[0]["id"], is_active=True)
    else:
        corpus_rows.insert("datasource_tables", datasource_id=source["id"], connection_table_id=table_id,
                           name=table, is_active=True)
    rule = {"table": table, "company_column": "company", "columns": {"company": None, "amount": [admin.email]}}
    policy = {"reader_source": "verified_email", "tables": [rule]}
    if connector == "sqlite":
        with sqlite3.connect(file) as db:
            db.execute("CREATE TABLE grants(employee TEXT, company TEXT)")
            db.executemany("INSERT INTO grants VALUES (?,?)", [(member.email, "101"), (admin.email, "202")])
        policy.update(grants_table="grants", employee_column="employee", company_column="company")
    else:
        rule["row_attribute"] = "custom.companies"
    corpus_rows.update("connections", cid, active_company_policy=policy)
    corpus_rows.update("organizations", corpus.cast.org_id, withhold_unverified_company_content=True)
    for actor in (admin, member):
        corpus_rows.update("users", actor.user_id, is_verified=True)
        mid = _rows(corpus_rows, "SELECT id FROM memberships WHERE user_id=:u AND organization_id=:o",
                    u=actor.user_id, o=corpus.cast.org_id)[0]["id"]
        corpus_rows.update("memberships", mid, custom_attributes={"companies": ["101"]})
    code = f"def generate_df(ds_clients, excel_files):\n    return ds_clients[{name!r}].execute_query('SELECT * FROM {table}')"
    response = test_client.post("/api/entities", headers=as_(corpus, "admin"), json={
        "title": name, "type": "model", "status": "published", "data_source_ids": [source["id"]], "code": code})
    assert response.status_code == 200, response.text
    eid = response.json()["id"]
    binding = _rows(corpus_rows, "SELECT protected_read FROM entities WHERE id=:e", e=eid)[0]["protected_read"]
    binding = json.loads(binding) if isinstance(binding, str) else binding
    assert binding
    charts = [{"query": q["id"], "viz": str(uuid.uuid4()), "kind": "bar_chart", "fields": {"x": field}}
              for q, field in ((restricted, "amount"), (independent, "company"))]
    corpus_rows.update("artifact_releases", release, viewer_layout={
        "charts": charts, "source_ids": [source["id"]], "markdown": "",
        "queries": {q["id"]: {"step": q["step"], "entity": eid, "binding": binding, "params": []}
                    for q in (restricted, independent)},
    })
    path = f"/api/d/{aid}"
    headers = as_(corpus, "member")
    visible = [{"company": "101"}]
    direct = test_client.post(f"/api/entities/{eid}/run", headers=headers, json={})
    assert direct.status_code == 200 and direct.json()["data"]["rows"] == visible, direct.text
    for suffix in ("/queries", "/queries_with_steps"):
        response = test_client.get(path + suffix, headers=headers)
        assert response.status_code == 200 and "amount" not in response.text, response.text
    steps = {q["id"]: q["default_step"] for q in response.json()}
    assert steps[independent["id"]]["data"]["rows"] == visible
    assert steps[restricted["id"]]["snapshot_withheld"]
    assert test_client.post(path + "/refresh", headers=headers).json()["skipped"]
    rerun = test_client.post(path + "/run", headers=headers).json()
    assert rerun["steps_succeeded"] == rerun["steps_failed"] == 1
    for key, expected in ((restricted["id"], []), (independent["id"], visible)):
        result = test_client.post(f"{path}/queries/{key}/run", headers=headers, json={})
        assert result.status_code == 200 and result.json()["data"]["rows"] == expected
        export = test_client.get(f"{path}/queries/{key}/export", headers=headers)
        assert export.status_code == (200 if expected else 403)
    authorized = _get(test_client, corpus, path + "/queries_with_steps", "admin")
    assert authorized.status_code == 200
    admin_rows = [{"company": "202", "amount": 90}] if connector == "sqlite" else [{"company": "101", "amount": 10}]
    assert all(q["default_step"]["data"]["rows"] == admin_rows for q in authorized.json())
    if connector == "sqlite":
        with sqlite3.connect(file) as db:
            db.execute("DELETE FROM grants WHERE employee=?", (member.email,))
        assert test_client.post(f"/api/entities/{eid}/run", headers=headers, json={}).json()["data"]["rows"] == []
        rerun = test_client.post(f"{path}/queries/{independent['id']}/run", headers=headers, json={})
        assert rerun.status_code == 200 and rerun.json()["data"]["rows"] == []
        export = test_client.get(f"{path}/queries/{independent['id']}/export", headers=headers)
        assert export.status_code == 200 and "101" not in export.text
        assert _get(test_client, corpus, path + "/queries_with_steps", "admin").json()[0]["default_step"]["data"]["rows"] == admin_rows
