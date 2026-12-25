"""Email files (.eml / .msg) as first-class documents, with attachments as
sub-files.

The contract under test (see app/data_sources/clients/_email_text.py):

  * an email reads as a flat text: header block, body (text/plain preferred,
    HTML-only stripped), an "Attachments" list carrying a sub-file id per
    attachment, then each attachment's own text — so a term that exists only
    inside an attached PDF indexes and searches on the email;
  * `<email id>#att:<i>:<name>` reads the attachment through read_file like a
    file of its own type (CSV → rows, PDF → text), ONLY via the readable
    parent, with a clear error for a wrong index and a nesting cap;
  * the same holds for every resolution source: a directory connector, a
    SharePoint Server (2010) library, and a conversation upload.

`.eml` fixtures are built with the stdlib; `.msg` fixtures are REAL Outlook
files written by tests/unit/_msg_fixture.py (a minimal CFB + MAPI writer) and
parsed by python-oxmsg, so the .msg path is exercised end to end, not mocked.
"""
from __future__ import annotations

import io
import os
import uuid
from email import policy
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.ai.tools.implementations._file_tool_common import read_source_bytes
from app.ai.tools.implementations.read_file import ReadFileTool
from app.data_sources.clients._document_text import extract_document_text
from app.data_sources.clients._email_text import (
    EMAIL_MAX_DEPTH,
    render_email_text,
)
from app.data_sources.clients._keywords import extract_keywords
from app.data_sources.clients.network_dir_client import NetworkDirClient
from tests.unit._msg_fixture import build_msg

# Words chosen so each lives in exactly ONE place: the body, the PDF, the CSV,
# the nested message — a search hit then proves WHICH layer was indexed.
BODY_WORD = "zebrafish"
PDF_WORD = "pangolin"
CSV_WORD = "gadget"
NESTED_WORD = "narwhal"


def _pdf(text: str) -> bytes:
    """A one-page PDF with real text (pypdf cannot lay out text; write the
    content stream by hand)."""
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, StreamObject

    w = PdfWriter()
    page = w.add_blank_page(width=300, height=300)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)}),
    })
    stream = StreamObject()
    stream._data = f"BT /F1 14 Tf 20 150 Td ({text}) Tj ET".encode()
    page[NameObject("/Contents")] = w._add_object(stream)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _eml(*, subject: str = "Quarterly numbers", body: str = f"Attached is the {BODY_WORD} report.",
         html: str | None = None, attachments=(), nested: EmailMessage | None = None,
         charset: str = "utf-8") -> bytes:
    m = EmailMessage(policy=policy.default)
    m["From"] = "Alice <alice@example.com>"
    m["To"] = "Bob <bob@example.com>"
    m["Cc"] = "Carol <carol@example.com>"
    m["Date"] = "Mon, 05 Jan 2026 10:00:00 +0200"
    m["Subject"] = subject
    if html is not None and body is None:
        m.set_content(html, subtype="html", charset=charset)
    else:
        m.set_content(body, charset=charset)
        if html is not None:
            m.add_alternative(html, subtype="html")
    for name, data, mime in attachments:
        main, _, sub = mime.partition("/")
        m.add_attachment(data, maintype=main, subtype=sub, filename=name)
    if nested is not None:
        m.add_attachment(nested, filename="fwd.eml")
    return m.as_bytes()


STANDARD_ATTACHMENTS = (
    ("report.pdf", _pdf(f"{PDF_WORD} budget figures"), "application/pdf"),
    ("data.csv", f"item,amount\nwidget,10\n{CSV_WORD},32\n".encode(), "text/csv"),
)


def _nested_eml() -> EmailMessage:
    inner = EmailMessage(policy=policy.default)
    inner["From"] = "Dana <dana@example.com>"
    inner["To"] = "Alice <alice@example.com>"
    inner["Subject"] = "FW: original thread"
    inner.set_content(f"The {NESTED_WORD} figures are attached.")
    inner.add_attachment(b"a,b\n1,2\n3,4\n", maintype="text", subtype="csv", filename="inner.csv")
    return inner


# One token (the keyword tokenizer splits on `_`), present nowhere else.
FORWARD_SECRET = "quokkasecret"


def _encoded_forward_eml() -> bytes:
    """A forwarded message attached as BYTES: the stdlib then emits the
    message/rfc822 part base64-encoded (Content-Transfer-Encoding: base64),
    which real mailers do too. The inner message must still be reachable."""
    inner = EmailMessage(policy=policy.default)
    inner["Subject"] = "inner"
    inner["From"] = "Dana <dana@example.com>"
    inner.set_content(f"{FORWARD_SECRET} is here")
    outer = EmailMessage(policy=policy.default)
    outer["From"] = "Alice <alice@example.com>"
    outer["To"] = "Bob <bob@example.com>"
    outer["Subject"] = "FW: inner"
    outer.set_content("see forwarded message")
    outer.add_attachment(inner.as_bytes(), maintype="message", subtype="rfc822", filename="forward.eml")
    raw = outer.as_bytes()
    assert b"Content-Transfer-Encoding: base64" in raw
    return raw


def _msg(**kw) -> bytes:
    spec = {
        "subject": "Quarterly numbers", "sender_name": "Alice", "sender_email": "alice@example.com",
        "to": [("Bob", "bob@example.com")], "cc": [("Carol", "carol@example.com")],
        "body": f"Attached is the {BODY_WORD} report.",
        "attachments": [{"name": n, "data": d, "mime": m} for n, d, m in STANDARD_ATTACHMENTS],
    }
    spec.update(kw)
    return build_msg(**spec)


def _with_attachments(ext: str) -> bytes:
    return _eml(attachments=STANDARD_ATTACHMENTS) if ext == "eml" else _msg()


# ------------------------------------------------------------ rendering


class TestRendering:

    def test_html_only_body_is_stripped_to_text(self):
        raw = _eml(body=None, html=f"<html><body><p>Hello <b>Bob</b>,</p><p>see the {BODY_WORD} chart.</p></body></html>")
        text = render_email_text(raw, "m.eml", 200_000)
        assert BODY_WORD in text and "Hello Bob" in text
        assert "<p>" not in text and "<b>" not in text

    def test_plain_part_preferred_over_html(self):
        raw = _eml(body="plain wins", html="<p>html loses</p>")
        text = render_email_text(raw, "m.eml", 200_000)
        assert "plain wins" in text and "html loses" not in text


    def test_depth_cap_stops_expanding(self):
        # 0: outer → 1: fwd → 2: fwd → 3: fwd (must not be expanded).
        level3 = EmailMessage(policy=policy.default)
        level3["Subject"] = "level three"
        level3.set_content("LEVELTHREEBODY")
        level2 = EmailMessage(policy=policy.default)
        level2["Subject"] = "level two"
        level2.set_content("LEVELTWOBODY")
        level2.add_attachment(level3, filename="l3.eml")
        level1 = EmailMessage(policy=policy.default)
        level1["Subject"] = "level one"
        level1.set_content("LEVELONEBODY")
        level1.add_attachment(level2, filename="l2.eml")
        raw = _eml(nested=level1)
        text = render_email_text(raw, "mail.eml", 200_000)
        assert "LEVELONEBODY" in text and "LEVELTWOBODY" in text
        assert "LEVELTHREEBODY" not in text
        assert EMAIL_MAX_DEPTH == 3


    @pytest.mark.parametrize("ext", ["eml", "msg"])
    def test_garbage_never_raises(self, ext, tmp_path: Path):
        p = tmp_path / f"bad.{ext}"
        p.write_bytes(os.urandom(2048))
        # Random bytes are not an Outlook file; the RFC 822 parser, by design,
        # accepts anything as a headerless message. Either way: no exception,
        # a bounded string, and the connector's read completes.
        text = render_email_text(p.read_bytes(), p.name, 1000)
        assert isinstance(text, str) and len(text) <= 1000
        if ext == "msg":
            assert text == "" and extract_document_text(str(p), p.name) == ""
        payload = NetworkDirClient(root_path=str(tmp_path)).read_file(p.name)
        assert isinstance(payload, (str, bytes, bytearray))


# ------------------------------------------------------- id grammar


# ------------------------------------------------ indexing & search


class TestIndexing:

    @pytest.mark.parametrize("ext", ["eml", "msg"])
    def test_every_layer_keeps_a_keyword_next_to_a_long_body(self, ext, tmp_path: Path):
        """The index ranks keywords by frequency under a cap. A long body, and
        the rendering's own scaffolding (labels, `file_id: …#att:…` lines,
        separators), used to fill the cap first, so a term living only in an
        attachment or a forwarded message never reached the index — and a
        catalog-only search (SharePoint 2010) could not find the email."""
        long_body = " ".join(f"topic{chr(97 + i % 26)}{chr(97 + i // 26)}" for i in range(120)) * 3
        long_body = f"{BODY_WORD} {long_body} {BODY_WORD} {BODY_WORD} {BODY_WORD}"
        if ext == "eml":
            raw = _eml(body=long_body, attachments=STANDARD_ATTACHMENTS, nested=_nested_eml())
        else:
            raw = _msg(body=long_body, attachments=[
                *({"name": n, "data": d, "mime": m} for n, d, m in STANDARD_ATTACHMENTS),
                {"name": "fwd.msg", "message": {
                    "subject": "FW: original thread", "sender_name": "Dana", "sender_email": "dana@example.com",
                    "to": [("Alice", "alice@example.com")], "body": f"The {NESTED_WORD} figures are attached."}},
            ])
        (tmp_path / f"mail.{ext}").write_bytes(raw)
        client = NetworkDirClient(root_path=str(tmp_path), index_mode="content")
        kws = set({t.name: t.metadata_json["network_dir"] for t in client.get_schemas()}[f"mail.{ext}"]["keywords"])
        assert {BODY_WORD, PDF_WORD, CSV_WORD, NESTED_WORD} <= kws
        # Rendering scaffolding is not a keyword.
        assert not kws & {"att", "attachment", "attachments", "subject", "file"}


# ------------------------------------------------ read_file tool


async def _read(client, file_id: str, runtime_ctx=None, **inputs) -> dict:
    """Run the real read_file tool against a client (no DB)."""
    target = "app.ai.tools.implementations.read_file.resolve_file_client"
    with patch(target, new=AsyncMock(return_value=(client, None))):
        events = [e async for e in ReadFileTool().run_stream(
            {"connection_id": "C1", "file_id": file_id, **inputs}, runtime_ctx or {})]
    return events[-1].payload


def _dir_client(tmp_path: Path, ext: str, **kw) -> NetworkDirClient:
    (tmp_path / "inbox").mkdir(exist_ok=True)
    raw = _eml(attachments=STANDARD_ATTACHMENTS, nested=_nested_eml()) if ext == "eml" else _msg()
    (tmp_path / "inbox" / f"mail.{ext}").write_bytes(raw)
    return NetworkDirClient(root_path=str(tmp_path), **kw)


class TestReadFileTool:


    @pytest.mark.asyncio
    async def test_unknown_index_and_stale_name_are_clear_errors(self, tmp_path):
        client = _dir_client(tmp_path, "eml")
        out = (await _read(client, "inbox/mail.eml#att:9:nope.pdf"))["output"]
        assert out["success"] is False
        assert "#9" in out["error"] and "report.pdf" in out["error"]
        out = (await _read(client, "inbox/mail.eml#att:0:renamed.pdf"))["output"]
        assert out["success"] is False and "report.pdf" in out["error"]
        out = (await _read(client, "inbox/mail.eml#att:1:data.csv#att:0:x"))["output"]
        assert out["success"] is False and "not an email" in out["error"]

    @pytest.mark.asyncio
    async def test_depth_cap_on_ids(self, tmp_path):
        client = _dir_client(tmp_path, "eml")
        too_deep = "inbox/mail.eml" + "#att:0:a.eml" * (EMAIL_MAX_DEPTH + 1)
        out = (await _read(client, too_deep))["output"]
        assert out["success"] is False and str(EMAIL_MAX_DEPTH) in out["error"]

    @pytest.mark.asyncio
    async def test_attachment_unreachable_when_parent_is_out_of_scope(self, tmp_path):
        # Scope that excludes the email: the attachment inherits the denial.
        client = _dir_client(tmp_path, "eml", include_globs="*.txt")
        out = (await _read(client, "inbox/mail.eml#att:1:data.csv"))["output"]
        assert out["success"] is False
        # The denial names the PARENT (the thing that is out of scope) and
        # leaks nothing about the attachment's content.
        assert "inbox/mail.eml" in out["error"] and CSV_WORD not in out["error"]
        assert "denied" in out["error"].lower() or "outside" in out["error"].lower()

    @pytest.mark.asyncio
    async def test_windowed_and_page_reads_work_on_attachments(self, tmp_path):
        client = _dir_client(tmp_path, "eml")
        out = (await _read(client, "inbox/mail.eml#att:1:data.csv", offset=0, length=12))["output"]
        assert out["success"] and out["windowed"] and out["text"].startswith("item")
        out = (await _read(client, "inbox/mail.eml#att:0:report.pdf", page_range="1"))["output"]
        assert out["success"] and PDF_WORD in out["text"] and out["pages_total"] == 1


    @pytest.mark.asyncio
    async def test_transfer_encoded_forwarded_message_is_decoded(self, tmp_path):
        raw = _encoded_forward_eml()
        (tmp_path / "fw.eml").write_bytes(raw)
        text = render_email_text(raw, "fw.eml", 200_000)
        assert "Subject: inner" in text and FORWARD_SECRET in text
        assert FORWARD_SECRET.lower() in extract_keywords(text, "fw.eml")
        client = NetworkDirClient(root_path=str(tmp_path))
        assert [f["id"] for f in client.search_files(FORWARD_SECRET)] == ["fw.eml"]
        out = (await _read(client, "fw.eml#att:0:forward.eml"))["output"]
        assert out["success"], out
        assert out["content_type"] == "text" and FORWARD_SECRET in out["text"]
        assert "dana@example.com" in out["text"]

    @pytest.mark.asyncio
    async def test_read_source_bytes_serves_attachments_for_attach_file(self, tmp_path):
        client = _dir_client(tmp_path, "eml")
        data, name, mime = await read_source_bytes(client, "inbox/mail.eml#att:1:data.csv")
        assert name == "data.csv" and mime == "text/csv" and CSV_WORD.encode() in data
        data, name, _ = await read_source_bytes(client, "inbox/mail.eml#att:2:fwd.eml#att:0:inner.csv")
        assert name == "inner.csv" and data.startswith(b"a,b")


# ------------------------------------------------- conversation uploads


class TestChatUpload:
    """An .eml uploaded to the conversation resolves through the session-file
    ladder (no connection_id) and its attachments through the same ids."""

    def _ctx(self, tmp_path: Path, ext: str):
        fid = str(uuid.uuid4())
        path = tmp_path / f"{fid}_mail.{ext}"
        path.write_bytes(_with_attachments(ext))
        f = MagicMock()
        f.id, f.path, f.filename, f.organization_id = fid, str(path), f"mail.{ext}", None
        report = MagicMock()
        report.files = [f]
        return fid, {"report": report}

    async def _read_session(self, file_id: str, ctx: dict) -> dict:
        events = [e async for e in ReadFileTool().run_stream({"file_id": file_id}, ctx)]
        return events[-1].payload["output"]


    @pytest.mark.asyncio
    async def test_upload_under_the_app_directory_is_readable(self):
        """Uploads are stored in uploads/files INSIDE the backend directory —
        the directory the admin-facing network_dir root policy refuses. The
        session-file read path is the app's own, so it must not be subject
        to that policy (found by the sandbox loop: every chat-upload read
        failed with 'protected system or application directory')."""
        import shutil

        base = Path("uploads") / "files" / f"test-{uuid.uuid4().hex}"
        base.mkdir(parents=True)
        try:
            fid, ctx = self._ctx(base, "eml")
            out = await self._read_session(fid, ctx)
            assert out["success"], out
            assert BODY_WORD in out["text"]
            out = await self._read_session(f"{fid}#att:1:data.csv", ctx)
            assert out["success"] and out["content_type"] == "tabular"
        finally:
            shutil.rmtree(base, ignore_errors=True)


# ── .msg header and RTF-only fallbacks (python-oxmsg path) ──────────────────


def test_msg_rtf_only_body_is_rendered_as_text():
    """Older Outlook messages carry only a compressed RTF body. Its text must
    reach the rendering (and so the keyword index) instead of an empty body."""
    from compressed_rtf import compress

    from app.data_sources.clients import _email_text as et

    rtf = ("{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Arial;}}{\\colortbl;\\red0\\green0\\blue0;}"
           "\\pard Hello {\\b " + BODY_WORD + "}\\par Caf\\'e9 \\u1513?ok\\par}")

    class _Props:
        def binary_prop_value(self, pid):
            return compress(rtf.encode("cp1252")) if pid == et._PID_RTF_COMPRESSED else None

        def int_prop_value(self, pid):
            return None

    class _Msg:
        properties = _Props()
        sender = "Alice <alice@example.com>"
        recipients = ()
        subject = "Legacy"
        sent_date = None
        body = None
        html_body = None
        attachments = ()

    em = et._convert_msg(_Msg(), 0)
    text = em.get_content()
    assert BODY_WORD in text and "Hello" in text
    assert "Café" in text and "ש" in text
    assert "Arial" not in text and "red0" not in text


def test_rtf_to_text_skips_encapsulated_html_tags():
    """\\fromhtml RTF keeps the visible text; the HTML tags live in
    {\\*\\htmltag ...} destination groups and must not leak into the body."""
    from app.data_sources.clients._email_text import _rtf_to_text

    rtf = ("{\\rtf1\\ansi\\fromhtml1 {\\*\\htmltag64 <p>}{\\htmlrtf \\pard\\htmlrtf0}"
           "visible " + BODY_WORD + "{\\*\\htmltag72 </p>}\\par}")
    out = _rtf_to_text(rtf)
    assert BODY_WORD in out and "visible" in out
    assert "<p>" not in out and "htmltag" not in out
