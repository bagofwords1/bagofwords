"""Readable outlines of CAD files: SOLIDWORKS models and STEP exchange files.

``.sldprt`` / ``.sldasm`` / ``.slddrw`` and ``.step`` / ``.stp`` files describe
engineering parts: what they are made of, how they are named and revised, and
which components an assembly holds. This module turns one such file into a
plain-text outline, so the agent can ``read_file`` and ``grep_files`` it like
a PDF or a Word file, and pulls out the preview picture SOLIDWORKS saves in the
file. It is dispatched from ``_document_text.extract_document_text``; every
file source that reads ``DOC_EXTS`` picks these formats up from there.

The outline is written for grep, one fact per line, each line complete on its
own::

    property "PartNo" = "91274A141" (configuration "Default")
    component "BRACKET" quantity = 4 (file "BRACKET.SLDPRT")

What is NOT here: the solid geometry of a native SOLIDWORKS file. It is a
proprietary kernel format; only what SOLIDWORKS also saves as XML is read.
STEP geometry is drawn by ``_step_model``.

Format notes
------------
* SOLIDWORKS 2015 and later: a sequence of raw-deflate chunks. Each starts with
  a fixed marker, then crc / packed size / size / name length, then the name
  with every byte rotated by a per-file number of bits, then the data. The
  useful chunks are XML (``docProps/*``, ``swXmlContents/*``) and a PNG.
* Before 2015 the same streams sit in an OLE2 compound file, and the custom
  properties in the standard OLE property sets.
* STEP (ISO 10303-21) is text: ``#12=PRODUCT('id','name',...);``. Only the
  entity types used here are parsed; geometry is skipped at regex speed.

Files are read through mmap and every limit below bounds work, not file size.
"""
from __future__ import annotations

import io
import logging
import mmap
import re
import struct
import time
import zlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple

from app.data_sources.clients._bi_file_text import _leaf, _one_line

logger = logging.getLogger(__name__)

SOLIDWORKS_EXTS = {"sldprt", "sldasm", "slddrw"}
STEP_EXTS = {"step", "stp"}
CAD_EXTS = SOLIDWORKS_EXTS | STEP_EXTS

_KIND_BY_EXT = {"sldprt": "part", "sldasm": "assembly", "slddrw": "drawing"}

_MARKER = b"\x14\x00\x06\x00\x08\x00"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_STREAM = 64 * 1024 * 1024
_MAX_TOTAL = 128 * 1024 * 1024
_MAX_CHUNKS = 200_000
# One parsed element or attribute costs far more memory than its text, so a
# small file can inflate into a huge tree; the tree has its own bound.
_MAX_XML_NODES = 1_000_000
_MAX_XML_TAG = 1024 * 1024
_MAX_PREVIEW = 16 * 1024 * 1024

# Bounds on what one outline lists. A plant-size assembly can hold hundreds of
# thousands of instances; they are counted, and distinct ones listed to here.
_MAX_COMPONENTS = 5_000
_MAX_INSTANCES = 2_000_000
_MAX_DEPTH = 40
_MAX_FEATURES = 1_000
_MAX_PROPERTIES = 2_000
_MAX_TABLE_ROWS = 5_000

_PART_NUMBER_KEYS = ("partnumber", "partno", "partnum", "number", "documentnumber", "docnumber", "drawingnumber")
_DESCRIPTION_KEYS = ("description", "desc", "title", "partname")
_REVISION_KEYS = ("revision", "rev", "revno", "revisionnumber")
_MATERIAL_KEYS = ("material", "partmaterial")


def is_cad_ext(ext: Optional[str]) -> bool:
    return bool(ext) and str(ext).lstrip(".").lower() in CAD_EXTS


@dataclass
class Component:
    """One distinct component of an assembly and how often it is used."""
    name: str
    file: str = ""
    configuration: str = ""
    quantity: int = 0
    parent: str = ""  # empty: directly in the top assembly
    size_mm: Optional[Tuple[float, float, float]] = None


@dataclass
class CadFile:
    name: str
    kind: str  # part | assembly | drawing
    format: str
    configurations: List[str] = field(default_factory=list)
    active_configuration: str = ""
    # (name, value, configuration); configuration "" = the whole file
    properties: List[Tuple[str, str, str]] = field(default_factory=list)
    materials: List[Tuple[str, str]] = field(default_factory=list)  # (material, configuration)
    components: List[Component] = field(default_factory=list)
    components_truncated: bool = False
    incomplete: bool = False  # a limit stopped the read; what is here is right, but not all of it
    size_mm: Optional[Tuple[float, float, float]] = None
    tables: List[Tuple[str, List[List[str]]]] = field(default_factory=list)
    features: List[Tuple[str, str, List[Tuple[str, str]]]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    facts: List[Tuple[str, str]] = field(default_factory=list)

    def _first(self, keys: Tuple[str, ...]) -> str:
        """The value of the best-known property name, active configuration first."""
        def rank(configuration: str) -> int:
            return 0 if configuration == self.active_configuration and configuration else (1 if not configuration else 2)

        ordered = sorted(self.properties, key=lambda p: rank(p[2]))
        for key in keys:
            for name, value, _ in ordered:
                if value.strip() and re.sub(r"[^a-z]", "", name.lower()) == key:
                    # Some templates repeat the value on several lines.
                    return value.strip().splitlines()[0].strip()
        return ""

    @property
    def part_number(self) -> str:
        return self._first(_PART_NUMBER_KEYS)

    @property
    def description(self) -> str:
        return self._first(_DESCRIPTION_KEYS)

    @property
    def revision(self) -> str:
        return self._first(_REVISION_KEYS)

    @property
    def material(self) -> str:
        for material, configuration in self.materials:
            if configuration == self.active_configuration:
                return material
        return self.materials[0][0] if self.materials else self._first(_MATERIAL_KEYS)


def read_cad_file(path: str, name: Optional[str] = None) -> Optional[CadFile]:
    """Everything readable in one CAD file, or None when it is not one."""
    leaf = _leaf(name or path)
    ext = leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""
    if ext in SOLIDWORKS_EXTS:
        return _read_solidworks(path, leaf, _KIND_BY_EXT[ext])
    if ext in STEP_EXTS:
        return _read_step(path, leaf)
    return None


def extract_cad_text(path: str, name: str, max_chars: int) -> str:
    """Outline of one CAD file, "" when it is not readable as one."""
    cad = read_cad_file(path, name)
    if cad is None:
        return ""
    text = render_outline(cad)
    if max_chars and len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n… (outline truncated)"
    return text


# ---------------------------------------------------------------------------
# Outline
# ---------------------------------------------------------------------------

def _q(value: str) -> str:
    return '"' + _one_line(value).replace('"', "'") + '"'


def _size(size: Tuple[float, float, float]) -> str:
    return " x ".join(f"{v:.4g}" if v < 1000 else f"{v:.0f}" for v in size) + " mm"


def render_outline(cad: CadFile) -> str:
    out = [f"{cad.format} {cad.kind}: {cad.name}"]
    if cad.incomplete:
        out.append("INCOMPLETE: this file is too large to read in full; components, quantities and other entries are missing")
    for label, value in (("part number", cad.part_number), ("description", cad.description),
                         ("revision", cad.revision), ("material", cad.material)):
        if value:
            out.append(f"{label}: {_one_line(value)}")
    if cad.size_mm:
        out.append(f"overall size (bounding box, approximate): {_size(cad.size_mm)}")
    out += [f"{label}: {_one_line(value)}" for label, value in cad.facts if value]
    for name in cad.configurations:
        out.append(f"configuration {_q(name)}" + (" (active)" if name == cad.active_configuration else ""))
    for material, configuration in cad.materials:
        # A material with no configuration sits on a body, or in the file only.
        out.append(f"material {_q(material)}" + (f" (configuration {_q(configuration)})" if configuration
                                                 else " (in the file, not assigned to a configuration)"))
    for name, value, configuration in cad.properties:
        out.append(f"property {_q(name)} = {_q(value)}"
                   + (f" (configuration {_q(configuration)})" if configuration else ""))

    if cad.components:
        out.append("")
        total = sum(c.quantity for c in cad.components if not c.parent)
        out.append(f"## Components ({total} directly in this assembly; quantities are per parent)")
        for c in cad.components:
            details = [f"file {_q(c.file)}"] if c.file else []
            if c.configuration:
                details.append(f"configuration {_q(c.configuration)}")
            if c.size_mm:
                details.append(f"size {_size(c.size_mm)}")
            out.append(f"component {_q(c.name)} quantity = {c.quantity}"
                       + (f" in {_q(c.parent)}" if c.parent else "")
                       + (f" ({', '.join(details)})" if details else ""))
        if cad.components_truncated:
            out.append("… more components not listed")

    for title, rows in cad.tables:
        out += ["", f"## Table {_q(title)}"]
        out += [" | ".join(_one_line(cell, 500) for cell in row) for row in rows]

    if cad.features:
        out += ["", "## Features (dimensions as displayed, in the document's own units)"]
        for name, kind, dimensions in cad.features:
            out.append(f"feature {_q(name)}" + (f" ({kind})" if kind else "")
                       + (": " + ", ".join(f"{d} = {_one_line(v, 200)}" for d, v in dimensions) if dimensions else ""))
    if cad.notes:
        out += ["", "## Notes"]
        out += [f"note {_q(n)}" for n in cad.notes]
    return "\n".join(out)


# ---------------------------------------------------------------------------
# SOLIDWORKS containers
# ---------------------------------------------------------------------------

def _wanted(name: str) -> bool:
    return (name.startswith("docProps/") and name.endswith(".xml")) or name in (
        "PreviewPNG", "swXmlContents/KeyWords", "swXmlContents/Features", "swXmlContents/Tables",
        "swXmlContents/COMPINSTANCETREE", "swXmlContents/MATERIALTREE",
    )


def _rotate(raw: bytes, bits: int) -> bytes:
    return bytes(((c << bits) | (c >> (8 - bits))) & 0xFF for c in raw)


def _file_rotation(names: List[bytes]) -> Optional[int]:
    """The number of bits this file rotates its chunk names by."""
    for bits in range(8):
        plain = [_rotate(n, bits) for n in names]
        if any(n.startswith((b"docProps/", b"swXmlContents/", b"PreviewPNG")) for n in plain):
            return bits
    return None


def _chunks(buf) -> Iterator[Tuple[bytes, int, int]]:
    """(raw name, data offset, packed size) of every chunk in the file."""
    size, at = len(buf), 0
    for _ in range(_MAX_CHUNKS):
        at = buf.find(_MARKER, at)
        if at < 0 or at + 26 > size:
            return
        packed, _unpacked, name_len = struct.unpack_from("<III", buf, at + 14)
        data = at + 26 + name_len
        if 0 < name_len <= 1024 and 0 < packed <= size - data:
            yield bytes(buf[at + 26:data]), data, packed
        at += len(_MARKER)


# Present among the streams when a limit cut or skipped one of them.
_CUT = "!cut"


def _modern_streams(buf, wanted) -> Dict[str, bytes]:
    chunks = list(_chunks(buf))
    bits = _file_rotation([name for name, _, _ in chunks])
    if bits is None:
        return {}
    streams: Dict[str, bytes] = {}
    budget = _MAX_TOTAL
    for raw, at, packed in chunks:
        name = _rotate(raw, bits).decode("latin-1")
        if name in streams or not wanted(name):
            continue
        if packed > _MAX_STREAM or budget <= 0:
            streams[_CUT] = b""
            continue
        inflater = zlib.decompressobj(-15)
        try:
            data = inflater.decompress(bytes(buf[at:at + packed]), min(_MAX_STREAM, budget))
        except zlib.error:
            continue
        if inflater.unconsumed_tail:
            streams[_CUT] = b""
        budget -= len(data)
        streams[name] = data
    return streams


def _ole_streams(path: str, wanted) -> Tuple[Dict[str, bytes], List[Tuple[str, str]]]:
    """The same streams, and the custom properties, of a pre-2015 file."""
    import olefile

    streams: Dict[str, bytes] = {}
    properties: List[Tuple[str, str]] = []
    budget = _MAX_TOTAL
    with olefile.OleFileIO(path) as ole:
        for entry in ole.listdir(streams=True, storages=False):
            name = "/".join(entry)
            size = ole.get_size(entry)
            if not wanted(name):
                continue
            if size > min(_MAX_STREAM, budget):
                streams[_CUT] = b""
                continue
            data = ole.openstream(entry).read()
            if name.startswith("swXmlContents/") and b"<" not in data[:16]:
                for window in (15, -15):
                    try:
                        inflater = zlib.decompressobj(window)
                        data = inflater.decompress(data, max(1, min(_MAX_STREAM, budget)))
                        if inflater.unconsumed_tail:
                            streams[_CUT] = b""
                        break
                    except zlib.error:
                        continue
            budget -= len(data)
            streams[name] = data
        summary = "\x05SummaryInformation"
        if ole.exists(summary):
            values = ole.getproperties(summary)
            for key, label in ((2, "Title"), (3, "Subject"), (4, "Author"), (5, "Keywords"), (6, "Comments")):
                properties.append((label, _text(values.get(key))))
        documents = "\x05DocumentSummaryInformation"
        if ole.exists(documents):
            for item in ole.get_userdefined_properties(documents):
                properties.append((_text(item.get("property_name")), _text(item.get("value"))))
    return streams, [(k, v) for k, v in properties if k and v]


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        for encoding in ("utf-8", "cp1252"):
            try:
                value = value.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            value = value.decode("latin-1")
    return str(value).replace("\x00", "").strip()


def _solidworks_streams(path: str, wanted) -> Tuple[Dict[str, bytes], List[Tuple[str, str]]]:
    with open(path, "rb") as fh:
        head = fh.read(8)
        if len(head) < 8:
            return {}, []
        if head == _OLE_MAGIC:
            return _ole_streams(path, wanted)
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            return _modern_streams(buf, wanted), []


def solidworks_preview(path: str) -> Optional[bytes]:
    """The preview picture (PNG) saved in a SOLIDWORKS file, or None."""
    try:
        streams, _ = _solidworks_streams(path, lambda name: name == "PreviewPNG")
    except Exception as e:
        logger.debug("no SOLIDWORKS preview in %s: %s", path, e)
        return None
    png = streams.get("PreviewPNG") or b""
    return png if png.startswith(_PNG_MAGIC) and len(png) <= _MAX_PREVIEW else None


def solidworks_preview_from_bytes(data: bytes) -> Optional[bytes]:
    import os
    import tempfile

    with tempfile.NamedTemporaryFile(delete=False) as fh:
        fh.write(data)
    try:
        return solidworks_preview(fh.name)
    finally:
        os.unlink(fh.name)


# ---------------------------------------------------------------------------
# SOLIDWORKS XML
# ---------------------------------------------------------------------------

_BAD_XML_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml(data: Optional[bytes], cad: CadFile):
    """Root element of one saved XML stream, or None. Some streams carry a
    length prefix before the document and stray control characters inside.
    A stream over the size limits gives the part read so far, and marks ``cad``."""
    if not data:
        return None
    from defusedxml import ElementTree

    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        text = data.decode("utf-8", "replace")
    start, end = text.find("<"), text.rfind(">")
    if start < 0 or end < start:
        return None
    text = _BAD_XML_CHARS.sub("", text[start:end + 1])
    text = re.sub(r"^<\?xml[^>]*\?>", "", text)
    if re.search("<[^<]{%d}" % _MAX_XML_TAG, text):
        cad.incomplete = True
        return None
    document = io.BytesIO(text.encode("utf-8", "replace"))
    del text
    root, nodes = None, 0
    try:
        for _, element in ElementTree.iterparse(document, events=("start",)):
            root = element if root is None else root
            nodes += 1 + len(element.attrib)
            if nodes > _MAX_XML_NODES:
                cad.incomplete = True
                return root
    except Exception as e:
        logger.debug("unreadable SOLIDWORKS XML: %s", e)
        # A stream cut at the size limit ends mid-document; its start is good.
        return root if cad.incomplete else None
    return root


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _each(root, *names: str):
    if root is not None:
        for element in root.iter():
            if _local(element.tag) in names:
                yield element


def _xml_properties(root) -> List[Tuple[str, str]]:
    found = []
    for element in _each(root, "property"):
        name = (element.get("name") or "").strip()
        value = "".join(element.itertext()).strip()
        # Name-less entries are the property set's own bookkeeping.
        if name and value:
            found.append((name, value))
    return found


# Symbols SOLIDWORKS writes as tags inside dimension and note text.
_SYMBOLS = {"MOD-DIAM": "Ø", "MOD-DEG": "°", "MOD-PM": "±", "HOLE-DEPTH": "depth ", "HOLE-SPOT": " counterbore ",
            "HOLE-SINK": " countersink "}
_SYMBOL_RE = re.compile(r"<([A-Z]+-[A-Z0-9]+)>")


def _symbols(text: Optional[str]) -> str:
    return _one_line(_SYMBOL_RE.sub(lambda m: _SYMBOLS.get(m.group(1), m.group(0)), text or ""))


# Entries every document's feature tree has; they say nothing about this one.
_TREE_FOLDERS = {
    "Annotations", "Surface Bodies", "Solid Bodies", "SOLIDWORKS Materials", "Ambient", "Directional", "Equations",
    "Exploded Views", "Sensors", "Favorites", "History", "Selection Sets", "Lights, Cameras and Scene",
    "Design Binder", "Comments", "Origin", "Plane", "Detail Folder", "Tables", "Title Block Table", "Bill of Materials",
    "Mates", "Live Section Planes", "ExplView", "Explode Step", "3DExplode", "Block", "Markups", "Notes",
}
_TREE_FOLDERS_LOWER = {name.lower() for name in _TREE_FOLDERS}


def _material(value: Optional[str]) -> str:
    material = _one_line(value).rsplit("|", 1)[-1].strip()
    return "" if "<not specified>" in material else material


def _read_keywords(cad: CadFile, root) -> Dict[str, str]:
    """Features, dimensions, notes and per-configuration materials. Returns
    {configuration id: name}, which the property streams are keyed by."""
    ids: Dict[str, str] = {}
    if root is None:
        return ids
    for element in root:
        tag = _local(element.tag)
        name = _one_line(element.get("Name"))
        if tag == "Configuration":
            ids[element.get("id") or ""] = name
            material = _material(element.get("Material"))
            if material:
                cad.materials.append((material, name))
        elif tag == "Note":
            note = _symbols(element.text)
            # A bare number is a balloon, not a note.
            if len(note) > 3 and note not in cad.notes and len(cad.notes) < _MAX_FEATURES:
                cad.notes.append(note)
        elif tag not in ("Reference", "Table"):
            kind = _one_line(element.get("Type")) or ("Hole Wizard" if tag == "HoleWizard" else
                                                      tag if tag != "Feature" else "")
            dimensions = [(_one_line(d.get("Name")), _symbols(d.text)) for d in _each(element, "Dimension")]
            dimensions = [(d, v) for d, v in dimensions if v]
            if not name or (kind.lower() in _TREE_FOLDERS_LOWER and not dimensions):
                continue
            if len(cad.features) < _MAX_FEATURES:
                cad.features.append((name, kind, dimensions[:100]))
    return ids


def _file_name(path: Optional[str]) -> str:
    return (path or "").replace("\\", "/").rsplit("/", 1)[-1]


def _box(value: Optional[str]) -> Optional[Tuple[float, float, float]]:
    """Extents in mm of a saved bounding box (two corners, in metres)."""
    try:
        v = [float(x) for x in (value or "").split()]
    except ValueError:
        return None
    if len(v) != 6:
        return None
    size = tuple(abs(v[i + 3] - v[i]) * 1000 for i in range(3))
    # An empty box is saved with inverted, enormous corners.
    return size if 0 < max(size) < 1e7 else None  # type: ignore[return-value]


def _read_instances(cad: CadFile, root) -> None:
    """The component tree: which model uses which, and how often."""
    if root is None:
        return
    files: Dict[str, str] = {}
    models: Dict[str, object] = {}
    active, header_file = None, None
    for element in root.iter():
        tag = _local(element.tag)
        if tag == "swFile":
            files[element.get("id") or ""] = _file_name(element.get("swPath"))
        elif tag == "swHeader":
            inner = next(_each(element, "swFile"), None)
            header_file = inner.get("id") if inner is not None else None
        elif tag == "swModel":
            models[element.get("id") or ""] = element
        elif tag == "swConfiguration":
            if active is None or element.get("swMostRecentConfiguration") == "YES":
                active = element
    top = models.get(active.get("swModelRef")) if active is not None else None
    if top is None:
        top = next((m for m in models.values() if m.get("swFileRef") == header_file), None)
    if top is None:
        return
    if not cad.active_configuration:
        cad.active_configuration = _one_line(top.get("swConfigurationName"))
    cad.size_mm = _box(top.get("swBoundingBox"))

    seen, instances = {top.get("id")}, 0
    # Each distinct sub-assembly is listed once, with quantities per parent, so
    # a tree that repeats a module a thousand times stays small.
    queue: List[Tuple[object, str, int]] = [(top, "", 0)]
    while queue:
        model, parent, depth = queue.pop(0)
        counts: Counter = Counter()
        for ref in model:
            if _local(ref.tag) != "swReference" or ref.get("swSuppressed") == "YES":
                continue
            instances += 1
            if instances > _MAX_INSTANCES:
                cad.components_truncated = True
                return
            counts[(ref.get("swModelRef"), ref.get("swName") or "", ref.get("swConfigurationName") or "")] += 1
        for (model_id, name, configuration), quantity in counts.items():
            if len(cad.components) >= _MAX_COMPONENTS:
                cad.components_truncated = True
                return
            child = models.get(model_id)
            cad.components.append(Component(
                name=_one_line(name),
                file=files.get(child.get("swFileRef") or "", "") if child is not None else "",
                configuration=_one_line(configuration), quantity=quantity, parent=parent,
                size_mm=_box(child.get("swBoundingBox")) if child is not None else None,
            ))
            if child is not None and model_id not in seen and depth < _MAX_DEPTH:
                seen.add(model_id)
                if any(_local(r.tag) == "swReference" for r in child):
                    queue.append((child, _one_line(name), depth + 1))


def _read_tables(cad: CadFile, root) -> None:
    budget = _MAX_TABLE_ROWS
    for table in _each(root, "Table"):
        # Title blocks repeat the properties, wrapped in form text.
        if (table.get("Table_Type") or "").lower() == "general" and "title block" in (
                table.get("Display_Name") or "").lower():
            continue
        rows = []
        for row in _each(table, "Row"):
            cells = [_one_line(" ".join(_symbols(t.get("Text")) for t in _each(column, "Text_Element")))
                     for column in _each(row, "Column")]
            if any(cells):
                rows.append(cells)
            if len(rows) >= budget:
                break
        budget -= len(rows)
        if rows:
            cad.tables.append((_one_line(table.get("Display_Name")) or "Table", rows))
        if budget <= 0:
            return


def _read_solidworks(path: str, leaf: str, kind: str) -> Optional[CadFile]:
    streams, ole_properties = _solidworks_streams(path, _wanted)
    cut = streams.pop(_CUT, None) is not None
    if not streams and not ole_properties:
        return None
    cad = CadFile(name=leaf, kind=kind, format="SOLIDWORKS", incomplete=cut)

    for configuration in _each(_xml(streams.get("swXmlContents/Features"), cad), "swConfiguration"):
        if configuration.get("swMostRecentConfiguration") == "YES":
            cad.active_configuration = _one_line(configuration.get("swName"))
    ids = _read_keywords(cad, _xml(streams.get("swXmlContents/KeyWords"), cad))
    cad.configurations = [name for name in ids.values() if name]
    _read_instances(cad, _xml(streams.get("swXmlContents/COMPINSTANCETREE"), cad))
    if not cad.active_configuration and len(cad.configurations) == 1:
        cad.active_configuration = cad.configurations[0]
    _read_tables(cad, _xml(streams.get("swXmlContents/Tables"), cad))
    if not cad.materials:
        for element in _each(_xml(streams.get("swXmlContents/MATERIALTREE"), cad), "material"):
            material = _material(element.get("name"))
            if material and (material, "") not in cad.materials:
                cad.materials.append((material, ""))

    properties = [(k, v, "") for k, v in ole_properties]
    for name in sorted(streams):
        if name == "docProps/custom.xml":
            properties += [(k, v, "") for k, v in _xml_properties(_xml(streams[name], cad))]
        elif m := re.fullmatch(r"docProps/Config-(\d+)-Properties\.xml", name):
            owner = ids.get(m.group(1)) or f"#{m.group(1)}"
            properties += [(k, v, owner) for k, v in _xml_properties(_xml(streams[name], cad))]
    cad.properties = list(dict.fromkeys(properties))[:_MAX_PROPERTIES]

    core = _xml(streams.get("docProps/core.xml"), cad)
    labels = {"title": "title", "subject": "subject", "creator": "author", "keywords": "keywords",
              "description": "comments", "lastModifiedBy": "last saved by", "modified": "last saved"}
    # The stream lists every save, newest first.
    for element in core if core is not None else ():
        label = labels.pop(_local(element.tag), None)
        if label and (element.text or "").strip():
            cad.facts.append((label, element.text or ""))
    return cad


# ---------------------------------------------------------------------------
# STEP
# ---------------------------------------------------------------------------

_STEP_TYPES = (
    b"PRODUCT", b"PRODUCT_DEFINITION", b"PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS", b"PRODUCT_DEFINITION_FORMATION",
    b"PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE", b"NEXT_ASSEMBLY_USAGE_OCCURRENCE", b"PROPERTY_DEFINITION",
    b"PROPERTY_DEFINITION_REPRESENTATION", b"REPRESENTATION", b"DESCRIPTIVE_REPRESENTATION_ITEM",
    b"MANIFOLD_SOLID_BREP", b"BREP_WITH_VOIDS",
)
_STEP_ENTITY_RE = re.compile(rb"#(\d+)\s*=\s*(" + b"|".join(sorted(_STEP_TYPES, key=len, reverse=True)) + rb")\s*\(")
_STEP_TOKEN_RE = re.compile(rb"'((?:[^']|'')*)'|(#\d+)|([()])|([^\s,()'#]+)|,")
_MAX_STEP_ENTITIES = 1_000_000
_MAX_STEP_ENTITY_BYTES = 1024 * 1024
_STEP_TIME_BUDGET_SECONDS = 30.0


def _step_string(raw: bytes) -> str:
    r"""Decode a STEP string: '' quotes, \X2\ / \X4\ / \X\ / \S\ escapes."""
    text = raw.decode("utf-8", "replace").replace("''", "'")
    if "\\" not in text:
        return re.sub(r"[\r\n]+", "", text)

    def wide(m) -> str:
        try:
            return bytes.fromhex(m.group(2)).decode("utf-16-be" if m.group(1) == "2" else "utf-32-be", "replace")
        except ValueError:
            return ""

    text = re.sub(r"[\r\n]+", "", text)
    text = re.sub(r"\\X([24])\\([0-9A-Fa-f]*)\\X0\\", wide, text)
    text = re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r"\\S\\(.)", lambda m: chr((ord(m.group(1)) + 128) & 0xFF), text)
    return text.replace("\\\\", "\\")


def _step_args(buf, at: int) -> list:
    """Arguments of the entity whose '(' ends just before ``at``: strings as
    str, references as int, lists nested, everything else dropped to None."""
    stack: List[list] = [[]]
    limit = min(len(buf), at + _MAX_STEP_ENTITY_BYTES)
    while at < limit:
        m = _STEP_TOKEN_RE.search(buf, at, limit)
        if not m:
            break
        at = m.end()
        if m.group(1) is not None:
            stack[-1].append(_step_string(m.group(1)))
        elif m.group(2):
            stack[-1].append(int(m.group(2)[1:]))
        elif m.group(3) == b"(":
            inner: list = []
            stack[-1].append(inner)
            stack.append(inner)
        elif m.group(3) == b")":
            if len(stack) == 1:
                break
            stack.pop()
        elif m.group(4):
            stack[-1].append(None)
    return stack[0]


def _arg(args: list, index: int, kind):
    value = args[index] if index < len(args) else None
    return value if isinstance(value, kind) else ("" if kind is str else None)


def _step_header(buf) -> List[Tuple[str, str]]:
    end = buf.find(b"ENDSEC", 0, 1024 * 1024)
    head = bytes(buf[:end if end > 0 else 64 * 1024])
    facts = []
    if m := re.search(rb"FILE_DESCRIPTION\s*\(", head):
        args = _step_args(head, m.end())
        lines = args[0] if args and isinstance(args[0], list) else []
        facts.append(("file description", " ".join(x for x in lines if isinstance(x, str))))
    if m := re.search(rb"FILE_NAME\s*\(", head):
        args = _step_args(head, m.end())
        people = args[2] if len(args) > 2 and isinstance(args[2], list) else []
        facts += [("exported", _arg(args, 1, str)), ("author", " ".join(x for x in people if isinstance(x, str))),
                  ("exported from", _arg(args, 5, str))]
    if m := re.search(rb"FILE_SCHEMA\s*\(", head):
        args = _step_args(head, m.end())
        names = args[0] if args and isinstance(args[0], list) else []
        facts.append(("STEP schema", " ".join(x.split("{")[0].strip() for x in names if isinstance(x, str))))
    return [(k, v.strip()) for k, v in facts if v and v.strip()]


def _read_step(path: str, leaf: str) -> Optional[CadFile]:
    with open(path, "rb") as fh:
        if b"ISO-10303-21" not in fh.read(4096):
            return None
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            return _step_outline(buf, leaf)


def _step_outline(buf, leaf: str) -> CadFile:
    entities: Dict[bytes, Dict[int, list]] = {}
    count = solids = 0
    incomplete = False
    deadline = time.monotonic() + _STEP_TIME_BUDGET_SECONDS
    for m in _STEP_ENTITY_RE.finditer(buf):
        if m.group(2) in (b"MANIFOLD_SOLID_BREP", b"BREP_WITH_VOIDS"):
            solids += 1
            continue
        count += 1
        if count > _MAX_STEP_ENTITIES or time.monotonic() > deadline:
            incomplete = True
            break
        entities.setdefault(m.group(2), {})[int(m.group(1))] = _step_args(buf, m.end())

    def of(*types: bytes) -> Dict[int, list]:
        merged: Dict[int, list] = {}
        for t in types:
            merged.update(entities.get(t, {}))
        return merged

    products = of(b"PRODUCT")
    formations = of(b"PRODUCT_DEFINITION_FORMATION", b"PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE")
    definitions = of(b"PRODUCT_DEFINITION", b"PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS")

    def product_of(definition: Optional[int]) -> Tuple[str, str, str, str]:
        """(id, name, description, revision) of a product definition."""
        formation = formations.get(_arg(definitions.get(definition, []), 2, int), [])
        product = products.get(_arg(formation, 2, int), [])
        return (_arg(product, 0, str).strip(), _arg(product, 1, str).strip(),
                _arg(product, 2, str).strip(), _arg(formation, 0, str).strip())

    children: Dict[int, Counter] = {}
    used = set()
    for args in of(b"NEXT_ASSEMBLY_USAGE_OCCURRENCE").values():
        parent, child = _arg(args, 3, int), _arg(args, 4, int)
        if parent in definitions and child in definitions:
            children.setdefault(parent, Counter())[child] += 1
            used.add(child)
    tops = [d for d in definitions if d not in used]
    # A file can carry definitions no assembly uses; the top is the one that has parts.
    tops.sort(key=lambda d: d not in children)

    cad = CadFile(name=leaf, kind="assembly" if children else "part", format="STEP", facts=_step_header(buf),
                  incomplete=incomplete)
    if tops:
        number, name, description, revision = product_of(tops[0])
        cad.properties += [(k, v, "") for k, v in (
            ("Part Number", number), ("Name", name if name != number else ""),
            ("Description", description), ("Revision", revision)) if v and v.upper() != "NONE"]
    if solids:
        cad.facts.append(("solid bodies", str(solids)))

    # Attributes hang off a definition: PROPERTY_DEFINITION -> ..._REPRESENTATION
    # -> REPRESENTATION -> DESCRIPTIVE_REPRESENTATION_ITEM('name','value').
    attributes = of(b"PROPERTY_DEFINITION")
    representations = of(b"REPRESENTATION")
    items = of(b"DESCRIPTIVE_REPRESENTATION_ITEM")
    for args in of(b"PROPERTY_DEFINITION_REPRESENTATION").values():
        attribute = attributes.get(_arg(args, 0, int))
        owner = _arg(attribute or [], 2, int)
        if owner not in definitions:
            continue
        for item in _arg(representations.get(_arg(args, 1, int), []), 1, list) or []:
            label, value = (_arg(items.get(item, []), i, str).strip() for i in (0, 1))
            if not value:
                continue
            label = label or _arg(attribute, 1, str).strip() or _arg(attribute, 0, str).strip()
            owner_name = product_of(owner)[1] if owner != (tops[0] if tops else None) else ""
            kind = _arg(attribute, 0, str).strip().lower()
            if (kind == "material property" or label.lower() in ("material", "material name")) and len(cad.materials) < 1000:
                if (value, owner_name) not in cad.materials:
                    cad.materials.append((value, owner_name))
            elif len(cad.properties) < _MAX_PROPERTIES:
                cad.properties.append((label, value, owner_name))

    seen = set()
    queue: List[Tuple[int, str, int]] = [(top, "", 0) for top in tops if top in children]
    while queue:
        definition, parent, depth = queue.pop(0)
        if definition in seen or depth > _MAX_DEPTH:
            continue
        seen.add(definition)
        for child, quantity in children.get(definition, {}).items():
            if len(cad.components) >= _MAX_COMPONENTS:
                cad.components_truncated = True
                return cad
            number, name, _, _ = product_of(child)
            label = name or number or f"#{child}"
            cad.components.append(Component(name=label, quantity=quantity, parent=parent))
            if child in children:
                queue.append((child, label, depth + 1))
    return cad
