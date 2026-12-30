"""A file the agent attached reaches the person on WhatsApp, or they are told.

Runs the block senders with real rows and the real WhatsAppAdapter; only
Meta's Graph API is faked. The fake refuses types outside Meta's published
media list, and the tests run without /etc/mime.types, like production.
"""
from __future__ import annotations

import json
import mimetypes
import subprocess
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core import mime_types
from app.models import completion_block as cb
from app.services.channel_file_strings import file_not_delivered_text
from app.services.platform_adapters import whatsapp_adapter as wa
from app.settings.config import settings

_OOXML = "application/vnd.openxmlformats-officedocument."
META_DOCUMENT_TYPES = {
    "text/plain", "application/pdf", "application/msword", "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint", _OOXML + "spreadsheetml.sheet",
    _OOXML + "wordprocessingml.document", _OOXML + "presentationml.presentation",
}


@pytest.fixture
def bare_mime_types(monkeypatch):
    """The types the app knows on a machine without /etc/mime.types."""
    for name in ("_db", "types_map", "common_types", "encodings_map", "suffix_map"):
        monkeypatch.setattr(mimetypes, name, getattr(mimetypes, name))
    monkeypatch.setattr(mimetypes, "knownfiles", [])
    mimetypes._db = None  # init() adds to an existing table; start a new one
    mimetypes.init([])
    mime_types.register()


@pytest.fixture
def graph(monkeypatch):
    """Meta: ``.documents`` and ``.texts`` list what the person received."""
    phone = SimpleNamespace(documents=[], texts=[], refuse=False, media={})

    def handler(request: httpx.Request) -> httpx.Response:
        number, call = request.url.path.split("/")[-2:]
        body = request.read()
        if call == "media":
            declared = body.split(b'name="type"')[1].split(b"\r\n\r\n")[1].split(b"\r\n")[0].decode()
            if phone.refuse or declared not in META_DOCUMENT_TYPES:
                return httpx.Response(400, json={"error": {"code": 100}})
            media_id = uuid.uuid4().hex
            phone.media[media_id] = declared
            return httpx.Response(200, json={"id": media_id})
        sent = json.loads(body)
        if sent["type"] == "document":
            phone.documents.append((number, sent["document"]["filename"]))
        elif sent["type"] == "text":
            phone.texts.append((number, sent["text"]["body"]))
        return httpx.Response(200, json={})

    original = httpx.AsyncClient

    class _Client(original):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(wa.httpx, "AsyncClient", _Client)
    return phone


def _platform(number):
    return SimpleNamespace(
        platform_config={"phone_number_id": number},
        decrypt_credentials=lambda: {"access_token": "t", "phone_number_id": number},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["a.xlsx", "a.docx", "a.pptx", "a.pdf", "a.csv", "a.json", "a.md", "a.txt"])
async def test_common_files_are_accepted_without_a_system_type_list(bare_mime_types, graph, tmp_path, name):
    path = tmp_path / f"{uuid.uuid4()}_{name}"
    path.write_bytes(b"content")

    sent = await wa.WhatsAppAdapter(_platform("N1")).send_file_in_thread("1555", str(path), name, filename=name)

    assert sent is True
    assert graph.documents == [("N1", name)]


def test_loading_the_whatsapp_adapter_is_enough_to_know_office_types():
    """No caller has to register anything, on any machine."""
    code = (
        "import mimetypes; mimetypes.knownfiles = []; mimetypes.init([]);"
        "import app.services.platform_adapters.whatsapp_adapter;"
        "print(all(mimetypes.guess_type('a' + e)[0] for e in ('.xlsx', '.docx', '.pptx')))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip().endswith("True")


async def _conversation(db, tmp_path, *, numbers, question="make me a file"):
    """An org with these WhatsApp numbers, and one conversation per number."""
    from app.models.completion import Completion
    from app.models.external_platform import ExternalPlatform
    from app.models.file import File
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    tag = uuid.uuid4().hex[:8]
    org = Organization(name=f"Org {tag}")
    user = User(name="Demo", email=f"{tag}@example.com", hashed_password="x")
    db.add_all([org, user])
    await db.flush()
    path = tmp_path / f"{tag}_top_shops.xlsx"
    path.write_bytes(b"content")
    file = File(filename="top_shops.xlsx", content_type="application/octet-stream", path=str(path),
                user_id=str(user.id), organization_id=str(org.id))
    db.add(file)
    answers = {}
    for number in numbers:
        platform = ExternalPlatform(organization_id=str(org.id), platform_type="whatsapp",
                                    platform_config={"phone_number_id": number}, is_active=True)
        platform.encrypt_credentials({"access_token": "t", "phone_number_id": number})
        db.add(platform)
        await db.flush()
        report = Report(title="r", slug=uuid.uuid4().hex, user_id=str(user.id), organization_id=str(org.id),
                        external_platform_id=str(platform.id))
        db.add(report)
        await db.flush()
        asked = Completion(report_id=str(report.id), role="user", prompt={"content": question}, completion={})
        db.add(asked)
        await db.flush()
        answer = Completion(report_id=str(report.id), role="system", prompt={}, completion={},
                            parent_id=str(asked.id), external_platform="whatsapp", external_user_id="1555")
        db.add(answer)
        await db.flush()
        await db.refresh(answer, ["report"])
        answers[number] = answer
    await db.commit()
    return str(org.id), str(file.id), answers


def _tool(name, **result):
    return SimpleNamespace(tool_name=name, success=True, result_json={"success": True, **result}, created_step_id=None)


@pytest.fixture
def session(monkeypatch):
    from app.dependencies import async_session_maker

    monkeypatch.setattr(settings.bow_config, "encryption_key", Fernet.generate_key().decode())
    return async_session_maker


@pytest.mark.db
@pytest.mark.asyncio
async def test_every_connected_number_delivers_in_its_own_conversations(session, graph, tmp_path):
    """Files, document PDFs and dashboard links leave through the number the
    person wrote to, however many the organization has."""
    async with session() as db:
        org, file_id, answers = await _conversation(db, tmp_path, numbers=["N1", "N2", "N3"])
        pdf = tmp_path / "doc.pdf"
        pdf.write_bytes(b"%PDF")
        renderer = MagicMock()
        renderer.generate_for_artifact = AsyncMock(return_value=str(pdf))
        for number, answer in answers.items():
            graph.documents.clear(), graph.texts.clear(), cb._recent_dashboard_links.clear()
            await cb._send_attached_files_for_block(
                db, answer, _tool("attach_file", files=[{"session_file_id": file_id}]), "b", None, None, org)
            with patch("app.services.report_pdf_service.ReportPdfService", return_value=renderer):
                await cb._send_doc_pdf_for_block(
                    db, answer, _tool("create_doc", doc_id=uuid.uuid4().hex, title="Notes"), "b", None, None, org)
            await cb._send_tool_output_for_block(
                db, answer, _tool("create_artifact", resource_artifact_id="dash"), "b", None, None, org)

            assert graph.documents == [(number, "top_shops.xlsx"), (number, "Notes.pdf")]
            assert [n for n, _ in graph.texts] == [number]


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("question, locale", [("make me a file", "en"), ("תכין לי קובץ", "he")])
async def test_a_refused_file_is_answered_with_a_link_to_the_report(session, graph, tmp_path, question, locale):
    graph.refuse = True
    async with session() as db:
        org, file_id, answers = await _conversation(db, tmp_path, numbers=["N1"], question=question)
        answer = answers["N1"]
        tool = _tool("attach_file", files=[{"session_file_id": file_id}])
        # The sender runs again when the transcript is rebuilt: one notice only.
        for _ in range(2):
            assert await cb._send_attached_files_for_block(db, answer, tool, "b", None, None, org) is True

        url = f"{settings.bow_config.base_url}/reports/{answer.report_id}"
        assert graph.documents == []
        notice = wa.markdown_to_whatsapp(file_not_delivered_text(locale, "top_shops.xlsx", url))
        assert graph.texts == [("N1", notice)]


def test_every_locale_has_the_undelivered_notice():
    for locale in settings.bow_config.i18n.enabled_locales:
        text = file_not_delivered_text(locale, "a.xlsx", "https://bow.example.com/reports/1")
        assert "a.xlsx" in text and text.endswith("\nhttps://bow.example.com/reports/1")
        assert locale == "en" or text != file_not_delivered_text("en", "a.xlsx", "https://bow.example.com/reports/1")
