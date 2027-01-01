"""CAD files read like documents: SOLIDWORKS and STEP outlines, the picture and
3D model the UI shows, and the `cad_files` SQL relation over a folder of them.

The files are written in their real formats by tests/fixtures/cad_files.py;
nothing about the readers or the STEP converter is stubbed.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.data_sources.clients._cad_file import extract_cad_text, read_cad_file, solidworks_preview_from_bytes
from app.data_sources.clients import _cad_file, _step_model
from app.data_sources.clients._step_model import step_model
from app.data_sources.clients.network_dir_client import NetworkDirClient
from tests.fixtures.cad_files import (
    PNG, solidworks_assembly, solidworks_container, solidworks_part, step_box, step_file,
)
from tests.unit.test_network_dir_event_log_index import index_and_bind, statuses
from tests.unit.test_read_file_session_files import _mk_file, _run_grep, _run_read, _runtime_ctx

BRACKET = solidworks_part(
    {"PartNo": "BRK-100", "Description": "Mounting bracket", "Revision": "C", "Vendor": "Acme & Sons"},
    material="solidworks materials|6061 Alloy", dimensions={"D1@Sketch1": "<MOD-DIAM>12.5"},
)
PUMP = solidworks_assembly(
    {"PartNo": "PMP-1"},
    [("BRACKET", "Bracket.SLDPRT", 4), ("COVER", "Cover.SLDASM", 1, [("BOLT-M8", "Bolt.SLDPRT", 6)])],
)


def _outline(tmp_path, name, data, max_chars=100_000):
    path = tmp_path / name
    path.write_bytes(data)
    return extract_cad_text(str(path), name, max_chars)


def test_part_outline_names_the_part_its_material_and_its_dimensions(tmp_path):
    text = _outline(tmp_path, "Bracket.SLDPRT", BRACKET)
    assert "part number: BRK-100" in text
    assert "revision: C" in text
    assert "material: 6061 Alloy" in text
    assert 'property "Vendor" = "Acme & Sons"' in text
    assert "D1@Sketch1 = Ø12.5" in text


@pytest.mark.parametrize("bits", range(8))
def test_every_name_rotation_solidworks_uses_is_read(tmp_path, bits):
    data = solidworks_part({"PartNo": f"P-{bits}"}, bits=bits)
    assert f"part number: P-{bits}" in _outline(tmp_path, "a.sldprt", data)


def test_assembly_outline_counts_components_inside_each_parent(tmp_path):
    text = _outline(tmp_path, "Pump.SLDASM", PUMP)
    assert "(5 directly in this assembly" in text
    assert 'component "BRACKET" quantity = 4 (file "Bracket.SLDPRT")' in text
    assert 'component "BOLT-M8" quantity = 6 in "COVER"' in text


def test_step_outline_gives_names_and_structure(tmp_path):
    text = _outline(tmp_path, "gear.stp", step_file("GEARBOX", [("SHAFT", 1), ("BEARING", 2)], "Two stage"))
    assert "part number: GEARBOX" in text and "description: Two stage" in text
    assert 'component "BEARING" quantity = 2' in text


def test_an_assembly_that_contains_itself_still_ends(tmp_path):
    loop = (b'<t><swFile id="F0" swPath="a.SLDASM"/><swConfiguration swModelRef="M0" swMostRecentConfiguration="YES"/>'
            b'<swModel id="M0" swFileRef="F0"><swReference swModelRef="M0" swName="A"/></swModel></t>')
    path = tmp_path / "a.sldasm"
    path.write_bytes(solidworks_container({"swXmlContents/COMPINSTANCETREE": loop}))
    assert [c.quantity for c in read_cad_file(str(path)).components] == [1]


@pytest.mark.parametrize("name", ["x.sldprt", "x.sldasm", "x.slddrw", "x.step"])
@pytest.mark.parametrize("data", [b"", b"not a CAD file", BRACKET[:60], b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600],
                         ids=["empty", "text", "cut short", "broken OLE"])
def test_an_unreadable_file_says_so_instead_of_inventing_an_outline(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    out = NetworkDirClient(root_path=str(tmp_path)).read_file(name)
    assert "part number" not in str(getattr(out, "text", out))


def test_preview_picture_is_the_one_saved_in_the_file():
    assert solidworks_preview_from_bytes(BRACKET) == PNG
    assert solidworks_preview_from_bytes(solidworks_part({"A": "1"}, preview=None)) is None
    # A stream named like the picture but holding something else is not shown.
    assert solidworks_preview_from_bytes(solidworks_part({"A": "1"}, preview=b"<svg onload=x>")) is None


def test_step_solid_becomes_a_measured_3d_model():
    model = step_model(step_box(x=30, y=20, z=10))
    assert model.glb[:4] == b"glTF"
    assert model.size_mm == pytest.approx((30, 20, 10), abs=0.01)


@pytest.mark.parametrize("data", [b"ISO-10303-21;\ngarbage", step_file("NO-GEOMETRY")], ids=["corrupt", "no solids"])
def test_step_without_solids_has_no_3d_model(data):
    assert step_model(data) is None


# --- read_file ---------------------------------------------------------------


async def _read(tmp_path, name, data, supports_vision=True):
    share = tmp_path / "share"
    share.mkdir()
    (share / name).write_bytes(data)
    client = NetworkDirClient(root_path=str(share))
    kept = AsyncMock(side_effect=lambda ctx, **kw: f"kept:{kw['filename']}")
    with patch("app.ai.tools.implementations.read_file.resolve_file_client", new=AsyncMock(return_value=(client, None))), \
            patch("app.ai.tools.implementations.read_file.attach_drive_file_to_session", new=kept), \
            patch("app.ai.tools.implementations._file_tool_common.attach_drive_file_to_session", new=kept):
        return await _run_read(
            {"connection_id": "C1", "file_id": name}, _runtime_ctx([], supports_vision=supports_vision))


@pytest.mark.asyncio
@pytest.mark.parametrize("supports_vision", [True, False])
async def test_reading_a_part_returns_its_outline_and_shows_its_picture(tmp_path, supports_vision):
    payload = await _read(tmp_path, "Bracket.SLDPRT", BRACKET, supports_vision)
    out = payload["output"]
    assert "part number: BRK-100" in out["text"]
    assert out["preview"]["kind"] == "image"
    assert out["preview"]["image_file_ids"] == ["kept:Bracket.SLDPRT.png"]
    # The user always sees the picture; only a vision model is sent it.
    assert bool(payload["observation"].get("images")) is supports_vision


@pytest.mark.asyncio
async def test_reading_a_step_file_measures_it_and_offers_the_3d_view(tmp_path):
    out = (await _read(tmp_path, "box.step", step_box()))["output"]
    assert "30.0 x 20.0 x 10.0 mm" in out["text"]
    assert out["preview"]["kind"] == "model"
    assert out["preview"]["file_id"] == "kept:box.step"


@pytest.mark.asyncio
async def test_a_step_file_without_solids_still_reads_as_text(tmp_path):
    out = (await _read(tmp_path, "names.step", step_file("GEARBOX", [("SHAFT", 1)])))["output"]
    assert out["success"] is True and 'component "SHAFT"' in out["text"]
    assert out["preview"]["kind"] == "text"


@pytest.mark.asyncio
async def test_an_uploaded_cad_file_is_searchable(tmp_path):
    f = _mk_file(tmp_path, "Pump.SLDASM", PUMP, "application/octet-stream")
    hits = (await _run_grep({"file_ids": [f.id], "pattern": "component \"BOLT-M8\""}, _runtime_ctx([f])))["output"]
    assert hits["total_matches"] == 1


# --- cad_files SQL relation ---------------------------------------------------


@pytest.fixture
def share(tmp_path, monkeypatch):
    from app.services import storage

    monkeypatch.setattr(storage, "UPLOADS_ROOT", tmp_path / "cache")
    root = tmp_path / "share"
    (root / "parts").mkdir(parents=True)
    (root / "parts" / "Bracket.SLDPRT").write_bytes(BRACKET)
    (root / "Pump.SLDASM").write_bytes(PUMP)
    (root / "Rig.SLDASM").write_bytes(solidworks_assembly({"PartNo": "RIG-9"}, [("BRACKET", "Bracket.SLDPRT", 2)]))
    (root / "box.step").write_bytes(step_box())
    (root / "broken.SLDPRT").write_bytes(b"not a part")
    return root


WHERE_USED = ("SELECT f.part_number, c.quantity FROM cad_files f, UNNEST(f.components) AS u(c) "
              "WHERE c.file ILIKE 'bracket.sldprt' ORDER BY 1")


def _rows(client, sql):
    return list(client.execute_query(sql).itertuples(index=False, name=None))


def test_one_query_finds_every_assembly_that_uses_a_part(share):
    client = NetworkDirClient(root_path=str(share))
    index_and_bind(client)
    assert _rows(client, WHERE_USED) == [("PMP-1", 4), ("RIG-9", 2)]
    assert _rows(client, "SELECT file_id, material, properties::JSON->>'Vendor' FROM cad_files "
                         "WHERE part_number = 'BRK-100'") == [("parts/Bracket.SLDPRT", "6061 Alloy", "Acme & Sons")]
    # A file that could not be read is reported, not silently missing.
    assert statuses(client)["broken.SLDPRT"] == ("failed", "Not a readable CAD file")


def test_cad_files_stay_findable_by_content_next_to_their_sql_row(share):
    catalog = index_and_bind(NetworkDirClient(root_path=str(share)))
    assert "mounting" in catalog["parts/Bracket.SLDPRT"].metadata_json["network_dir"]["keywords"]


def test_a_changed_or_removed_file_changes_the_answer_after_the_next_index(share):
    client = NetworkDirClient(root_path=str(share))
    index_and_bind(client)
    assert len(_rows(client, WHERE_USED)) == 2
    (share / "Rig.SLDASM").unlink()
    (share / "Pump.SLDASM").write_bytes(solidworks_assembly({"PartNo": "PMP-1"}, [("BRACKET", "Bracket.SLDPRT", 7)]))
    # Before a re-index the changed file is withheld, never answered from its old row.
    assert _rows(client, WHERE_USED) == []
    index_and_bind(client)
    assert _rows(client, WHERE_USED) == [("PMP-1", 7)]


def test_a_small_file_cannot_inflate_into_a_huge_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(_cad_file, "_MAX_XML_NODES", 500)
    tree = b"<swFile>" + b"<a/>" * 5000 + b"</swFile>"
    text = _outline(tmp_path, "bomb.sldasm", solidworks_container({"swXmlContents/COMPINSTANCETREE": tree}))
    assert "INCOMPLETE" in text
    monkeypatch.setattr(_cad_file, "_MAX_XML_TAG", 1000)
    wide = b"<swFile " + b" ".join(b'a%d=""' % i for i in range(400)) + b"/>"
    assert "INCOMPLETE" in _outline(tmp_path, "wide.sldasm", solidworks_container({"swXmlContents/KeyWords": wide}))


def test_an_outline_cut_by_a_limit_says_so(tmp_path, monkeypatch):
    step = step_file("RIG", [("BOLT", 60)])
    assert "INCOMPLETE" not in _outline(tmp_path, "rig.step", step)
    assert "INCOMPLETE" not in _outline(tmp_path, "Pump.SLDASM", PUMP)
    monkeypatch.setattr(_cad_file, "_MAX_STEP_ENTITIES", 40)
    assert "INCOMPLETE" in _outline(tmp_path, "rig.step", step)
    monkeypatch.setattr(_cad_file, "_MAX_STREAM", 600)
    assert "INCOMPLETE" in _outline(tmp_path, "Pump.SLDASM", PUMP)


def test_a_conversion_that_ran_out_of_time_is_tried_again_later(monkeypatch):
    import subprocess

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("step", 1)

    data, run = step_box(x=11, y=12, z=13), subprocess.run
    _step_model.clear_cache()
    monkeypatch.setattr(_step_model.subprocess, "run", slow)
    assert step_model(data) is None
    monkeypatch.setattr(_step_model.subprocess, "run", run)
    assert step_model(data) is None, "not at once: the host may still be busy"
    monkeypatch.setattr(_step_model.time, "monotonic", lambda now=_step_model.time.monotonic: now() + 3600)
    assert step_model(data) is not None


@pytest.mark.asyncio
async def test_too_many_waiting_conversions_are_refused_and_a_ready_model_is_not(monkeypatch):
    ready = step_box(x=14, y=15, z=16)
    assert await _step_model.step_model_async(ready) is not None
    monkeypatch.setattr(_step_model, "_waiting", _step_model._MAX_WAITING)
    assert await _step_model.step_model_async(ready) is not None
    with pytest.raises(_step_model.StepModelBusy):
        await _step_model.step_model_async(step_box(x=17, y=15, z=16))
