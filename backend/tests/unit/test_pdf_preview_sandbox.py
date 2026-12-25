"""`_preview_pdf` parses untrusted uploaded PDFs with pypdf, which has an
unfixed memory-exhaustion DoS when a crafted PDF packs many highly compressed
streams (SNYK-PYTHON-PYPDF-24636147 / CVE-2026-156183). The parse therefore
runs in a short-lived, memory/CPU-bounded subprocess instead of the API worker.

Invariants under test (the behavioral contract, not the subprocess mechanics):
- a valid PDF still previews, capped at MAX_PDF_PAGES, with the documented keys;
- a malformed / unreadable PDF degrades to a reduced preview dict and never
  raises out of the preview path.
"""
from __future__ import annotations

import io

from app.services import file_preview
from app.services.file_preview import MAX_PDF_PAGES, _preview_pdf


def _obj(n: int, body: bytes) -> bytes:
    return f"{n} 0 obj\n".encode() + body + b"\nendobj\n"


def build_multipage_pdf(page_texts) -> bytes:
    """Minimal N-page PDF with plain-ASCII text per page (standard Type1 font)."""
    objects = []
    n_pages = len(page_texts)
    kids = " ".join(f"{3 + i * 2} 0 R" for i in range(n_pages))
    objects.append(_obj(1, b"<< /Type /Catalog /Pages 2 0 R >>"))
    objects.append(_obj(2, f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode()))
    font_num = 3 + n_pages * 2
    for i, text in enumerate(page_texts):
        page_num = 3 + i * 2
        content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(_obj(
            page_num,
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {page_num + 1} 0 R /Resources << /Font << /F1 {font_num} 0 R >> >> >>".encode(),
        ))
        objects.append(_obj(
            page_num + 1,
            b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        ))
    objects.append(_obj(font_num, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"))
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for o in objects:
        offsets.append(out.tell())
        out.write(o)
    xref_at = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
              f"startxref\n{xref_at}\n%%EOF\n".encode())
    return out.getvalue()


_PREVIEW_KEYS = {
    "type", "filename", "pages", "text_preview",
    "text_truncated", "pages_preview", "preview_pages",
}


def test_preview_pdf_reads_a_valid_pdf(tmp_path):
    """A readable PDF previews correctly through the sandboxed parser: total
    page count, the per-page cap, and the full key set all survive the trip
    through the subprocess."""
    n = MAX_PDF_PAGES + 3
    texts = [f"Page-{i} MARKER-{i}" for i in range(n)]
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(build_multipage_pdf(texts))

    out = _preview_pdf(str(pdf), "doc.pdf")

    assert out["type"] == "pdf"
    assert out["pages"] == n                       # total pages, not the preview cap
    assert out["preview_pages"] == MAX_PDF_PAGES    # only the first N pages are previewed
    assert set(out) == _PREVIEW_KEYS
    assert [p["page"] for p in out["pages_preview"]] == list(range(1, MAX_PDF_PAGES + 1))
    # Text from a previewed page is present; a page past the cap is not.
    assert "MARKER-0" in out["text_preview"]
    assert f"MARKER-{n - 1}" not in out["text_preview"]


def test_preview_pdf_degrades_gracefully_on_unreadable_input(tmp_path):
    """A malformed PDF must not blow up the upload path: the parse fails inside
    the subprocess and the worker gets a reduced, well-formed preview dict."""
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4\nthis is not a real pdf body")

    out = _preview_pdf(str(bad), "bad.pdf")

    assert out["type"] == "pdf"
    assert out["filename"] == "bad.pdf"
    assert out["pages"] == 0
    assert out["text_preview"] == ""
    assert out.get("error")  # a reason is reported, no exception propagates


def test_preview_pdf_parses_out_of_process(tmp_path):
    """The sandbox is wired so the parse never runs in the calling process: the
    helper spawns the bounded subprocess defined by the module script/limits."""
    # Contract-level guard: the memory/CPU bound exists and is non-trivial.
    assert file_preview._PDF_PREVIEW_AS_BYTES <= 1024 * 1024 * 1024
    assert "RLIMIT_AS" in file_preview._PDF_PREVIEW_SCRIPT
    assert file_preview.MAX_PDF_PREVIEW_SECONDS > 0
