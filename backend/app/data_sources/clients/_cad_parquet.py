"""One CAD file as one row of the ``cad_files`` SQL table.

Questions across a folder of parts ("which assemblies use this bracket",
"everything made of 6061") are joins and filters, not reads: opening thousands
of files one by one cannot answer them. Each file's identity, properties and
components become a row, so they can.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from app.data_sources.clients._cad_file import CAD_EXTS, read_cad_file
from app.data_sources.clients._pcap_parquet import DecodeError
from app.data_sources.fast.parquet_crypto import decryption_properties, encryption_properties
from app.services import storage

logger = logging.getLogger(__name__)

EXTENSIONS = CAD_EXTS

COMPONENT = pa.struct([
    ("name", pa.string()),
    ("file", pa.string()),
    ("configuration", pa.string()),
    ("quantity", pa.int64()),
    ("parent", pa.string()),
])
CAD_SCHEMA = pa.schema([
    ("file_id", pa.string()),
    ("file_name", pa.string()),
    ("kind", pa.string()),
    ("part_number", pa.string()),
    ("description", pa.string()),
    ("revision", pa.string()),
    ("material", pa.string()),
    ("properties", pa.string()),
    ("configurations", pa.list_(pa.string())),
    ("component_count", pa.int64()),
    ("components", pa.list_(COMPONENT)),
    ("components_truncated", pa.bool_()),
])

DESCRIPTION = (
    "One row per SOLIDWORKS or STEP file. kind is part, assembly or drawing; unset values are NULL. "
    "properties is a JSON object of the file's custom properties (properties::JSON->>'Vendor'). "
    "components lists what an assembly uses, one entry per component and parent; quantity counts it inside one "
    "parent, and an empty parent means directly in this assembly. Find where a part is used with "
    "SELECT f.file_id, c.name, c.quantity FROM cad_files f, UNNEST(f.components) AS u(c) WHERE c.file ILIKE '%bracket%'. "
    "Compare names with ILIKE: case and spacing vary between files."
)


def _text(value: str):
    """A property as one line, or None: SQL reads an absent value as NULL."""
    return re.sub(r"\s+", " ", str(value or "")).strip()[:4000] or None


def convert_cad_file(source: Path, file_id: str, destination: Path) -> None:
    cad = read_cad_file(str(source), Path(file_id).name)
    if cad is None:
        raise DecodeError("Not a readable CAD file", retryable=False)
    properties: dict = {}
    # The active configuration's value wins, then the file-wide one.
    for name, value, configuration in sorted(
        cad.properties,
        key=lambda p: 0 if p[2] and p[2] == cad.active_configuration else 1 if not p[2] else 2,
    ):
        if _text(value):
            properties.setdefault(_text(name) or "", _text(value))
    row = {
        "file_id": file_id,
        "file_name": Path(file_id).name,
        "kind": cad.kind,
        "part_number": _text(cad.part_number),
        "description": _text(cad.description),
        "revision": _text(cad.revision),
        "material": _text(cad.material),
        "properties": json.dumps(properties, ensure_ascii=False),
        "configurations": [c for c in map(_text, cad.configurations) if c],
        "component_count": sum(c.quantity for c in cad.components if not c.parent),
        "components": [
            {"name": _text(c.name), "file": _text(c.file), "configuration": _text(c.configuration),
             "quantity": c.quantity, "parent": _text(c.parent) or ""}
            for c in cad.components
        ],
        "components_truncated": cad.components_truncated or cad.incomplete,
    }
    pq.write_table(
        pa.Table.from_pylist([row], schema=CAD_SCHEMA), destination,
        compression="zstd", encryption_properties=encryption_properties(),
    )


# Joined tables of recent file sets. One tiny file per CAD file is cheap to keep
# current but slow to scan by the thousand, so indexing also writes them joined.
# An artifact never changes (its name is the file's version), so the same set
# of them is always the same table.
_JOINED_PREFIX = "cad_files-"
_JOINED_MAX_BYTES = 128 * 1024 * 1024
_joined: "OrderedDict[str, pa.Table]" = OrderedDict()
_joined_lock = Lock()


def _joined_path(artifacts: list[Path]) -> Path:
    digest = hashlib.sha256("\0".join(p.name for p in artifacts).encode()).hexdigest()
    return artifacts[0].parent / f"{_JOINED_PREFIX}{digest}.parquet"


def joined_table(artifacts: list[Path]) -> pa.Table:
    """The rows of these artifacts as one table."""
    artifacts = sorted(artifacts)
    path = _joined_path(artifacts)
    with _joined_lock:
        if str(path) in _joined:
            _joined.move_to_end(str(path))
            return _joined[str(path)]
    table = None
    if storage.ensure_local(path, fresh=False):
        try:
            table = _read([path])
        except (OSError, pa.ArrowException):
            logger.warning("Joined CAD table %s is unreadable; reading the files' own rows", path.name)
    if table is None:
        table = _read(artifacts)
    with _joined_lock:
        _joined[str(path)] = table
        # The newest stays even alone over the cap: it is already in memory.
        while len(_joined) > 1 and sum(t.nbytes for t in _joined.values()) > _JOINED_MAX_BYTES:
            _joined.popitem(last=False)
    return table


def _read(paths: list[Path]) -> pa.Table:
    scan = ds.ParquetFragmentScanOptions(decryption_properties=decryption_properties())
    parquet = ds.ParquetFileFormat(default_fragment_scan_options=scan)
    return ds.dataset(paths, format=parquet, schema=CAD_SCHEMA).to_table().combine_chunks()


def store_joined(artifacts: list[Path]) -> None:
    """Write the joined table for this file set and drop the previous ones."""
    artifacts = sorted(artifacts)
    path = _joined_path(artifacts)
    if not storage.ensure_local(path, fresh=False):
        with TemporaryDirectory(dir=path.parent) as work:
            part = Path(work) / "joined.parquet"
            pq.write_table(_read(artifacts), part, compression="zstd", encryption_properties=encryption_properties())
            os.replace(part, path)
        storage.persist(path)
    for old in path.parent.glob(f"{_JOINED_PREFIX}*.parquet"):
        if old != path:
            storage.discard(old)
            old.unlink(missing_ok=True)
