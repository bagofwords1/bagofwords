"""
File Preview Service

Generates raw previews for uploaded files (CSV, Excel, PDF) without LLM.
Used to provide context for the coder to generate appropriate data extraction code.
"""

import json
import logging
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional

import pandas as pd

logger = logging.getLogger(__name__)

# Content type constants
EXCEL_XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXCEL_XLS_TYPE = "application/vnd.ms-excel"
EXCEL_TYPES = [EXCEL_XLSX_TYPE, EXCEL_XLS_TYPE]

PDF_TYPE = "application/pdf"
PDF_TYPES = [PDF_TYPE]

CSV_TYPES = ["text/csv", "application/csv", "text/plain"]

# Preview limits
MAX_PREVIEW_ROWS = 50
MAX_PREVIEW_SHEETS = 5
MAX_PREVIEW_COLS = 50
MAX_PDF_PAGES = 5
MAX_PDF_TEXT_CHARS = 5000
MAX_PDF_PAGE_CHARS = 2000
# Parsing an untrusted PDF with pypdf can allocate resources without limit
# (SNYK-PYTHON-PYPDF-24636147, DoS, no upstream fix at any version): a crafted
# file forces unbounded work the moment PdfReader touches it. The full read
# path (app/services/artifact_pdf.py) caps its input at 10 MB; the preview uses
# the same cap, on top of parsing in a capped child process (_preview_pdf).
# Larger files can still be read via the sandboxed path.
MAX_PDF_PREVIEW_BYTES = 10 * 1024 * 1024

# Text/JSON head shown in the planner's <files> index — enough to identify
# the file and decide to read_file it, deliberately small.
MAX_TEXT_HEAD_CHARS = 500
JSON_TEXT_TYPES = ["application/json", "application/x-ndjson", "text/markdown"]

# A head of raw characters says little about a nested JSON payload, so JSON
# files also get a structural summary. Parsing needs the whole document in
# memory — skip anything big enough for that to matter.
MAX_JSON_STRUCTURE_BYTES = 10 * 1024 * 1024
MAX_JSON_STRUCTURE_KEYS = 30
MAX_JSON_STRUCTURE_SAMPLE_ROWS = 5


def generate_file_preview(file) -> Dict[str, Any]:
    """
    Generate a raw preview for a file (no LLM).
    
    Args:
        file: File model instance with path and content_type attributes
        
    Returns:
        Dict containing preview data based on file type
    """
    content_type = file.content_type
    path = file.path
    filename = file.filename
    from app.services import storage
    storage.ensure_local(path, fresh=False)
    
    try:
        from app.data_sources.clients._bi_file_text import is_bi_ext
        from app.data_sources.clients._cad_file import is_cad_ext
        ext = filename.rsplit(".", 1)[-1].lower() if filename and "." in filename else ""
        if is_bi_ext(ext):
            return _preview_bi(path, filename, content_type, ext)
        if is_cad_ext(ext):
            return _preview_cad(path, filename, content_type, ext)
        if content_type in EXCEL_TYPES:
            return _preview_excel(path, filename)
        elif content_type in PDF_TYPES:
            return _preview_pdf(path, filename)
        elif content_type in ("text/csv", "application/csv") or filename.lower().endswith(('.csv', '.tsv')):
            return _preview_csv(path, filename)
        elif (content_type or "").startswith("image/"):
            return _preview_image(path, filename, content_type)
        elif content_type in JSON_TEXT_TYPES or content_type == "text/plain" or filename.lower().endswith(
            (".json", ".ndjson", ".jsonl", ".txt", ".log", ".md")
        ):
            return _preview_text(path, filename, content_type)
        else:
            return {
                "type": "unsupported",
                "filename": filename,
                "content_type": content_type,
                "message": "Preview not available for this file type"
            }
    except Exception as e:
        logger.error(f"Error generating preview for {filename}: {e}")
        return {
            "type": "error",
            "filename": filename,
            "content_type": content_type,
            "error": str(e)
        }


def _preview_excel(path: str, filename: str) -> Dict[str, Any]:
    """Generate raw preview for Excel files (.xlsx, .xls)."""
    try:
        xl = pd.ExcelFile(path)
        sheet_names = xl.sheet_names
        
        preview = {
            "type": "excel",
            "filename": filename,
            "sheets": sheet_names,
            "sheet_count": len(sheet_names),
            "sheet_previews": {}
        }
        
        # Preview first N sheets
        for sheet in sheet_names[:MAX_PREVIEW_SHEETS]:
            try:
                # Read without header to get raw cell values
                df = pd.read_excel(path, sheet_name=sheet, header=None, nrows=MAX_PREVIEW_ROWS)
                
                # Limit columns
                if len(df.columns) > MAX_PREVIEW_COLS:
                    df = df.iloc[:, :MAX_PREVIEW_COLS]
                
                # Get total shape by reading just first row of full data
                try:
                    df_shape = pd.read_excel(path, sheet_name=sheet, header=None)
                    total_rows = len(df_shape)
                    total_cols = len(df_shape.columns)
                except Exception:
                    total_rows = len(df)
                    total_cols = len(df.columns)
                
                # Convert to raw cell values (handle NaN, dates, etc.)
                raw_cells = _dataframe_to_raw_cells(df)
                
                preview["sheet_previews"][sheet] = {
                    "raw_cells": raw_cells,
                    "shape": [total_rows, total_cols],
                    "preview_rows": len(raw_cells),
                    "preview_cols": len(raw_cells[0]) if raw_cells else 0
                }
            except Exception as e:
                logger.warning(f"Error previewing sheet '{sheet}' in {filename}: {e}")
                preview["sheet_previews"][sheet] = {
                    "error": str(e),
                    "raw_cells": [],
                    "shape": [0, 0]
                }
        
        xl.close()
        return preview
        
    except Exception as e:
        logger.error(f"Error opening Excel file {filename}: {e}")
        return {
            "type": "excel",
            "filename": filename,
            "error": str(e),
            "sheets": [],
            "sheet_previews": {}
        }


def _preview_csv(path: str, filename: str) -> Dict[str, Any]:
    """Generate preview for CSV files."""
    try:
        # First, try to detect encoding and read
        df = pd.read_csv(path, nrows=MAX_PREVIEW_ROWS)
        
        # Limit columns
        if len(df.columns) > MAX_PREVIEW_COLS:
            df = df.iloc[:, :MAX_PREVIEW_COLS]
        
        # Get total row count (approximate for large files)
        try:
            with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                total_rows = sum(1 for _ in f) - 1  # Subtract header
        except Exception:
            total_rows = len(df)
        
        # Convert to records for preview
        head_records = df.head(MAX_PREVIEW_ROWS).fillna("").to_dict(orient="records")
        
        return {
            "type": "csv",
            "filename": filename,
            "columns": list(df.columns),
            "dtypes": {str(k): str(v) for k, v in df.dtypes.items()},
            "shape": [total_rows, len(df.columns)],
            "head": head_records,
            "preview_rows": len(head_records)
        }
        
    except Exception as e:
        logger.error(f"Error reading CSV file {filename}: {e}")
        return {
            "type": "csv",
            "filename": filename,
            "error": str(e),
            "columns": [],
            "head": []
        }


# Parsing an uploaded PDF with pypdf is done in a short-lived, resource-capped
# child process — never in the API worker. pypdf <= 7.4.2 is affected by
# CVE-2026-156183 (SNYK-PYTHON-PYPDF-24636147): a small crafted PDF with many
# highly compressed streams exhausts memory while pypdf caches decoded object
# streams / ToUnicode CMaps / Type1 fonts in `decoded_self` during parsing or
# text extraction. There is no fixed release (the upstream fix is an unreleased
# commit), and the page/char caps below bound only the *output*, not the memory
# spent *decoding*. Isolating the parse in a child with RLIMIT_AS/RLIMIT_CPU
# turns that unbounded, worker-killing DoS into at most a dead, recoverable
# child whose failure degrades the preview to an error entry. Mirrors the same
# hardening already used for artifact PDFs in app/services/artifact_pdf.py.
_PDF_PREVIEW_SCRIPT = """
import io, json, sys, resource
resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
if sys.platform == 'linux':
    resource.setrlimit(resource.RLIMIT_AS, (536870912, 536870912))
MAX_PAGES = {max_pages}
MAX_PAGE_CHARS = {max_page_chars}
MAX_TEXT_CHARS = {max_text_chars}
try:
    from pypdf import PdfReader
except ImportError:
    sys.stdout.write(json.dumps({{"__error__": "PDF library not available"}}))
    sys.exit(0)
reader = PdfReader(sys.argv[1])
total_pages = len(reader.pages)
pages_preview = []
text_parts = []
for i, page in enumerate(reader.pages[:MAX_PAGES]):
    try:
        text = page.extract_text() or ""
        pages_preview.append({{"page": i + 1, "text": text[:MAX_PAGE_CHARS],
                               "truncated": len(text) > MAX_PAGE_CHARS}})
        text_parts.append(text)
    except Exception as e:
        pages_preview.append({{"page": i + 1, "text": "", "error": str(e)}})
combined_text = "\\n\\n".join(text_parts)
sys.stdout.write(json.dumps({{
    "pages": total_pages,
    "text_preview": combined_text[:MAX_TEXT_CHARS],
    "text_truncated": len(combined_text) > MAX_TEXT_CHARS,
    "pages_preview": pages_preview,
    "preview_pages": len(pages_preview),
}}))
"""


def _preview_pdf(path: str, filename: str) -> Dict[str, Any]:
    """Generate preview for PDF files.

    Runs pypdf in a short-lived subprocess hard-capped on memory (RLIMIT_AS)
    and CPU (RLIMIT_CPU) plus a wall-clock timeout, so a crafted PDF cannot
    exhaust the API worker's memory (CVE-2026-156183); see _PDF_PREVIEW_SCRIPT.
    """
    def _error(msg: str) -> Dict[str, Any]:
        return {
            "type": "pdf",
            "filename": filename,
            "error": msg,
            "pages": 0,
            "text_preview": "",
        }

    # Reject oversized input before spawning a parser at all.
    try:
        size_bytes = os.path.getsize(path)
    except OSError as e:
        logger.error(f"Error reading PDF file {filename}: {e}")
        return _error(str(e))
    if size_bytes > MAX_PDF_PREVIEW_BYTES:
        logger.warning(
            f"Skipping PDF preview for {filename}: {size_bytes} bytes exceeds "
            f"{MAX_PDF_PREVIEW_BYTES} byte preview cap"
        )
        return {
            "type": "pdf",
            "filename": filename,
            "error": "PDF too large to preview",
            "size_bytes": size_bytes,
            "pages": None,
            "text_preview": "",
        }

    script = _PDF_PREVIEW_SCRIPT.format(
        max_pages=MAX_PDF_PAGES,
        max_page_chars=MAX_PDF_PAGE_CHARS,
        max_text_chars=MAX_PDF_TEXT_CHARS,
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script, path],
            capture_output=True,
            timeout=12,
            env={"PATH": "/usr/bin:/bin"},
        )
    except subprocess.TimeoutExpired:
        logger.error(f"PDF preview timed out for {filename}")
        return _error("PDF preview timed out")
    except Exception as e:
        logger.error(f"Error launching PDF preview for {filename}: {e}")
        return _error(str(e))

    if proc.returncode != 0 or not proc.stdout.strip():
        # Non-zero exit covers RLIMIT_AS/RLIMIT_CPU kills (crafted/malformed PDF).
        logger.error(
            f"Error reading PDF file {filename}: child exited {proc.returncode}"
        )
        return _error("Unsupported or malformed PDF")

    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except Exception as e:
        logger.error(f"Error decoding PDF preview for {filename}: {e}")
        return _error("Unsupported or malformed PDF")

    if "__error__" in data:
        logger.error(f"PDF preview unavailable for {filename}: {data['__error__']}")
        return _error(data["__error__"])

    return {"type": "pdf", "filename": filename, **data}


def _dataframe_to_raw_cells(df: pd.DataFrame) -> List[List[Any]]:
    """
    Convert DataFrame to raw cell values, handling special types.
    
    Returns list of lists representing rows of cells.
    """
    rows = []
    for _, row in df.iterrows():
        cells = []
        for val in row:
            cells.append(_convert_cell_value(val))
        rows.append(cells)
    return rows


def _convert_cell_value(val: Any) -> Any:
    """Convert a cell value to a JSON-serializable format."""
    if pd.isna(val):
        return None
    elif isinstance(val, (pd.Timestamp, pd.DatetimeTZDtype)):
        return val.isoformat() if hasattr(val, 'isoformat') else str(val)
    elif isinstance(val, (int, float, str, bool)):
        # Handle infinity and nan for floats
        if isinstance(val, float):
            if pd.isna(val) or val != val:  # NaN check
                return None
            if val == float('inf') or val == float('-inf'):
                return str(val)
        return val
    else:
        # Convert to string for unknown types
        return str(val)


def render_file_description(preview: Dict[str, Any], path: str) -> str:
    """
    Render a file preview as a human-readable description for coder context.
    
    Args:
        preview: Preview dict from generate_file_preview()
        path: File path
        
    Returns:
        Formatted string description
    """
    if not preview:
        return f"File at {path} (no preview available)"
    
    file_type = preview.get("type", "unknown")
    filename = preview.get("filename", "unknown")
    
    if preview.get("error"):
        return f"File: {filename} at {path}\nError: {preview['error']}"
    
    if file_type == "excel":
        return _render_excel_description(preview, path)
    elif file_type == "csv":
        return _render_csv_description(preview, path)
    elif file_type == "pdf":
        return _render_pdf_description(preview, path)
    elif file_type == "text":
        return _render_text_description(preview, path)
    elif file_type == "image":
        return _render_image_description(preview, path)
    elif file_type in ("bi_model", "cad"):
        return (
            render_file_index_line(preview, path, filename)
            + f"\nPath: {path}\nNot loadable from code — the planner reads it with read_file."
        )
    elif file_type == "unsupported":
        return f"File: {filename} at {path}\nType: {preview.get('content_type', 'unknown')}\n{preview.get('message', '')}"
    
    return f"File: {filename} at {path}"


def render_file_index_line(preview: Optional[Dict[str, Any]], path: str, filename: str = "") -> str:
    """Compact one-entry structural summary for the <files> index tier.

    Carries just enough (type, shape, sheet names, column headers) for the
    planner to pick the right file and open it with read_file/inspect_data —
    sample rows and page text stay behind the lazy tools.
    """
    name = (preview or {}).get("filename") or filename or "unknown"
    if not preview:
        return f"{name} — no preview; use read_file to inspect."

    ftype = preview.get("type", "unknown")
    if preview.get("error"):
        return f"{name} — {ftype}, preview error: {preview['error']}"

    if ftype == "excel":
        parts = []
        sheet_previews = preview.get("sheet_previews", {}) or {}
        for sheet_name in (preview.get("sheets") or [])[:MAX_PREVIEW_SHEETS]:
            sp = sheet_previews.get(sheet_name) or {}
            shape = sp.get("shape") or [0, 0]
            desc = f"{sheet_name} ({shape[0]}x{shape[1]})"
            raw = sp.get("raw_cells") or []
            if raw:
                header = [str(c) for c in raw[0] if c is not None][:12]
                if header:
                    desc += f" cols~{header}"
            parts.append(desc)
        extra = preview.get("sheet_count", 0) - len(parts)
        tail = f" (+{extra} more sheets)" if extra > 0 else ""
        return f"{name} — Excel, sheets: " + "; ".join(parts) + tail

    if ftype == "csv":
        shape = preview.get("shape") or [0, 0]
        cols = [str(c) for c in (preview.get("columns") or [])][:20]
        return f"{name} — CSV, {shape[0]} rows x {shape[1]} cols; columns: {cols}"

    if ftype == "pdf":
        head = (preview.get("text_preview") or "").strip().replace("\n", " ")[:120]
        return f"{name} — PDF, {preview.get('pages', 0)} pages. Starts: {head!r}"

    if ftype == "text":
        head = (preview.get("head") or "").strip().replace("\n", " ")[:120]
        structure = _render_json_structure(preview.get("json_structure"))
        shape = f" {structure}." if structure else ""
        return (
            f"{name} — {preview.get('content_type', 'text')}, "
            f"{preview.get('size_bytes', 0):,} bytes.{shape} Starts: {head!r}"
        )

    if ftype == "image":
        return _render_image_description(preview, path)

    if ftype == "bi_model":
        if not preview.get("readable"):
            return f"{name} — {preview.get('format', '').upper()} file; its definitions could not be read."
        counts = preview.get("counts") or {}
        bits = [f"{label}: {n}" for label, n in counts.items() if n]
        if preview.get("has_load_script"):
            bits.insert(0, "load script")
        what = preview.get("title") or name
        return (
            f"{name} — {what}: a BI model definition, no data rows"
            + (f" ({', '.join(bits)})" if bits else "")
            + ". read_file shows its outline; grep_files searches it."
        )

    if ftype == "cad":
        if not preview.get("readable"):
            return f"{name} — {preview.get('format', '').upper()} CAD file; its contents could not be read."
        bits = [f"{label}: {preview[key]}" for key, label in (
            ("part_number", "part number"), ("description", "description"), ("revision", "revision"),
            ("material", "material"), ("components", "components")) if preview.get(key)]
        return (
            f"{name} — CAD {preview.get('kind') or 'model'}"
            + (f" ({', '.join(bits)})" if bits else "")
            + ". read_file shows its outline and picture; grep_files searches it."
        )

    return f"{name} — {preview.get('content_type') or ftype}"


def _render_excel_description(preview: Dict[str, Any], path: str) -> str:
    """Render Excel preview as description."""
    lines = [
        f"Excel File: {preview.get('filename', 'unknown')}",
        f"Path: {path}",
        f"Sheets: {preview.get('sheets', [])}",
        f"Total sheets: {preview.get('sheet_count', 0)}",
        ""
    ]
    
    sheet_previews = preview.get("sheet_previews", {})
    for sheet_name, sheet_data in list(sheet_previews.items())[:3]:  # Show first 3 sheets
        shape = sheet_data.get("shape", [0, 0])
        lines.append(f"=== Sheet: {sheet_name} ({shape[0]} rows x {shape[1]} cols) ===")
        
        if sheet_data.get("error"):
            lines.append(f"Error: {sheet_data['error']}")
        else:
            raw_cells = sheet_data.get("raw_cells", [])
            # Show first 20 rows
            for i, row in enumerate(raw_cells[:20]):
                # Format row, truncating long values
                formatted_row = [_truncate_cell(cell) for cell in row]
                lines.append(f"Row {i}: {formatted_row}")
            
            if len(raw_cells) > 20:
                lines.append(f"... ({len(raw_cells) - 20} more preview rows)")
        
        lines.append("")
    
    if len(sheet_previews) > 3:
        lines.append(f"... and {len(sheet_previews) - 3} more sheets")
    
    return "\n".join(lines)


def _render_csv_description(preview: Dict[str, Any], path: str) -> str:
    """Render CSV preview as description."""
    shape = preview.get("shape", [0, 0])
    lines = [
        f"CSV File: {preview.get('filename', 'unknown')}",
        f"Path: {path}",
        f"Shape: {shape[0]} rows x {shape[1]} columns",
        f"Columns: {preview.get('columns', [])}",
        f"Data types: {preview.get('dtypes', {})}",
        "",
        "Sample rows:"
    ]
    
    head = preview.get("head", [])
    for i, row in enumerate(head[:15]):
        lines.append(f"Row {i}: {row}")
    
    if len(head) > 15:
        lines.append(f"... ({len(head) - 15} more preview rows)")
    
    return "\n".join(lines)


def _render_pdf_description(preview: Dict[str, Any], path: str) -> str:
    """Render PDF preview as description."""
    lines = [
        f"PDF File: {preview.get('filename', 'unknown')}",
        f"Path: {path}",
        f"Total pages: {preview.get('pages', 0)}",
        f"Preview pages: {preview.get('preview_pages', 0)}",
        "",
        "Text preview:",
        preview.get("text_preview", "(no text extracted)"),
    ]
    
    if preview.get("text_truncated"):
        lines.append("... (text truncated)")

    total = preview.get("pages", 0)
    shown = preview.get("preview_pages", 0)
    if total and shown and total > shown:
        lines.append(
            f"({shown} of {total} pages previewed — use read_file with "
            f"page_range, e.g. '{shown + 1}-{min(shown + 5, total)}', for the rest)"
        )
    return "\n".join(lines)


# Outline line prefixes counted for a BI file's index line (see _bi_file_text).
_BI_COUNTS = (
    ("measure ", "measures"), ("dimension ", "dimensions"), ("variable ", "variables"),
    ("field ", "fields"), ("parameter ", "parameters"), ("custom SQL ", "custom SQL"),
    ("join ", "joins"), ("relationship ", "relationships"),
)


def _preview_bi(path: str, filename: str, content_type: str, ext: str) -> Dict[str, Any]:
    """Qlik / Tableau app file: what kind of definition it is and how much it
    defines, from the same outline read_file returns."""
    import os
    from app.data_sources.clients._document_text import extract_document_text

    text = extract_document_text(path, filename)
    lines = text.splitlines()
    counts: Dict[str, int] = {}
    for line in lines:
        for prefix, label in _BI_COUNTS:
            if line.startswith(prefix) and " alternative = " not in line:
                counts[label] = counts.get(label, 0) + 1
    import re

    def distinct(prefix: str) -> int:
        return len({m.group(1) for ln in lines if (m := re.match(prefix + r' "([^"]*)"', ln))})

    sheets = distinct("sheet")
    worksheets = distinct("worksheet")
    dashboards = distinct("dashboard")
    data_sources = sum(1 for ln in lines if ln.startswith("## Data source "))
    for label, n in (("data sources", data_sources), ("sheets", sheets),
                     ("worksheets", worksheets), ("dashboards", dashboards)):
        if n:
            counts[label] = n
    return {
        "type": "bi_model",
        "filename": filename,
        "content_type": content_type,
        "size_bytes": os.path.getsize(path),
        "format": ext,
        "title": lines[0].lstrip("# ").strip() if lines else "",
        "has_load_script": "## Load script" in text,
        "counts": counts,
        "readable": bool(text),
    }


def _preview_cad(path: str, filename: str, content_type: str, ext: str) -> Dict[str, Any]:
    """SOLIDWORKS / STEP file: what it is and the facts that identify it."""
    import os
    from app.data_sources.clients._cad_file import read_cad_file

    cad = read_cad_file(path, filename)
    preview: Dict[str, Any] = {
        "type": "cad",
        "filename": filename,
        "content_type": content_type,
        "size_bytes": os.path.getsize(path),
        "format": ext,
        "readable": cad is not None,
    }
    if cad is not None:
        preview.update({
            "kind": cad.kind,
            "part_number": cad.part_number[:200],
            "description": cad.description[:200],
            "revision": cad.revision[:50],
            "material": cad.material[:200],
            "components": sum(c.quantity for c in cad.components if not c.parent),
        })
    return preview


def _preview_text(path: str, filename: str, content_type: str) -> Dict[str, Any]:
    """Head preview for JSON/text/log files — enough to identify the file and
    decide to read_file it; the full content stays lazy."""
    import os
    size = os.path.getsize(path)
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        head = fh.read(MAX_TEXT_HEAD_CHARS + 1)
    truncated = len(head) > MAX_TEXT_HEAD_CHARS
    preview = {
        "type": "text",
        "filename": filename,
        "content_type": content_type,
        "size_bytes": size,
        "head": head[:MAX_TEXT_HEAD_CHARS],
        "head_truncated": truncated,
    }
    structure = _json_structure(path, filename, content_type, size)
    if structure:
        preview["json_structure"] = structure
    return preview


def _json_structure(path: str, filename: str, content_type: str, size: int) -> Optional[Dict[str, Any]]:
    """Structural summary of a JSON file: keys, and where the records live.

    A 500-character head tells a code generator almost nothing about a nested
    payload — it needs to know which key holds the records and what columns
    they carry. Returns None for anything that isn't parseable JSON.
    """
    is_json = content_type in ("application/json", "application/x-ndjson") or \
        filename.lower().endswith((".json", ".ndjson", ".jsonl"))
    if not is_json or size > MAX_JSON_STRUCTURE_BYTES:
        return None

    import json
    from app.utils.tabular_payload import find_table

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None

    try:
        payload = json.loads(text)
    except ValueError:
        # NDJSON / JSON Lines: one record per line, not a single document.
        try:
            records = [json.loads(line) for line in text.splitlines() if line.strip()]
        except ValueError:
            return None
        if not records or not isinstance(records[0], dict):
            return None
        payload = records

    structure: Dict[str, Any] = {}
    if isinstance(payload, dict):
        structure["top_level"] = "object"
        structure["keys"] = [str(k) for k in list(payload.keys())[:MAX_JSON_STRUCTURE_KEYS]]
    elif isinstance(payload, list):
        structure["top_level"] = "array"
        structure["length"] = len(payload)
    else:
        structure["top_level"] = "scalar"

    rows, table_path = find_table(payload)
    if rows is not None:
        structure["table_path"] = table_path
        structure["row_count"] = len(rows)
        columns: List[str] = []
        for row in rows[:MAX_JSON_STRUCTURE_SAMPLE_ROWS]:
            if not isinstance(row, dict):
                continue
            for key in row.keys():
                if str(key) not in columns:
                    columns.append(str(key))
        structure["columns"] = columns[:MAX_JSON_STRUCTURE_KEYS]
    return structure


def _preview_image(path: str, filename: str, content_type: str) -> Dict[str, Any]:
    """Dimensions + size for images, so the planner knows read_file will show
    it to a vision model instead of seeing 'unsupported'."""
    import os
    size = os.path.getsize(path)
    width = height = None
    try:
        from PIL import Image
        with Image.open(path) as im:
            width, height = im.size
    except Exception:
        pass
    return {
        "type": "image",
        "filename": filename,
        "content_type": content_type,
        "size_bytes": size,
        "width": width,
        "height": height,
    }


def _render_json_structure(structure: Optional[Dict[str, Any]]) -> str:
    """One-line shape summary of a JSON payload: where the records are and
    what columns they carry."""
    if not structure:
        return ""
    parts = []
    if structure.get("top_level") == "object":
        parts.append(f"JSON object, keys: {structure.get('keys') or []}")
    elif structure.get("top_level") == "array":
        parts.append(f"JSON array of {structure.get('length', 0)} items")
    else:
        parts.append("JSON scalar")
    if structure.get("row_count") is not None:
        where = f"at '{structure['table_path']}'" if structure.get("table_path") else "at the top level"
        parts.append(
            f"{structure['row_count']} records {where}, "
            f"columns: {structure.get('columns') or []}"
        )
    return "; ".join(parts)


def _render_text_description(preview: Dict[str, Any], path: str) -> str:
    lines = [
        f"Text File: {preview.get('filename', 'unknown')}",
        f"Type: {preview.get('content_type', 'text')}",
        f"Size: {preview.get('size_bytes', 0):,} bytes",
    ]
    structure = _render_json_structure(preview.get("json_structure"))
    if structure:
        lines.append(f"Structure: {structure}")
    lines += [
        "",
        "Head:",
        preview.get("head", ""),
    ]
    if preview.get("head_truncated"):
        lines.append("... (use read_file with this file's id to read the full content)")
    return "\n".join(lines)


def _render_image_description(preview: Dict[str, Any], path: str) -> str:
    dims = ""
    if preview.get("width") and preview.get("height"):
        dims = f", {preview['width']}×{preview['height']}"
    return (
        f"Image: {preview.get('filename', 'unknown')} "
        f"({preview.get('content_type', 'image')}{dims}, "
        f"{preview.get('size_bytes', 0):,} bytes). "
        "Call read_file with this file's id to view it."
    )


def _truncate_cell(val: Any, max_len: int = 50) -> Any:
    """Truncate a cell value for display."""
    if val is None:
        return None
    if isinstance(val, str) and len(val) > max_len:
        return val[:max_len] + "..."
    return val

