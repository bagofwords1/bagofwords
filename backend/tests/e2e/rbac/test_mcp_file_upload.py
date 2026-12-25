"""create_file_upload over MCP: a link to put one file into one report.

The link stands in for the person who made it, for one file and a few minutes.
What they could no longer upload in the web app, the link no longer uploads:
every check is made again when the bytes arrive.
"""
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core import file_tokens
from tests.mocks.bow_mcp_client import BowMCPClient

CSV = b"region,revenue\nDE,40\nUS,100\n"


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, enable_mcp):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    enable_mcp(user_token=admin["token"], org_id=org)
    member = invite_user_to_org(org_id=org, admin_token=admin["token"])

    class W:
        org_id = org
        admin_h = {"Authorization": f"Bearer {admin['token']}", "X-Organization-Id": org}
        member_h = {"Authorization": f"Bearer {member['token']}", "X-Organization-Id": org}
        member_id = member["user_id"] if "user_id" in member else member.get("id")
        as_admin = BowMCPClient(test_client, bearer=admin["token"], org_id=org)
        as_member = BowMCPClient(test_client, bearer=member["token"], org_id=org)

        def link(self, filename="sales.csv"):
            report = self.as_member.call("create_report", {"title": f"r {uuid.uuid4().hex[:6]}"}).payload
            made = self.as_member.call("create_file_upload", {"report_id": report["report_id"], "filename": filename})
            assert made.ok, made.summary()
            return made.payload

        def put(self, link, body=CSV, **changes):
            parts = urlsplit(link["upload_url"])
            path = changes.get("path", parts.path)
            token = changes.get("token", parse_qs(parts.query)["token"][0])
            return test_client.put(path, params={"token": token}, content=body)

        def files(self, link):
            report = self.as_member.call("get_report", {"report_id": link["report_id"]}).payload
            return {f["id"]: f["filename"] for f in report["files"]}

    return W()


def test_the_uploaded_file_is_the_owners_and_in_the_report(world, test_client):
    link = world.link()
    assert world.files(link) == {}
    done = world.put(link)
    assert done.status_code == 200, done.text
    assert done.json()["id"] == link["file_id"]
    assert world.files(link) == {link["file_id"]: "sales.csv"}
    read = test_client.get(f"/api/files/{link['file_id']}/content", headers=world.member_h)
    assert read.status_code == 200 and read.content == CSV


def test_a_link_works_once(world, test_client):
    link = world.link()
    assert world.put(link).status_code == 200
    assert world.put(link, b"something else").status_code == 409
    assert test_client.get(f"/api/files/{link['file_id']}/content", headers=world.member_h).content == CSV


def test_a_link_is_good_for_its_own_file_only(world):
    one, two = world.link(), world.link()
    token = parse_qs(urlsplit(two["upload_url"]).query)["token"][0]
    assert world.put(one, token=token).status_code == 403
    assert world.put(one, token=token[:-3] + "abc").status_code == 403
    embed = file_tokens.mint_file_token(one["file_id"], organization_id=world.org_id)
    assert world.put(one, token=embed).status_code == 403
    assert file_tokens.decode_file_token(token, two["file_id"]) is None
    assert world.files(one) == {} and world.files(two) == {}


def test_an_expired_link_uploads_nothing(world):
    link = world.link()
    expired = file_tokens.mint_upload_token(
        link["file_id"], organization_id=world.org_id, user_id=str(uuid.uuid4()),
        report_id=link["report_id"], filename="sales.csv", ttl_seconds=-1)
    assert world.put(link, token=expired).status_code == 403


@pytest.mark.parametrize("streamed", [False, True])
def test_too_large_or_empty_uploads_are_refused(world, monkeypatch, streamed):
    monkeypatch.setattr(file_tokens, "UPLOAD_MAX_BYTES", 1024)
    link = world.link()

    def body(size):
        return iter([b"x" * 512] * (size // 512)) if streamed else b"x" * size
    assert world.put(link, body(2048)).status_code == 413
    assert world.put(link, body(0)).status_code == 400
    assert world.files(link) == {}
    assert world.put(link, body(1024)).status_code == 200  # a refusal does not use the link up


@pytest.mark.parametrize("name", ["../../etc/passwd", "..\\..\\evil.csv", "a/b/c.csv"])
def test_the_name_cannot_choose_where_the_file_goes(world, name):
    link = world.link(filename=name)
    done = world.put(link)
    assert done.status_code == 200, done.text
    (stored,) = world.files(link).values()
    assert "/" not in stored and "\\" not in stored


def test_only_the_reports_owner_gets_a_link(world):
    link = world.link()
    refused = world.as_admin.call("create_file_upload", {"report_id": link["report_id"], "filename": "a.csv"})
    assert refused.refused


def test_a_link_ends_with_mcp_or_the_membership_or_the_report(world, test_client, disable_mcp, enable_mcp):
    off, gone, deleted = world.link(), world.link(), world.link()
    admin_token = world.admin_h["Authorization"].split()[1]
    disable_mcp(user_token=admin_token, org_id=world.org_id)
    assert world.put(off).status_code == 403
    enable_mcp(user_token=admin_token, org_id=world.org_id)
    assert world.put(off).status_code == 200

    assert test_client.delete(f"/api/reports/{deleted['report_id']}", headers=world.member_h).status_code == 200
    assert world.put(deleted).status_code == 404

    members = test_client.get(f"/api/organizations/{world.org_id}/members", headers=world.admin_h).json()
    rows = members if isinstance(members, list) else members.get("members") or members.get("items")
    (mine,) = [m for m in rows if (m.get("user") or {}).get("id") == world.member_id]
    removed = test_client.delete(f"/api/organizations/{world.org_id}/members/{mine['id']}", headers=world.admin_h)
    assert removed.status_code in (200, 204), removed.text
    assert world.put(gone).status_code == 403


def test_two_uploads_racing_on_one_link_keep_one_file(world, test_client):
    """Both pass the 'already used' check before either is stored: the row's
    id decides, and the loser leaves no bytes behind."""
    import io
    import os
    import pathlib

    from fastapi import HTTPException, UploadFile

    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.file_service import FileService
    from tests.fixtures.aio import run

    link = world.link()
    assert world.put(link).status_code == 200
    stored = set(os.listdir(pathlib.Path("uploads/files")))

    async def second():
        async with async_session_maker() as db:
            user, org = await db.get(User, world.member_id), await db.get(Organization, world.org_id)
            await FileService().upload_file(db, UploadFile(io.BytesIO(b"other"), filename="sales.csv"), user, org,
                                            link["report_id"], file_id=link["file_id"])

    with pytest.raises(HTTPException) as refused:
        run(second())
    assert refused.value.status_code == 409
    # Other tests may add files at the same time: look only for this loser's bytes.
    new = set(os.listdir("uploads/files")) - stored
    assert not [f for f in new if pathlib.Path("uploads/files", f).read_bytes() == b"other"]
    assert test_client.get(f"/api/files/{link['file_id']}/content", headers=world.member_h).content == CSV
