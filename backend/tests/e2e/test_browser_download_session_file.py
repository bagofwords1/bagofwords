"""A file the browser receives is readable in the same turn and attachable on demand.

Contract (what the agent is promised once a page hands it a file):

  1. it is saved as a working file of the conversation -- linked to the
     report, so read_file resolves its id with no connection_id, but
     agent-owned (not a durable upload), so it stays out of the user's
     attachment tray until the agent decides to keep it;
  2. read_file with that id and an empty connection_id returns its text;
  3. attach_file with that id and no connection_id turns it into a durable
     report file (an upload), once -- attaching an upload again adds nothing;
  4. an id that is not this conversation's file is refused per file, never
     read from somewhere else.

Real DB, real storage, real tools; only the browser is out of the picture
(save_download is what every capture path in the browser tools ends in).

Run:
    cd backend
    uv run pytest tests/e2e/test_browser_download_session_file.py -v
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.dependencies import async_session_maker
from app.models.file import File
from app.models.report import Report


def _pdf(text: str) -> bytes:
    """A one-page PDF with a real text layer."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 200]/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % i + body + b"endobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def _org_and_user(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    return me["organizations"][0]["id"], me["id"]


async def _seed_report(org_id, user_id):
    """Created directly: the tools take model objects from the agent's runtime
    context, not an HTTP payload."""
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        report = Report(
            title=f"Browser download {suffix}", slug=f"browser-download-{suffix}",
            user_id=user_id, organization_id=org_id, status="draft",
        )
        db.add(report)
        await db.commit()
        return str(report.id)


async def _ctx(db, report_id, org_id, user_id):
    from app.models.organization import Organization
    from app.models.user import User

    report = (await db.execute(
        select(Report).options(selectinload(Report.files)).where(Report.id == report_id)
    )).scalar_one()
    return {
        "db": db, "report": report, "agent_report": report,
        "user": await db.get(User, user_id),
        "organization": await db.get(Organization, org_id),
        "excel_files": [],
    }


async def _end(tool, inp, ctx):
    end = None
    async for ev in tool.run_stream(inp, ctx):
        if ev.type == "tool.end":
            end = ev.payload
    return end["output"]


async def _report_files(report_id):
    async with async_session_maker() as db:
        report = (await db.execute(
            select(Report).options(selectinload(Report.files)).where(Report.id == report_id)
        )).scalar_one()
        return [(f.filename, f.source_kind) for f in report.files]


@pytest.mark.e2e
@pytest.mark.parametrize("filename,marker", [
    ("הוראות התכנית.pdf", "Section 2.2 parking ratio 1.5"),
    ("permit notice.pdf", "Table 5 building rights"),
])
def test_a_downloaded_file_is_read_in_the_same_turn_and_attached_on_demand(
    create_user, login_user, whoami, filename, marker
):
    from app.ai.tools.implementations._browser_common import save_download
    from app.ai.tools.implementations.attach_file import AttachFileTool
    from app.ai.tools.implementations.read_file import ReadFileTool

    org_id, user_id = _org_and_user(create_user, login_user, whoami)
    report_id = asyncio.run(_seed_report(org_id, user_id))

    async def turn():
        async with async_session_maker() as db:
            ctx = await _ctx(db, report_id, org_id, user_id)
            file_id = await save_download(ctx, _pdf(marker), filename, "application/pdf")
            assert file_id, "the received file was not saved"

            # (1) linked to the report as a working file, not a durable upload.
            kinds = {str(f.id): f.source_kind for f in ctx["report"].files}
            assert kinds.get(file_id) not in (None, "upload")

            # (2) read in the same turn, by id alone.
            read = await _end(ReadFileTool(), {"file_id": file_id}, ctx)
            assert read.get("success") is not False, read
            assert marker in str(read.get("content") or read)

            # (3) kept on demand: a durable upload, linked to the report.
            att = await _end(AttachFileTool(), {"file_ids": [file_id]}, ctx)
            assert att["success"] and att["attached_count"] == 1, att
            durable_id = att["files"][0]["session_file_id"]
            assert durable_id and durable_id != file_id

            # Attaching the durable copy again adds nothing.
            again = await _end(AttachFileTool(), {"file_ids": [durable_id]}, ctx)
            assert again["attached_count"] == 1
            assert again["files"][0]["session_file_id"] == durable_id
            return durable_id

    durable_id = asyncio.run(turn())
    files = asyncio.run(_report_files(report_id))
    uploads = [f for f in files if f[1] == "upload"]
    assert len(uploads) == 1, files
    assert uploads[0][0].endswith(".pdf")

    async def durable_bytes():
        async with async_session_maker() as db:
            row = await db.get(File, durable_id)
            with open(row.path, "rb") as fh:
                return fh.read()
    assert marker.encode() in asyncio.run(durable_bytes())


@pytest.mark.e2e
def test_attach_without_a_connection_refuses_ids_outside_the_conversation(create_user, login_user, whoami):
    from app.ai.tools.implementations._browser_common import save_download
    from app.ai.tools.implementations.attach_file import AttachFileTool

    org_id, user_id = _org_and_user(create_user, login_user, whoami)
    report_id = asyncio.run(_seed_report(org_id, user_id))
    other_report_id = asyncio.run(_seed_report(org_id, user_id))

    async def run():
        async with async_session_maker() as db:
            # A file that belongs to another conversation of the same org.
            other_ctx = await _ctx(db, other_report_id, org_id, user_id)
            foreign_id = await save_download(other_ctx, _pdf("elsewhere"), "elsewhere.pdf", "application/pdf")
            assert foreign_id

            ctx = await _ctx(db, report_id, org_id, user_id)
            return await _end(AttachFileTool(), {"file_ids": [foreign_id, str(uuid.uuid4())]}, ctx)

    out = asyncio.run(run())
    assert out["success"] is False and out["attached_count"] == 0
    assert all(f.get("error") and not f.get("session_file_id") for f in out["files"])
    assert asyncio.run(_report_files(report_id)) == []
