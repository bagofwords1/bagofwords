"""BI app files (Qlik .qvf, Tableau .tds/.tdsx/.twb/.twbx) as readable text.

The contract: every file source that reads ``DOC_EXTS`` returns an outline of
the file's semantic model — load script, data model, measures, fields,
calculations, worksheets — written one definition per line so ``grep_files``
hits are self-contained. Damaged or hostile input yields "" instead of raising.

The QVF fixtures are synthesized here with the layout measured on real Qlik
Sense exports: a binary header, then zlib streams on block boundaries; the
app's definitions are NUL-terminated JSON documents in some of them, older
saves keep the script in a binary document block, the data model's names sit
in ``0x04``-tagged name lists, and ``qreload_meta`` lists every field with its
tables. Tableau fixtures are hand-written XML in the shape Tableau 2023 writes
(object model wrappers ``_.fcp.*...``, the physical layer written twice).
"""
from __future__ import annotations

import io
import json
import struct
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.data_sources.clients._document_text import (
    DOC_EXTS,
    RENDERED_GREP_EXTS,
    doc_text_is_usable,
    extract_document_text,
    extract_document_text_from_bytes,
)
from app.data_sources.clients._file_source_common import GlobScopeError
from app.data_sources.clients.base import Capability
from app.data_sources.clients.network_dir_client import NetworkDirClient
from app.data_sources.clients.qvd_client import QVDClient

BI_EXTS = {"qvf", "tds", "tdsx", "twb", "twbx"}


# ---------------------------------------------------------------- QVF builder


def _zblock(payload: bytes) -> bytes:
    """One zlib stream padded to a 32-byte boundary, as QVF blocks are."""
    z = zlib.compress(payload)
    return z + b"\0" * (-len(z) % 32)


def _json_block(doc: dict) -> bytes:
    return _zblock(json.dumps(doc).encode("utf-8") + b"\0")


def _name_list(names) -> bytes:
    body = b"".join(b"\x04" + bytes([len(n.encode())]) + n.encode() for n in names)
    return _zblock(b"\0\0\0\0" + struct.pack("<I", len(names)) + body)


def build_qvf(path: Path, blocks) -> Path:
    header = b"\xff\xff\x01\x00\xc1\x06" + b"\0" * 26
    filler = bytes(range(256)) * 4  # binary noise between blocks
    data = header
    for b in blocks:
        data += b + filler
    path.write_bytes(data)
    return path


SALES_SCRIPT = (
    "///$tab Main\r\nSET vPathQVD='lib://Data/';\r\n"
    "///$tab Orders\r\n[Orders]:\r\nLOAD OrderID,\r\n     CustomerID,\r\n"
    "     UnitPrice * Quantity AS NetRevenue\r\nFROM $(vPathQVD)Orders.qvd (qvd);\r\n"
    "Customers:\r\nLOAD CustomerID, CompanyName FROM [lib://Data/Customers.qvd] (qvd);\r\n"
)


def sales_app_blocks(script_in_json: bool = True):
    blocks = [
        _json_block({"qTitle": "Northwind Sales", "qSavedInProductVersion": "12.244.6",
                     "qLastReloadTime": "2024-03-01T10:00:00Z"}),
    ]
    if script_in_json:
        blocks.append(_json_block({"qScript": SALES_SCRIPT, "qBreakpointList": []}))
    else:
        # Older saves: binary document block with the script NUL-terminated.
        blocks.append(_zblock(b"\xce\xed\x17\0" + b"\0" * 40 + b"C:\\Apps\0\0"
                              + SALES_SCRIPT.encode() + b"\0" + b"\x11\0\0\0\x05Arial" * 20))
    blocks += [
        _json_block({"qInfo": {"qId": "m1", "qType": "measure"},
                     "qMeasure": {"qLabel": "Net Revenue $", "qDef": "Sum(NetRevenue)"},
                     "qMetaDef": {"title": "Net Revenue $", "description": "Revenue after discounts"}}),
        _json_block({"qInfo": {"qId": "d1", "qType": "dimension"},
                     "qDim": {"qGrouping": "N", "qFieldDefs": ["CompanyName"], "qFieldLabels": ["Customer"],
                              "title": "Customer"},
                     "qMetaDef": {"title": "Customer"}}),
        _json_block({"qId": "qvapp_variablelist", "qEntryList": [
            {"qIsScriptCreated": True, "qProperties": {"qName": "QvPath", "qDefinition": "C:\\Users\\someone"}},
            {"qIsScriptCreated": True, "qProperties": {"qName": "vPathQVD", "qDefinition": "lib://Data/"}},
            {"qProperties": {"qName": "vTargetMargin", "qDefinition": "0.25", "qComment": "Board target"}},
        ]}),
        _json_block({"qMetaData": {"qType": "sheet"}, "qRoot": {
            "qProperty": {"qInfo": {"qId": "s1", "qType": "sheet"}, "qMetaDef": {"title": "Revenue Overview"}},
            "qChildren": [{"qProperty": {
                "qInfo": {"qId": "c1", "qType": "barchart"}, "title": "Revenue by customer",
                "qHyperCubeDef": {"qDimensions": [{"qLibraryId": "d1", "qDef": {}}],
                                  "qMeasures": [{"qLibraryId": "m1", "qDef": {}},
                                                {"qDef": {"qDef": "Sum({<Year={2024}>} NetRevenue)"}}]},
            }, "qChildren": []}],
        }}),
        _name_list(["OrderID", "CustomerID", "NetRevenue", "CompanyName"]),
        _name_list(["Orders", "Customers"]),
        # A data symbol table: same block shape, values not names.
        _name_list(["ALFKI", "ANATR", "ANTON", "AROUT"]),
    ]
    return blocks


@pytest.fixture()
def sales_qvf(tmp_path: Path) -> Path:
    return build_qvf(tmp_path / "Northwind Sales.qvf", sales_app_blocks())


# ------------------------------------------------------------ Tableau builders


TDS_XML = """<?xml version='1.0' encoding='utf-8' ?>
<datasource formatted-name='federated.abc' inline='true' source-platform='win' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>
  <connection class='federated'>
    <named-connections>
      <named-connection caption='warehouse' name='postgres.1'>
        <connection authentication='username-password' class='postgres' dbname='sales' port='5432' server='db.internal' username='svc_tableau' password='hunter2' />
      </named-connection>
    </named-connections>
    <_.fcp.ObjectModelEncapsulateLegacy.false...relation join='left' type='join'>
      <clause type='join'>
        <expression op='='>
          <expression op='[orders].[customer_id]' />
          <expression op='[customers].[id]' />
        </expression>
      </clause>
      <relation connection='postgres.1' name='orders' table='[public].[orders]' type='table' />
      <relation connection='postgres.1' name='customers' table='[public].[customers]' type='table' />
    </_.fcp.ObjectModelEncapsulateLegacy.false...relation>
    <_.fcp.ObjectModelEncapsulateLegacy.true...relation join='left' type='join'>
      <clause type='join'>
        <expression op='='>
          <expression op='[orders].[customer_id]' />
          <expression op='[customers].[id]' />
        </expression>
      </clause>
      <relation connection='postgres.1' name='orders' table='[public].[orders]' type='table' />
      <relation connection='postgres.1' name='customers' table='[public].[customers]' type='table' />
    </_.fcp.ObjectModelEncapsulateLegacy.true...relation>
    <relation connection='postgres.1' name='Late Orders' type='text'>SELECT * FROM orders WHERE shipped_at &gt; promised_at</relation>
    <metadata-records>
      <metadata-record class='column'>
        <remote-name>revenue</remote-name><local-name>[revenue]</local-name>
        <parent-name>[orders]</parent-name><local-type>real</local-type>
      </metadata-record>
      <metadata-record class='column'>
        <remote-name>cost</remote-name><local-name>[cost]</local-name>
        <parent-name>[orders]</parent-name><local-type>real</local-type>
      </metadata-record>
    </metadata-records>
  </connection>
  <column caption='Revenue' datatype='real' name='[revenue]' role='measure' type='quantitative' aggregation='Sum'>
    <desc><formatted-text><run>Invoiced amount, tax excluded</run></formatted-text></desc>
  </column>
  <column caption='Profit' datatype='real' name='[Calculation_1111]' role='measure' type='quantitative'>
    <calculation class='tableau' formula='[revenue] - [cost]' />
  </column>
  <column caption='Profit Ratio' datatype='real' name='[Calculation_2222]' role='measure' type='quantitative'>
    <calculation class='tableau' formula='SUM([Calculation_1111]) / SUM([revenue])' />
  </column>
  <column datatype='integer' name='[Number of Records]' role='measure' type='quantitative'>
    <calculation class='tableau' formula='1' />
  </column>
  <drill-paths>
    <drill-path name='Geography'><field>[country]</field><field>[city]</field></drill-path>
  </drill-paths>
  <_.fcp.ObjectModelEncapsulateLegacy.true...object-graph>
    <objects>
      <object caption='orders' id='orders_A1'>
        <properties context=''><relation connection='postgres.1' name='orders' table='[public].[orders]' type='table' /></properties>
      </object>
      <object caption='targets' id='targets_B2'>
        <properties context=''><relation connection='postgres.1' name='targets' table='[public].[targets]' type='table' /></properties>
      </object>
    </objects>
    <relationships>
      <relationship>
        <expression op='='><expression op='[region]' /><expression op='[region (targets)]' /></expression>
        <first-end-point object-id='orders_A1' />
        <second-end-point object-id='targets_B2' />
      </relationship>
    </relationships>
  </_.fcp.ObjectModelEncapsulateLegacy.true...object-graph>
</datasource>
"""


def twb_xml() -> str:
    ds = TDS_XML.split("?>", 1)[1].strip()
    ds = ds.replace("<datasource formatted-name='federated.abc'",
                    "<datasource caption='Sales Mart' name='federated.abc'", 1)
    return f"""<?xml version='1.0' encoding='utf-8' ?>
<workbook source-build='2023.2.0 (20232.23.0611.2007)' version='18.1'>
  <datasources>
    <datasource hasconnection='false' inline='true' name='Parameters' version='18.1'>
      <column caption='Top N' datatype='integer' name='[Parameter 1]' param-domain-type='range' role='measure' type='quantitative' value='10'>
        <calculation class='tableau' formula='10' />
        <range granularity='1' max='50' min='1' />
      </column>
    </datasource>
    {ds}
  </datasources>
  <worksheets>
    <worksheet name='Profit by Region'>
      <table>
        <view>
          <datasources><datasource caption='Sales Mart' name='federated.abc' /></datasources>
          <filter class='categorical' column='[federated.abc].[none:region:nk]' />
        </view>
        <panes><pane><mark class='Bar' /><encodings><color column='[federated.abc].[sum:Calculation_2222:qk]' /></encodings></pane></panes>
        <rows>[federated.abc].[none:region:nk]</rows>
        <cols>[federated.abc].[sum:Calculation_1111:qk]</cols>
      </table>
    </worksheet>
  </worksheets>
  <dashboards>
    <dashboard name='Executive'>
      <zones><zone h='100000' id='1' type='layout-basic' w='100000'><zone id='2' name='Profit by Region' /></zone></zones>
    </dashboard>
  </dashboards>
</workbook>
"""


def _zip(path: Path, members: dict) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


# ======================================================================= QVF


class TestQvfOutline:
    def test_formats_are_document_formats(self):
        # Every source that reads DOC_EXTS (uploads, network_dir, object
        # stores, SharePoint, Drive) picks the BI formats up from here.
        assert BI_EXTS <= DOC_EXTS
        assert BI_EXTS <= RENDERED_GREP_EXTS

    def test_outline_carries_script_model_and_master_items(self, sales_qvf):
        text = extract_document_text(str(sales_qvf))
        lines = text.splitlines()
        # Load script, verbatim (line endings normalized).
        assert "[Orders]:" in lines
        assert any("UnitPrice * Quantity AS NetRevenue" in ln for ln in lines)
        # Sources the script reads, with $(var) expanded from the script.
        assert any(ln.startswith("script source: file lib://Data/Orders.qvd") for ln in lines)
        assert any(ln.startswith("script source: file lib://Data/Customers.qvd") for ln in lines)
        # One line per definition, each naming its object.
        assert 'measure "Net Revenue $" = Sum(NetRevenue)  -- Revenue after discounts' in lines
        assert any(ln.startswith('dimension "Customer" = CompanyName') for ln in lines)
        assert any(ln.startswith("variable vTargetMargin = 0.25") for ln in lines)
        # Charts name the master items they use and keep inline expressions.
        chart = next(ln for ln in lines if ln.startswith('sheet "Revenue Overview" > barchart'))
        assert "Customer" in chart and "Net Revenue $" in chart
        assert "Sum({<Year={2024}>} NetRevenue)" in chart
        assert doc_text_is_usable(text, "qvf")

    def test_data_model_names_come_from_name_lists_matched_to_the_script(self, sales_qvf):
        text = extract_document_text(str(sales_qvf))
        tables = next(ln for ln in text.splitlines() if ln.startswith("tables ("))
        fields = next(ln for ln in text.splitlines() if ln.startswith("fields ("))
        assert "Orders" in tables and "Customers" in tables
        assert "NetRevenue" in fields and "CompanyName" in fields
        # Field VALUES live in blocks of the same shape; never report them.
        assert "ALFKI" not in text

    def test_engine_system_variables_are_left_out(self, sales_qvf):
        # QvPath & co. carry the author's local paths and mean nothing.
        text = extract_document_text(str(sales_qvf))
        assert "QvPath" not in text and "someone" not in text

    def test_script_in_binary_document_block_is_found(self, tmp_path):
        qvf = build_qvf(tmp_path / "old.qvf", sales_app_blocks(script_in_json=False))
        text = extract_document_text(str(qvf))
        assert "[Orders]:" in text.splitlines()
        assert "Arial" not in text  # stops at the script's NUL terminator

    def test_reload_metadata_gives_fields_per_table_even_when_damaged(self, tmp_path):
        fields = [
            {"qname": "$Field", "qsrc_tables": [], "qis_system": True},
            {"qname": "Order ID", "qsrc_tables": ["Orders", "Invoices"], "qtags": ["$key"]},
            {"qname": "Amount", "qsrc_tables": ["Orders"], "qtags": ["$numeric"]},
            {"qname": "Invoice Amt", "qsrc_tables": ["Invoices"], "qtags": ["$numeric"]},
        ]
        doc = json.dumps({"qreload_meta": {"qcpu_time_spent_ms": 5}, "qfields": fields},
                         separators=(",", ":")).encode()
        # Break the document inside the last field: its tail is lost, as in
        # real exports whose metadata block is damaged part-way.
        cut = doc.index(b'{"qname":"Invoice Amt"') + 5
        damaged = doc[:cut] + b"22#2}ne2m2222_\x07"
        qvf = build_qvf(tmp_path / "meta.qvf", [
            _json_block({"qTitle": "Invoices"}),
            _zblock(damaged),
            _name_list(["Order ID", "Amount", "Invoice Amt"]),
        ])
        text = extract_document_text(str(qvf))
        lines = text.splitlines()
        assert 'table "Orders" fields: Order ID, Amount' in lines
        assert any(ln.startswith('table "Invoices" fields: Order ID') for ln in lines)
        assert "$Field" not in text
        # The field list block recovers what the damaged metadata lost …
        assert any(ln.startswith("other fields") and "Invoice Amt" in ln for ln in lines)
        # … and the outline says the model may be incomplete.
        assert any(ln.startswith("note:") for ln in lines)

    @pytest.mark.parametrize("payload", [
        b"",
        b"not a qlik app at all",
        b"\xff\xff\x01\x00" + bytes(range(256)) * 64,
        zlib.compress(b'{"qScript": "trunc')[:12],
    ])
    def test_unreadable_input_yields_empty_text(self, tmp_path, payload):
        f = tmp_path / "broken.qvf"
        f.write_bytes(payload)
        assert extract_document_text(str(f)) == ""

    def test_bytes_entry_point_matches_path_entry_point(self, sales_qvf):
        assert extract_document_text_from_bytes(sales_qvf.read_bytes(), "x/Northwind Sales.qvf") == \
            extract_document_text(str(sales_qvf))


# =================================================================== Tableau


class TestTableauOutline:
    def test_data_source_outline(self, tmp_path):
        f = tmp_path / "Sales Mart.tds"
        f.write_text(TDS_XML)
        text = extract_document_text(str(f))
        lines = text.splitlines()
        # Calculations read with captions, not Calculation_<id>.
        ratio = next(ln for ln in lines if ln.startswith('field "Profit Ratio"'))
        assert "SUM([Profit]) / SUM([Revenue])" in ratio
        assert "Calculation_1111" not in ratio
        assert any(ln.startswith('field "Revenue" [measure, real, default sum]')
                   and "Invoiced amount, tax excluded" in ln for ln in lines)
        assert any(ln.startswith("custom SQL \"Late Orders\"") and "shipped_at > promised_at" in ln for ln in lines)
        assert any(ln.startswith("join (left)") and "[orders].[customer_id] = [customers].[id]" in ln
                   for ln in lines)
        assert any(ln.startswith('relationship "orders" ↔ "targets"') for ln in lines)
        assert any(ln.startswith('hierarchy "Geography"') for ln in lines)
        assert any("class=postgres" in ln and "server=db.internal" in ln for ln in lines)
        # Tableau writes the physical layer twice; the outline once.
        assert sum(ln.startswith("join (left)") for ln in lines) == 1
        # Boilerplate fields are noise.
        assert "Number of Records" not in text

    def test_credentials_never_reach_the_outline(self, tmp_path):
        f = tmp_path / "creds.tds"
        f.write_text(TDS_XML)
        text = extract_document_text(str(f))
        assert "hunter2" not in text and "svc_tableau" not in text

    def test_workbook_outline_has_parameters_worksheets_and_dashboards(self, tmp_path):
        f = tmp_path / "Sales.twb"
        f.write_text(twb_xml())
        lines = extract_document_text(str(f)).splitlines()
        assert any(ln.startswith('parameter "Top N" = 10') and "max 50" in ln for ln in lines)
        assert 'worksheet "Profit by Region" cols: SUM(Profit)' in lines
        assert 'worksheet "Profit by Region" rows: region' in lines
        assert any(ln.startswith('worksheet "Profit by Region" encodings') and "SUM(Profit Ratio)" in ln
                   for ln in lines)
        assert 'dashboard "Executive" — sheets: Profit by Region' in lines
        assert any(ln.startswith('field "Profit Ratio"') and '(datasource "Sales Mart")' in ln for ln in lines)

    @pytest.mark.parametrize("ext,inner,xml", [
        ("twbx", "Sales.twb", None),
        ("tdsx", "Sales Mart.tds", TDS_XML),
    ])
    def test_packaged_files_outline_the_inner_document(self, tmp_path, ext, inner, xml):
        pkg = _zip(tmp_path / f"Sales.{ext}", {
            inner: xml or twb_xml(),
            "Data/Extracts/sales.hyper": b"\0" * 2048,
        })
        lines = extract_document_text(str(pkg)).splitlines()
        assert any(ln.startswith('field "Profit Ratio"') for ln in lines)
        extract = next(ln for ln in lines if ln.startswith("packaged: Data/Extracts/sales.hyper"))
        assert "extract" in extract

    @pytest.mark.parametrize("name,payload", [
        ("bad.twbx", b"PK\x03\x04 not really a zip"),
        ("empty.tdsx", None),
        ("notxml.twb", b"\x00\x01binary"),
        ("other-root.tds", b"<?xml version='1.0'?><html><body/></html>"),
    ])
    def test_unreadable_input_yields_empty_text(self, tmp_path, name, payload):
        f = tmp_path / name
        if payload is None:
            _zip(f, {"readme.txt": "no workbook here"})
        else:
            f.write_bytes(payload)
        assert extract_document_text(str(f)) == ""

    def test_entity_expansion_is_refused(self, tmp_path):
        bomb = (
            "<?xml version='1.0'?><!DOCTYPE d [<!ENTITY a 'aaaaaaaaaa'>"
            "<!ENTITY b '&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;'>]>"
            "<datasource><column caption='&b;' name='[x]' datatype='string' role='dimension'/></datasource>"
        )
        f = tmp_path / "bomb.tds"
        f.write_text(bomb)
        assert "aaaaaaaaaa" not in extract_document_text(str(f))


# ============================================================ file sources


class TestNetworkDirServesBiFiles:
    @pytest.fixture()
    def share(self, tmp_path: Path, sales_qvf) -> Path:
        root = tmp_path / "share"
        root.mkdir()
        (root / "apps").mkdir()
        (root / "apps" / sales_qvf.name).write_bytes(sales_qvf.read_bytes())
        (root / "Sales.twb").write_text(twb_xml())
        (root / "notes.txt").write_text("Sum(NetRevenue) is mentioned here too\n")
        return root

    def test_read_file_returns_the_outline(self, share):
        c = NetworkDirClient(root_path=str(share))
        text = c.read_file("apps/Northwind Sales.qvf")
        assert isinstance(text, str)
        assert 'measure "Net Revenue $" = Sum(NetRevenue)' in text

    def test_grep_hits_definition_lines_in_rendered_text(self, share):
        c = NetworkDirClient(root_path=str(share))
        r = c.grep_files(r"Sum\(NetRevenue\)")
        by_file = {}
        for m in r["matches"]:
            by_file.setdefault(m["file_id"], []).append(m["line"])
        assert any(ln.startswith('measure "Net Revenue $"') for ln in by_file["apps/Northwind Sales.qvf"])
        assert "notes.txt" in by_file
        r2 = c.grep_files("Profit Ratio", is_regex=False, name_pattern="*.twb")
        assert r2["matches"] and all(m["file_id"] == "Sales.twb" for m in r2["matches"])
        assert not r2["skipped_files"]

    def test_search_matches_outline_content(self, share):
        c = NetworkDirClient(root_path=str(share))
        ids = {e["id"] for e in c.search_files("Revenue Overview")}
        assert ids == {"apps/Northwind Sales.qvf"}


class TestSessionGrep:
    @pytest.mark.asyncio
    async def test_uploaded_bi_files_grep_as_text(self, sales_qvf, tmp_path):
        from app.ai.tools.implementations.grep_files import GrepFilesTool

        twb = tmp_path / "upload_Sales.twb"
        twb.write_text(twb_xml())
        report = SimpleNamespace(id="r1", files=[
            SimpleNamespace(id="f1", filename="Northwind Sales.qvf", path=str(sales_qvf), organization_id=None),
            SimpleNamespace(id="f2", filename="Sales.twb", path=str(twb), organization_id=None),
        ])
        events = [e async for e in GrepFilesTool().run_stream(
            {"pattern": "Net Revenue \\$|Profit Ratio"}, {"report": report},
        )]
        out = events[-1].payload["output"]
        assert out["success"] is True
        hit_ids = {m["file_id"] for m in out["matches"]}
        assert hit_ids == {"f1", "f2"}
        assert any(m["line"].startswith('measure "Net Revenue $"') for m in out["matches"])


# ============================================================== QVD connector


class TestQvdConnectorServesApps:
    @pytest.fixture()
    def qlik_dir(self, tmp_path: Path, sales_qvf) -> Path:
        d = tmp_path / "qlik"
        (d / "apps").mkdir(parents=True)
        (d / "apps" / "Northwind Sales.qvf").write_bytes(sales_qvf.read_bytes())
        (d / "Orders.qvd").write_bytes(b"<QvdTableHeader></QvdTableHeader>\r\n\0")
        return d

    def test_file_tools_only_when_paths_can_match_apps(self, qlik_dir):
        only_qvd = f"{qlik_dir}/*.qvd"
        with_apps = f"{qlik_dir}/*.qvd\n{qlik_dir}/apps/*.qvf"
        assert QVDClient.capabilities_for_config({"file_paths": only_qvd}) == {Capability.QUERY}
        assert QVDClient(file_paths=only_qvd).capabilities == {Capability.QUERY}
        for caps in (QVDClient.capabilities_for_config(json.dumps({"file_paths": with_apps})),
                     QVDClient(file_paths=with_apps).capabilities):
            assert {Capability.QUERY, Capability.READ_FILE, Capability.GREP_FILES,
                    Capability.LIST_FILES} <= caps

    def test_connection_test_passes_on_apps_alone_and_names_them(self, qlik_dir):
        import asyncio
        from app.services.connection_service import ConnectionService

        apps_only = QVDClient(file_paths=f"{qlik_dir}/apps/*.qvf")
        status = apps_only.test_connection()
        assert status["success"] and status["details"]["apps_found"] == 1
        assert status["notes"] and "1 Qlik app (.qvf)" in status["notes"][0]
        # No QVD tables, but the apps are readable files: schema validation passes.
        schema = asyncio.run(ConnectionService()._avalidate_schema_access(apps_only))
        assert schema == {"success": True, "table_count": 0}
        # The service's "Found N tables" message keeps the note.
        from app.services.connection_service import status_notes
        assert status_notes(status).startswith(" Also found 1 Qlik app (.qvf)")
        assert status_notes({"success": True}) == ""

    def test_lists_reads_and_greps_apps_but_not_qvds(self, qlik_dir):
        c = QVDClient(file_paths=f"{qlik_dir}/**/*")
        files = c.list_files()
        assert [f["name"] for f in files] == ["Northwind Sales.qvf"]
        fid = files[0]["id"]
        assert 'measure "Net Revenue $" = Sum(NetRevenue)' in c.read_file(fid)
        # A bare file name naming one app resolves too.
        assert c.read_file("Northwind Sales.qvf") == c.read_file(fid)
        hits = c.grep_files("Net Revenue", is_regex=False)
        assert hits["matches"] and {m["file_id"] for m in hits["matches"]} == {fid}
        assert [e["name"] for e in c.search_files("Revenue Overview")] == ["Northwind Sales.qvf"]

    @pytest.mark.parametrize("target", ["Orders.qvd", "../outside.qvf", "/etc/passwd"])
    def test_reads_outside_the_configured_apps_are_refused(self, qlik_dir, tmp_path, target):
        (tmp_path / "outside.qvf").write_bytes(b"x")
        c = QVDClient(file_paths=f"{qlik_dir}/**/*")
        fid = str(qlik_dir / target) if target == "Orders.qvd" else target
        with pytest.raises(GlobScopeError):
            c.read_file(fid)
        r = c.grep_files("x", file_ids=[fid])
        assert r["skipped_files"] == [{"file_id": fid, "reason": "access_denied"}]

    def test_connection_test_counts_apps_without_reading_them(self, tmp_path, sales_qvf):
        d = tmp_path / "apps_only"
        d.mkdir()
        (d / "a.qvf").write_bytes(sales_qvf.read_bytes())
        result = QVDClient(file_paths=f"{d}/*.qvf").test_connection()
        assert result["success"] is True
        assert result["details"]["apps_found"] == 1


# ============================================================ upload preview


class TestUploadPreview:
    @pytest.mark.parametrize("make", ["qvf", "twbx"])
    def test_preview_summarizes_the_model_for_the_files_index(self, tmp_path, sales_qvf, make, monkeypatch):
        from app.services import file_preview
        from app.services import storage

        monkeypatch.setattr(storage, "ensure_local", lambda *a, **k: True)
        if make == "qvf":
            path, name = sales_qvf, "Northwind Sales.qvf"
        else:
            path = _zip(tmp_path / "Sales.twbx", {"Sales.twb": twb_xml()})
            name = "Sales.twbx"
        f = SimpleNamespace(path=str(path), filename=name, content_type="application/octet-stream")
        preview = file_preview.generate_file_preview(f)
        assert preview["type"] == "bi_model" and preview["readable"] is True
        counts = preview["counts"]
        if make == "qvf":
            assert counts["measures"] == 1 and counts["sheets"] == 1 and preview["has_load_script"]
        else:
            assert counts["worksheets"] == 1 and counts["dashboards"] == 1 and counts["fields"] >= 3
        line = file_preview.render_file_index_line(preview, str(path))
        assert name in line and "read_file" in line

    def test_unreadable_file_preview_says_so(self, tmp_path, monkeypatch):
        from app.services import file_preview
        from app.services import storage

        monkeypatch.setattr(storage, "ensure_local", lambda *a, **k: True)
        f = tmp_path / "bad.twbx"
        f.write_bytes(b"garbage")
        preview = file_preview.generate_file_preview(
            SimpleNamespace(path=str(f), filename="bad.twbx", content_type="application/octet-stream"))
        assert preview["type"] == "bi_model" and preview["readable"] is False


def test_outline_names_an_upload_by_its_original_filename_not_its_storage_key(tmp_path):
    # Chat uploads are stored as "<uuid4>_<name>"; an app without a qTitle and
    # a packaged workbook are both titled from the file name.
    from app.data_sources.clients._bi_file_text import extract_bi_text

    key = "e1deb17b-93cd-4dcc-a69c-8950cf490301_"
    twbx = _zip(tmp_path / f"{key}Sales.twbx", {"Sales.twb": twb_xml()})
    text = extract_bi_text(str(twbx), "twbx", 20000)
    assert text.startswith("# Tableau workbook: Sales.twbx → Sales.twb"), text.splitlines()[0]
    assert key not in text


class TestQvdAppsReachThePlanner:
    """A QVD connection whose paths match Qlik apps must tell the planner the
    apps exist (and how to read them) next to its QVD tables — and must not
    vanish when it has no active table."""

    @staticmethod
    def _conn(paths):
        return SimpleNamespace(id="conn-qvd", name="Qlik", type="qvd", auth_policy="system_only",
                               allowed_user_auth_modes=None, config={"file_paths": paths})

    def _scopes(self, paths, tables):
        from app.ai.context.builders.schema_context_builder import SchemaContextBuilder

        builder = SchemaContextBuilder.__new__(SchemaContextBuilder)
        return builder._build_file_scopes(SimpleNamespace(connections=[self._conn(paths)]), tables)

    def test_app_paths_add_a_scope_and_keep_the_tables(self):
        tables = [SimpleNamespace(name="Orders", connection_id="conn-qvd", metadata_json={})]
        scopes, remaining = self._scopes("/data/*.qvd\n/data/apps/*.qvf", tables)
        assert [t.name for t in remaining] == ["Orders"], "QVD tables stay in the schema"
        assert [(s.type, s.connection_id, s.globs) for s in scopes] == [("qvd", "conn-qvd", ["/data/apps/*.qvf"])]

    def test_qvd_only_paths_add_nothing(self):
        scopes, remaining = self._scopes("/data/*.qvd", [])
        assert scopes == [] and remaining == []

    def test_the_agent_renders_with_apps_alone_and_says_how_to_read_them(self):
        from app.ai.context.sections.tables_schema_section import TablesSchemaContext
        from app.schemas.data_source_schema import DataSourceSummarySchema

        scopes, _ = self._scopes("/data/apps/*.qvf", [])
        ds = TablesSchemaContext.DataSource(
            info=DataSourceSummarySchema(id="ds-qlik", name="Qlik apps", type="qvd"),
            tables=[], file_scopes=scopes,
        )
        out = TablesSchemaContext(data_sources=[ds]).render("full")
        block = out[out.index('type="qvd"'):]
        block = block[: block.index("</connection>")]
        assert 'id="conn-qvd"' in block and "/data/apps/*.qvf" in block
        for tool in ("list_files", "read_file", "grep_files"):
            assert tool in block
        assert "<index " not in block


def test_qvd_app_listing_is_live_not_the_table_catalog():
    # list_files serves a cached catalog unless the client lists cheaply; the
    # QVD catalog holds tables, so the apps must be listed live.
    assert QVDClient.cheap_live_listing is True


def test_a_long_load_script_does_not_push_the_master_items_out_of_a_read(tmp_path):
    # read_file returns the first max_chars of the outline: definitions first,
    # the (possibly huge) script last, its sources summarized up top.
    from app.data_sources.clients._bi_file_text import extract_bi_text

    qvf = build_qvf(tmp_path / "Big.qvf", sales_app_blocks())
    text = extract_bi_text(str(qvf), "qvf", 0)
    order = [text.index(h) for h in ("## Script sources", "## Master measures", "## Sheets", "## Load script")]
    assert order == sorted(order), order
