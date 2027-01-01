"""SOLIDWORKS PDM connector contract against the in-process mock (tools/solidworks_pdm).

The mock is the remote boundary: a real HTTP server speaking the documented PDM Professional Web API
shapes, with per-user folder permissions and bearer tokens. Everything on our side runs for real.
"""
import importlib.util
import json
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pydantic
import pytest

from app.data_sources.clients import solidworks_pdm_client as pdm
from app.data_sources.clients._file_source_common import DocumentText, FileTooLargeError
from app.data_sources.clients.base import Capability, SearchStopped
from app.schemas.data_source_registry import REGISTRY, resolve_client_class
from app.schemas.data_sources.configs import SolidworksPdmConfig, SolidworksPdmCredentials
from tests.unit.test_confluence_dc_client import _clear_proxy_env, _self_signed_cert

_MOCK_PATH = Path(__file__).resolve().parents[3] / "tools" / "solidworks_pdm" / "mock_solidworks_pdm_server.py"


def _load_mock():
    if "solidworks_pdm_mock" in sys.modules:
        return sys.modules["solidworks_pdm_mock"]
    spec = importlib.util.spec_from_file_location("solidworks_pdm_mock", _MOCK_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["solidworks_pdm_mock"] = module
    spec.loader.exec_module(module)
    return module


def _serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


@pytest.fixture(scope="session")
def pdm_server():
    mock = _load_mock()
    server = mock.make_server(0)
    port = _serve(server)
    yield {"mock": mock, "base_url": f"http://127.0.0.1:{port}"}
    server.shutdown()
    server.server_close()


@pytest.fixture
def vault(pdm_server):
    pdm_server["mock"].reset()
    pdm.clear_cache()
    yield pdm_server
    assert pdm_server["mock"].WRITES == [], "the connector only reads"
    pdm.clear_cache()
    pdm_server["mock"].reset()


def client(pdm_conf, user="jdoe", **kw):
    kw.setdefault("base_url", pdm_conf["base_url"])
    kw.setdefault("allow_http", True)
    kw.setdefault("vault", "Engineering")
    kw.setdefault("username", user)
    kw.setdefault("password", pdm_conf["mock"].USERS[user]["password"])
    return pdm.SolidworksPdmClient(**kw)


def q(c, **spec):
    return c.execute_query(json.dumps(spec))


def calls(vault, ending):
    return [e for e in vault["mock"].REQUEST_LOG if e[2].endswith(ending)]


# ------------------------------------------------------------------ registry and config
def test_registry_entry_resolves_for_shared_and_member_logins():
    entry = REGISTRY["solidworks_pdm"]
    assert resolve_client_class("solidworks_pdm") is pdm.SolidworksPdmClient
    assert entry.credentials_auth.by_auth["userpass"].scopes == ["system", "user"]
    assert entry.config_schema(base_url="https://p.example.com", vault="V").verify_ssl is True


@pytest.mark.parametrize("vault_name", ["", "  ", "../x", "a/b", "a?b", "a\\b", ".."])
def test_a_vault_name_that_could_change_the_path_is_refused(vault_name):
    with pytest.raises(pydantic.ValidationError):
        SolidworksPdmConfig(base_url="https://p.example.com", vault=vault_name)
    with pytest.raises(pdm.SolidworksPdmError):
        pdm.SolidworksPdmClient(base_url="https://p.example.com", vault=vault_name, username="u", password="p")


def test_a_rejected_credential_is_not_echoed():
    with pytest.raises(pydantic.ValidationError) as err:
        SolidworksPdmCredentials(username="", password="s3cret-value")
    assert "s3cret-value" not in str(err.value)


@pytest.mark.parametrize("url", ["", "pdm.example.com", "ftp://p", "https://u:p@pdm.example.com", "https://p/?a=1",
                                 "https://p/#x", "http://pdm.example.com", "https://p/../x"])
def test_urls_that_cannot_work_are_refused(url):
    with pytest.raises(pdm.SolidworksPdmError):
        pdm.SolidworksPdmClient(base_url=url, vault="V", username="u", password="p")


def test_the_url_may_be_pasted_with_its_api_path(vault):
    assert client(vault, base_url=vault["base_url"] + "/api/").test_connection()["success"] is True


# ------------------------------------------------------------------ sign-in
def test_connection_names_the_vault_and_identity(vault):
    out = client(vault).test_connection()
    assert out["success"] is True, out
    assert out["details"]["identity"] == "jdoe" and out["details"]["server_version"] == "33.2.0"


@pytest.mark.parametrize("empty_token", [False, True], ids=["http-401", "empty-token"])
def test_a_wrong_password_is_a_refused_login_without_the_secret(vault, empty_token):
    vault["mock"].STATE["empty_token"] = empty_token
    out = client(vault, password="wrong-pw-91x").test_connection()
    assert out["success"] is False and out["login_refused"] == "rejected"
    assert "wrong-pw-91x" not in json.dumps(out) and vault["base_url"] not in json.dumps(out)


def test_a_wrong_vault_or_address_is_not_called_a_wrong_password(vault):
    for kw in ({"vault": "Nope"}, {"base_url": vault["base_url"] + "/site"}, {"base_url": "http://127.0.0.1:9"}):
        out = client(vault, **kw).test_connection()
        assert out["success"] is False and "login_refused" not in out, out


def test_a_server_before_2024_says_search_is_missing(vault):
    vault["mock"].STATE["search"] = False
    out = client(vault).test_connection()
    assert out["success"] is False and out["reachable"] is True and "2024" in out["message"]


def test_one_identity_signs_in_once_and_again_when_the_session_ends(vault):
    q(client(vault), table="workflow_states")
    q(client(vault), table="files")
    assert len(calls(vault, "authenticate")) == 1
    vault["mock"].forget_sessions()
    many = ["/Designs/Frame/BR-100.sldprt", "PL-200.sldprt", "M8x20.sldprt",
            "SUB-010.sldasm", "FRAME-001.sldasm"]
    assert q(client(vault), table="card_variables", file=many)["file_name"].nunique() == 5
    assert len(calls(vault, "authenticate")) == 2, "parallel calls with the ended session renew it once"
    q(client(vault, "admin"), table="workflow_states")
    assert len(calls(vault, "authenticate")) == 3, "another identity gets its own session"


def test_every_request_is_a_known_read():
    assert {op for op, (method, _) in pdm.OPS.items() if method != "GET"} == {
        "login", "search", "search_variables", "files_info", "info_from_path"}


# ------------------------------------------------------------------ files table
def test_files_by_name_folder_state_and_extension(vault):
    c = client(vault)
    df = q(c, table="files", filter={"name": "*BR-100*"})
    assert sorted(df["path"]) == ["/Archive/BR-100.sldprt", "/Designs/Frame/BR-100.sldprt", "/Projects/Atlas/BR-100.sldprt"]
    df = q(c, table="files", filter={"extension": ".SLDPRT", "state": "released"}, folder="/designs")
    assert df["name"].tolist() == ["BR-100.sldprt"]
    df = q(c, table="files", filter={"modified_at": {"gte": "2026-06-01"}}, columns=["name", "checked_out_by"])
    assert df.values.tolist() == [["PL-200.sldprt", "Jane Doe"]]
    assert q(c, table="files", folder="/Designs", subfolders=False).empty


def test_card_values_are_searched_in_the_vault_and_added_as_columns(vault):
    df = q(client(vault), table="files", card={"material": "*steel*"}, card_columns=["Part Number", "Material"])
    assert dict(zip(df["Part Number"], df["Material"])) == {"PL-200": "S355 Steel", "HW-008": "Steel 8.8"}
    either = q(client(vault), table="files", card={"Part Number": "PL-200", "Material": "6061*"}, card_match="any")
    assert set(either["name"]) == {"PL-200.sldprt", "BR-100.sldprt"}
    narrowed = q(client(vault), table="files", filter={"Weight": {"lt": 1}}, card_columns=["Weight"])
    assert set(narrowed["name"]) == {"BR-100.sldprt"}, "numbers in card text compare as numbers"


def test_permissions_are_the_vault_users_own(vault):
    assert q(client(vault), table="files", filter={"name": "X-1*"}).empty
    assert q(client(vault, "admin"), table="files", filter={"name": "X-1*"})["path"].tolist() == ["/Designs/Secret/X-1.sldprt"]
    hidden = q(client(vault, "admin"), table="files", filter={"name": "X-1*"})["file_id"][0]
    with pytest.raises(pdm.SolidworksPdmError):
        client(vault).read_raw_bytes(hidden)


def test_a_cut_off_result_says_how_many_matched(vault):
    df = q(client(vault), table="files", limit=2)
    assert len(df) == 2 and "rows matched; only the first 2" in df.attrs["bow_notice"]
    assert "bow_notice" not in q(client(vault), table="workflow_states").attrs


def test_local_view_paths_read_the_same_as_vault_paths(vault):
    vault["mock"].STATE["path_style"] = "local"
    df = q(client(vault), table="files", folder="C:\\Vaults\\Engineering\\Designs\\Frame", filter={"name": "PL*"})
    assert df["path"].tolist() == ["/Designs/Frame/PL-200.sldprt"]


@pytest.mark.parametrize("spec", [
    {"table": "nope"}, {"table": "files", "where": "x"}, {"table": "files", "filter": {"nope": 1}},
    {"table": "files", "filter": {"size": {"between": 1}}}, {"table": "files", "limit": 0}, {"table": "bom"},
    {"table": "files", "card": "Material"}, {"table": "bom", "file": "FRAME-001.sldasm", "depth": -1},
    {"table": "bom", "file": "FRAME-001.sldasm", "layout": "Nope"},
    {"table": "bom", "file": "FRAME-001.sldasm", "configuration": "Nope"},
    {"table": "history", "file": "no-such.sldprt"}, {"table": "history", "file": "/Designs/no-such.sldprt"},
    {"table": "history", "file": "99999"}, "not json {"])
def test_a_query_that_cannot_be_answered_as_written_is_an_error(vault, spec):
    with pytest.raises(pdm.SolidworksPdmError):
        client(vault).execute_query(spec if isinstance(spec, str) else json.dumps(spec))


# ------------------------------------------------------------------ one file
def test_a_name_in_several_folders_is_asked_back_with_the_choices(vault):
    with pytest.raises(pdm.SolidworksPdmError, match="/Archive/BR-100.sldprt"):
        q(client(vault), table="history", file="BR-100")


def test_card_variables_per_configuration(vault):
    df = q(client(vault), table="card_variables", file="/Designs/Frame/BR-100.sldprt", filter={"variable": "Part Number"})
    assert dict(zip(df["configuration"], df["value"])) == {"@": "BR-100", "Long": "BR-100-L"}


@pytest.mark.parametrize("shape", ["cells", "positional"])
def test_bom_levels_and_quantities(vault, shape):
    vault["mock"].STATE["bom_shape"] = shape
    df = q(client(vault), table="bom", file="FRAME-001.sldasm")
    lines = [(r.level, r.parent_name, r.file_name, r.quantity, r.total_quantity) for r in df.itertuples()]
    assert lines == [(1, "FRAME-001.sldasm", "SUB-010.sldasm", 2, 2), (2, "SUB-010.sldasm", "BR-100.sldprt", 2, 4),
                     (2, "SUB-010.sldasm", "M8x20.sldprt", 3, 6), (1, "FRAME-001.sldasm", "PL-200.sldprt", 1, 1),
                     (1, "FRAME-001.sldasm", "M8x20.sldprt", 4, 4)]
    assert df["Part Number"].tolist()[0] == "SUB-010" and set(df["source"]) == {"bom"}
    assert q(client(vault), table="bom", file="FRAME-001.sldasm", depth=1)["level"].tolist() == [1, 1, 1]


@pytest.mark.parametrize("state", [{"bom_layouts": False}, {"bom_shape": "opaque"}], ids=["no-layout", "unknown-line-shape"])
def test_without_a_readable_layout_the_references_answer_and_say_so(vault, state):
    vault["mock"].STATE.update(state)
    df = q(client(vault), table="bom", file="FRAME-001.sldasm")
    assert len(df) == 5 and df["quantity"].isna().all() and set(df["source"]) == {"references"}
    assert "no quantities" in df.attrs["bow_notice"]


def test_a_named_bom_is_read_by_its_name(vault):
    df = q(client(vault), table="bom", file="FRAME-001.sldasm", layout="paint shop")
    assert df["file_name"].tolist() == ["FRAME BOM A", "Paint RAL 7016"] and df["quantity"].tolist() == [1, 0.5]


def test_a_named_bom_does_not_pretend_to_apply_a_depth(vault):
    with pytest.raises(pdm.SolidworksPdmError, match="leave out depth and configuration"):
        q(client(vault), table="bom", file="FRAME-001.sldasm", layout="paint shop", depth=1)


@pytest.mark.parametrize("text, number", [
    ("4", 4), ("4 pcs", 4), ("2.5 m", 2.5), ("0,5", 0.5), (".5", 0.5), ("0.500", 0.5), ("0,250", 0.25), ("12.75", 12.75),
    ("1 250", 1250), ("1 250,5", 1250.5), ("1'250.5", 1250.5), ("1,234.5", 1234.5), ("1.234,5", 1234.5), ("1,234,567", 1234567),
    # A thousand in one number format, one in another.
    ("1,000", None), ("1.250", None), ("12,500", None),
    ("", None), (None, None), ("as needed", None), ("2 x 3", None), ("1,2,3", None), ("1.2.3,4", None),
])
def test_a_quantity_is_read_exactly_or_not_at_all(text, number):
    assert pdm._quantity(text) == number


def test_an_uncertain_bom_quantity_is_left_empty_and_said_so(vault, monkeypatch):
    data = vault["mock"].VAULT_DATA
    frame = next(i for i, f in data.files.items() if f["name"] == "FRAME-001.sldasm")
    lines = list(data.bom[frame])
    monkeypatch.setitem(data.bom, frame, [(lines[0][0], "1,000"), *lines[1:]])
    df = q(client(vault), table="bom", file="FRAME-001.sldasm")
    top, below = df.iloc[0], df.iloc[1]
    assert pd.isna(top["quantity"]) and top["Qty"] == "1,000"
    assert pd.isna(below["total_quantity"]) and below["quantity"] == 2
    assert "1 quantities could not be read" in df.attrs["bow_notice"]


def test_a_number_that_names_one_file_and_is_the_id_of_another_is_asked_back(vault, monkeypatch):
    data = vault["mock"].VAULT_DATA
    ids = list(data.files)
    monkeypatch.setitem(data.files, ids[2], {**data.files[ids[2]], "name": f"{ids[1]}.sldprt"})
    c = client(vault)
    with pytest.raises(pdm.SolidworksPdmError, match="Several files"):
        q(c, table="card_variables", file=str(ids[1]))
    monkeypatch.setitem(data.files, ids[2], {**data.files[ids[2]], "name": "424242.sldprt"})
    assert set(q(c, table="card_variables", file="424242")["file_name"]) == {"424242.sldprt"}, "no file has that id"
    assert set(q(c, table="card_variables", file=str(ids[1]))["file_name"]) == {data.files[ids[1]]["name"]}


def test_card_columns_are_read_for_the_files_a_check_out_filter_keeps(vault):
    everything = q(client(vault), table="files")
    owner = everything["checked_out_by"].dropna().iloc[0]
    df = q(client(vault), table="files", filter={"checked_out_by": owner}, card_columns=["Part Number"], limit=1)
    assert df["Part Number"].tolist() == ["PL-200"]


def test_where_used_directly_and_through_every_level(vault):
    c = client(vault)
    assert q(c, table="where_used", file="/Designs/Frame/BR-100.sldprt")["used_by"].tolist() == ["SUB-010.sldasm"]
    df = q(c, table="where_used", file="/Designs/Frame/BR-100.sldprt", levels="all")
    assert list(zip(df["level"], df["used_by"])) == [(1, "SUB-010.sldasm"), (2, "FRAME-001.sldasm"), (3, "FRAME-001.slddrw")]


def test_history_versions_and_state_changes(vault):
    c, file = client(vault), "/Designs/Frame/BR-100.sldprt"
    history = q(c, table="history", file=file)
    assert history["type"].tolist() == ["version", "version", "transition", "revision"]
    assert q(c, table="history", file=file, filter={"type": "version", "version": 3})["comment"].tolist() == ["Hole moved 2 mm"]
    released = q(c, table="state_changes", file=file)
    assert released[["from_state", "to_state", "user"]].values.tolist() == [["In Review", "Released", "admin"]]
    assert isinstance(released["date"].dtype, pd.DatetimeTZDtype)
    assert q(c, table="versions", file=file, filter={"kind": "revision"})["revision"].tolist() == ["B"]


# ------------------------------------------------------------------ files
def test_a_part_reads_as_text_with_its_bytes(vault):
    out = client(vault).read_file("PL-200.sldprt")
    assert isinstance(out, DocumentText) and "PL-200" in out and out.raw.startswith(b"\x00")


@pytest.mark.parametrize("mode", ["redirect", "json", "direct"])
def test_downloads_follow_the_api_redirect_with_the_token(vault, mode):
    vault["mock"].STATE["download"] = mode
    data, name, _ = client(vault).read_raw_bytes("FRAME-001 spec.txt")
    assert name == "FRAME-001 spec.txt" and b"24 Nm" in data
    if mode != "direct":
        assert vault["mock"].DOWNLOAD_AUTH[-1].startswith("Bearer ")


def test_a_download_on_another_server_never_gets_the_token(vault):
    other = vault["mock"].make_server(0)
    port = _serve(other)
    try:
        vault["mock"].STATE.update(download="other_host", download_host=f"http://127.0.0.1:{port}")
        data, _, _ = client(vault).read_raw_bytes("FRAME-001 spec.txt")
        assert b"24 Nm" in data and vault["mock"].DOWNLOAD_AUTH == [None]
    finally:
        other.shutdown()
        other.server_close()


def test_a_login_page_instead_of_the_file_is_an_error(vault):
    vault["mock"].STATE["download"] = "html"
    with pytest.raises(pdm.SolidworksPdmError, match="did not return the file"):
        client(vault).read_raw_bytes("PL-200.sldprt")


def test_a_file_over_the_limit_is_not_downloaded(vault):
    with pytest.raises(FileTooLargeError):
        client(vault).read_raw_bytes("PL-200.sldprt", max_bytes=10)
    assert not calls(vault, "/download")


def test_an_older_version_of_a_file_is_read_by_its_id(vault):
    c = client(vault)
    file_id = q(c, table="files", filter={"name": "PL-200*"})["file_id"][0]
    c.read_raw_bytes(file_id + "v1")
    assert "/1/download" in calls(vault, "/download")[-1][2]


def test_folders_list_and_walk(vault):
    c = client(vault)
    root = c.list_files()
    assert [f["name"] for f in root] == ["Archive", "Designs", "Library", "Projects"] and all(f["is_folder"] for f in root)
    by_path = c.list_files("/Designs/Frame")
    designs = next(f["id"] for f in root if f["name"] == "Designs")
    frame = c.list_files(designs)[0]
    assert c.list_files(frame["id"]) == by_path and len(by_path) == 7
    everything = [f for f in c.list_files(recursive=True) if not f["is_folder"]]
    assert len(everything) == 10 and "Secret" not in json.dumps(everything)
    with pytest.raises(pdm.SolidworksPdmError):
        c.list_files("/Nope")


def test_search_finds_names_and_card_values(vault):
    c = client(vault)
    assert c.search_files("FRAME-001 spec")[0]["name"] == "FRAME-001 spec.txt"
    assert "M8x20.sldprt" in [f["name"] for f in c.search_files("HW-008")], "found by its part number on the card"
    vault["mock"].STATE["plain_search"] = False
    assert [f["name"] for f in c.search_files("housing")] == ["housing.step"]
    assert c.search_files("zzz-none") == []


def test_search_stops_at_its_deadline_and_cancel(vault):
    vault["mock"].STATE["delay"] = 0.4
    started = time.monotonic()
    with pytest.raises(SearchStopped) as stop:
        client(vault).search_files("BR-100 M8x20 PL-200 housing", deadline=time.monotonic() + 1.0)
    assert stop.value.stop_reason == "deadline" and time.monotonic() - started < 4
    with pytest.raises(SearchStopped):
        client(vault).search_files("BR-100", cancel_check=lambda: True)


def test_reading_files_can_be_turned_off(vault):
    c = client(vault, include_documents=False)
    assert c.capabilities == {Capability.QUERY}
    for call in (lambda: c.search_files("x"), c.list_files, lambda: c.read_file("PL-200.sldprt")):
        with pytest.raises(pdm.SolidworksPdmError):
            call()


# ------------------------------------------------------------------ scale
def test_thousands_of_files_in_one_answer(vault):
    vault["mock"].add_bulk(5000)
    c = client(vault, "admin")
    df = q(c, table="files", filter={"state": "Released"}, folder="/Bulk")
    assert len(df) == sum(1 for i in range(5000) if 1 + i % 3 == 3)
    with pytest.raises(pdm.SolidworksPdmError, match="5000 files matched"):
        q(c, table="files", folder="/Bulk", card_columns=["Part Number"])


def test_an_answer_over_the_size_cap_is_an_error_not_a_partial_list(vault, monkeypatch):
    monkeypatch.setattr(pdm.SolidworksPdmClient._exchange, "__kwdefaults__",
                        {**pdm.SolidworksPdmClient._exchange.__kwdefaults__, "cap": 1000})
    with pytest.raises(pdm.SolidworksPdmError, match="size limit"):
        q(client(vault), table="files")


# ------------------------------------------------------------------ TLS
@pytest.fixture
def tls_vault(tmp_path, monkeypatch):
    """The mock over HTTPS with a certificate no trust store knows."""
    import ssl
    mock = _load_mock()
    mock.reset()
    pdm.clear_cache()
    cert, key = _self_signed_cert(tmp_path)
    server = mock.make_server(0)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    port = _serve(server)
    _clear_proxy_env(monkeypatch)
    yield {"mock": mock, "base_url": f"https://127.0.0.1:{port}"}
    server.shutdown()
    server.server_close()
    mock.reset()


def test_an_untrusted_certificate_is_refused_before_the_password_is_sent(tls_vault):
    out = client(tls_vault, allow_http=False).test_connection()
    assert out["success"] is False and "Verify SSL" in out["message"] and "REQUESTS_CA_BUNDLE" in out["message"]
    assert tls_vault["mock"].REQUEST_LOG == []


@pytest.mark.parametrize("value", [False, "false"])
def test_verify_ssl_off_accepts_it_even_with_a_ca_bundle_set(tls_vault, monkeypatch, value):
    import certifi
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", certifi.where())
    with pytest.warns(Warning):
        c = client(tls_vault, allow_http=False, verify_ssl=value)
        assert c.test_connection()["success"] is True
        assert b"24 Nm" in c.read_raw_bytes("FRAME-001 spec.txt")[0]


def test_https_never_downgrades_to_http_for_a_download(tls_vault):
    tls_vault["mock"].STATE["download"] = "http"
    with pytest.warns(Warning), pytest.raises(pdm.SolidworksPdmError, match="unencrypted"):
        client(tls_vault, allow_http=False, verify_ssl=False).read_raw_bytes("PL-200.sldprt")
