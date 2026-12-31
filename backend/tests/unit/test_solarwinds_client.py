"""SolarWinds client contract, over real HTTPS to the repo's SWIS simulator.

The simulator (tools/solarwinds/mock_swis.py) refuses entity and property names
that the published 2026.2 schema does not have, and runs the SWQL it is sent.
"""
import importlib.util
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from app.ai.code_execution.sql_guard import ReadOnlyViolation
from app.data_sources.clients import solarwinds_client
from app.data_sources.clients.solarwinds_client import (
    SolarWindsClient, SwisError, _config_change, _without_config_secrets,
)

_MOCK = Path(__file__).resolve().parents[3] / "tools" / "solarwinds" / "mock_swis.py"


@pytest.fixture(scope="module")
def mock_swis():
    spec = importlib.util.spec_from_file_location("mock_swis", _MOCK)
    module = importlib.util.module_from_spec(spec)
    sys.modules["mock_swis"] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules["mock_swis"]


@pytest.fixture(scope="module")
def running(mock_swis, tmp_path_factory):
    cert, key = mock_swis.self_signed(str(tmp_path_factory.mktemp("swis")))
    server = mock_swis.make_server(port=0, certfile=cert, keyfile=key)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def swis(running, monkeypatch):
    """The server, with its query log empty and its data as seeded."""
    running.queries.clear()
    query = running.swis.query
    yield running
    running.swis.query = query


def client(server, **kwargs):
    return SolarWindsClient(**{"host": "localhost", "port": server.server_port, "username": "svc_bow",
                               "password": "SwisMock!1", "verify_ssl": False, **kwargs})


@pytest.fixture(scope="module")
def tables(running):
    return {t.name: t for t in client(running).get_schemas()}


# ── connecting ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("host,port,base", [
    ("orion.acme.com", 17774, "https://orion.acme.com:17774"),
    ("http://orion.acme.com/Orion/Login.aspx", 17778, "https://orion.acme.com:17778"),
    ("orion.acme.com:17778", 17774, "https://orion.acme.com:17778"),
])
def test_any_address_of_the_server_works(host, port, base):
    assert SolarWindsClient(host=host, port=port).base_url == base


def test_connection_reports_version_and_what_the_account_sees(swis):
    result = client(swis).test_connection()
    assert result["success"] and "2026.2" in result["message"] and "9 nodes" in result["message"]


def test_a_self_signed_certificate_is_refused_with_both_ways_out(swis):
    result = client(swis, verify_ssl=True).test_connection()
    assert not result["success"]
    assert "trust store" in result["message"] and "turn off Verify SSL" in result["message"]
    assert not swis.queries


def test_a_wrong_password_is_named(swis):
    result = client(swis, password="nope").test_connection()
    assert not result["success"] and "refused the login for 'svc_bow'" in result["message"]
    assert "nope" not in result["message"]


def test_an_account_that_sees_nothing_is_told_so(swis):
    swis.swis.query = lambda swql, parameters=None: [{"Total": 0}]
    result = client(swis).test_connection()
    assert result["success"] and "sees 0 nodes" in result["message"]


# ── what may run ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("statement", [
    "DELETE FROM Orion.Nodes", "UPDATE Orion.Nodes SET Caption = 'x'", "INSERT INTO Orion.Nodes (Caption) VALUES ('x')",
    "-- SELECT\nDROP TABLE x", "/* SELECT */ EXEC sp", "'SELECT' DELETE FROM Orion.Nodes",
])
def test_statements_other_than_select_are_refused_before_any_request(swis, statement):
    with pytest.raises(ReadOnlyViolation):
        client(swis).execute_query(statement)
    assert not swis.queries


@pytest.mark.parametrize("statement", [
    "SELECT Community FROM Orion.Nodes",
    "SELECT n.RWCommunity AS x FROM Orion.Nodes n",
    "SELECT Caption FROM Orion.Nodes WHERE community LIKE 'p%'",
    "SELECT EnablePassword FROM NCM.Nodes",
    "SELECT Caption /* ' */, Community /* ' */ FROM Orion.Nodes",
    "SELECT Caption -- '\n, Community -- '\n FROM Orion.Nodes",
])
def test_device_credentials_cannot_be_read_or_guessed(swis, statement):
    with pytest.raises(ValueError, match="device credential"):
        client(swis).execute_query(statement)
    assert not swis.queries


def test_a_word_in_a_string_is_data(swis):
    df = client(swis).execute_query(
        "SELECT AuditEventMessage FROM Orion.AuditingEvents WHERE AuditEventMessage LIKE '%Password%'")
    assert df.empty and len(swis.queries) == 1


def test_no_table_offers_a_credential_column(tables):
    offered = {c.name for t in tables.values() for c in t.columns}
    assert not offered & {"Community", "RWCommunity", "CommunityReadWrite", "Password", "EnablePassword", "LicenseKey",
                          "SNMPAuthPass", "SNMPEncryptPass"}
    # Names that only look alike stay.
    assert {"EncryptionAlgorithm", "LevelKey", "HasCredentials", "PasswordExpirationDate"} <= offered


# ── results ───────────────────────────────────────────────────────────────────

def test_parameters_limit_and_types(swis):
    df = client(swis).execute_query({"swql": "SELECT n.Caption, n.CPULoad, n.LastBoot, n.UnManaged FROM Orion.Nodes n "
                                             "WHERE n.Vendor = @v ORDER BY n.Caption", "parameters": {"v": "Cisco"}, "limit": 2})
    assert df["Caption"].tolist() == ["dc1-core-sw01", "dc1-dist-sw02"]
    assert pd.api.types.is_datetime64_dtype(df["LastBoot"])
    assert df["CPULoad"].tolist() == [22, 18] and df["UnManaged"].tolist() == [False, False]


def test_no_rows_still_names_the_columns(swis):
    df = client(swis).execute_query(
        "SELECT TOP 5 e.EventID, CONCAT(e.Message, ', from') AS Text, e.Nodes.Caption, TOUTC(e.EventTime) "
        "FROM Orion.Events e WHERE e.EventID = -1")
    assert df.empty and list(df.columns) == ["EventID", "Text", "Caption", "Column4"]


def test_event_times_are_marked_as_server_time_with_the_way_to_utc(tables):
    note = next(c.description for c in tables["Orion.Events"].columns if c.name == "EventTime")
    assert "UTC+2" in note and "TOUTC(EventTime)" in note
    triggered = next(c.description for c in tables["Orion.AlertActive"].columns if c.name == "TriggeredDateTime")
    assert "no TOUTC" in triggered
    kinds = next(c.description for c in tables["Orion.Events"].columns if c.name == "NetObjectType")
    assert "Codes seen: AA, N" in kinds


@pytest.mark.parametrize("query", [
    "SELECT TOUTC(a.TriggeredDateTime) AS T FROM Orion.AlertActive a",
    "SELECT toutc( h.TimeStamp ) AS T FROM Orion.AlertHistory h",
    "SELECT TOUTC(TimeLoggedUtc) AS T FROM Orion.AuditingEvents",
])
def test_a_utc_time_is_not_converted_twice(swis, query):
    with pytest.raises(ValueError, match="already UTC"):
        client(swis).execute_query(query)
    assert not swis.queries


def test_the_servers_reason_reaches_the_user(swis):
    with pytest.raises(RuntimeError, match="Cannot resolve property Foo"):
        client(swis).execute_query("SELECT Foo FROM Orion.Nodes")


def test_a_result_that_never_ends_is_cut_off_with_advice(swis, monkeypatch):
    monkeypatch.setattr(solarwinds_client, "MAX_RESPONSE_BYTES", 1024 * 1024)
    swis.swis.query = lambda swql, parameters=None: [{"Message": "x" * 1000}] * 5000
    with pytest.raises(RuntimeError, match="TOP"):
        client(swis).execute_query("SELECT Message FROM Orion.Events")


@pytest.mark.parametrize("query,message", [
    ("", "needs SWQL"), ("{bad", "not valid JSON"), ({"sql": "SELECT 1"}, "Unknown SolarWinds query key"),
    ({"swql": "SELECT 1", "parameters": [1]}, "must be an object"), ({"swql": "SELECT 1", "limit": "all"}, "whole number"),
])
def test_a_malformed_query_says_what_is_wrong(swis, query, message):
    with pytest.raises(ValueError, match=message):
        client(swis).execute_query(query)
    assert not swis.queries


# ── discovery ─────────────────────────────────────────────────────────────────

def test_entities_with_data_are_listed_and_the_main_ones_always(tables, swis):
    assert "Orion.Accounts" in tables                     # holds a row
    assert "Orion.Pollers" not in tables                  # exists, holds none
    assert "Orion.AlertSuppression" in tables             # none either: "nothing is muted" is an answer
    assert client(swis).execute_query("SELECT COUNT(EntityUri) AS N FROM Orion.AlertSuppression")["N"].tolist() == [0]


def test_codes_are_explained_with_the_servers_own_names(tables):
    column = lambda table, name: next(c for c in tables[table].columns if c.name == name).description  # noqa: E731
    assert "12 Unreachable" in column("Orion.Nodes", "Status")
    assert "14 Node Rebooted" in column("Orion.Events", "EventType")
    assert "52 NCM.ConfigChanged" in column("Orion.AuditingEvents", "ActionTypeID")
    assert "Frankfurt, New York" in column("Orion.NodesCustomProperties", "City")


def test_keys_links_and_alerts_are_part_of_the_catalog(tables):
    interfaces = tables["Orion.NPM.Interfaces"]
    assert [k.name for k in interfaces.pks] == ["InterfaceID"]
    assert ("NodeID", "Orion.Nodes", "NodeID") in {
        (f.column.name, f.references_name, f.references_column.name) for f in interfaces.fks}
    assert "Node → Orion.Nodes" in interfaces.description
    assert "Orion.AlertHistory" in tables["alert::Node is down"].description


def test_the_entity_limit_keeps_the_main_ones(swis):
    names = {t.name for t in client(swis, max_entities=0).get_schemas()}
    assert "Orion.Nodes" in names and "Orion.Accounts" not in names


def test_a_server_without_summaries_or_relationships_still_has_a_catalog(swis):
    """Older versions have fewer Metadata columns, and refuse the unknown ones."""
    real = swis.swis.query
    newer = {"Summary", "Units", "Values", "IsObsolete", "IsInternal", "CanRead", "IsMetric"}

    def older(swql, parameters=None):
        if "FROM Metadata.Relationship" in swql:
            raise sys.modules["mock_swis"].SwqlError("Source entity [Metadata.Relationship] not found in catalog")
        if "FROM Metadata." in swql and newer & set(re.findall(r"\w+", swql)):
            raise sys.modules["mock_swis"].SwqlError("Cannot resolve property Summary")
        rows = real(swql, parameters)
        return [r for r in rows if r.get("Name") not in newer] if "FROM Metadata.Property" in swql else rows

    swis.swis.query = older
    found = {t.name: t for t in client(swis).get_schemas()}
    assert "Caption" in {c.name for c in found["Orion.Nodes"].columns}


def test_a_server_that_fails_midway_does_not_publish_half_a_catalog(swis):
    real = swis.swis.query

    def failing(swql, parameters=None):
        if "FROM Metadata.Property" in swql and "IsNavigable" in swql:
            raise sys.modules["mock_swis"].SwqlError("Query timed out")
        return real(swql, parameters)

    swis.swis.query = failing
    with pytest.raises(RuntimeError, match="timed out"):
        client(swis).get_schemas()


def test_one_entity_can_be_refreshed_by_name(swis, tables):
    single = client(swis).get_schema("Orion.Events")
    assert [c.name for c in single.columns] == [c.name for c in tables["Orion.Events"].columns]
    with pytest.raises(ValueError, match="Unknown SolarWinds entity"):
        client(swis).get_schema("Orion.Nope")


# ── what the agent is told ────────────────────────────────────────────────────

def test_the_queries_in_the_prompt_run(swis):
    source = client(swis)
    prompt = source.system_prompt()
    examples = re.findall(r"execute_query\('''(.*?)'''\)", prompt, re.S) + re.findall(r"```sql\n(.*?)```", prompt, re.S)
    assert len(examples) == 3
    for example in examples:
        source.execute_query(example)


def test_an_entity_left_out_of_the_catalog_can_be_found_and_read(swis):
    source = client(swis)
    found = source.execute_query("SELECT FullName FROM Metadata.Entity WHERE FullName LIKE '%Poller%'")["FullName"].tolist()
    columns = source.execute_query("SELECT Name FROM Metadata.Property WHERE EntityName = 'Orion.Pollers' "
                                   "AND IsNavigable = FALSE")["Name"].tolist()
    assert "Orion.Pollers" in found and columns
    assert source.execute_query(f"SELECT TOP 1 {columns[0]} FROM Orion.Pollers").empty


def test_the_incident_can_be_traced_to_its_cause(swis):
    """From the open alerts back to the change, through the documented links."""
    source = client(swis)
    first = source.execute_query("SELECT TOP 1 e.EventTime, e.Nodes.Caption FROM Orion.Events e "
                                 "WHERE e.EventType = 1 ORDER BY e.EventTime")
    assert first["Caption"].tolist() == ["dc1-dist-sw02"]
    change = source.execute_query("SELECT TOUTC(c.DownloadTime) AS At, c.Config FROM NCM.ConfigArchive c "
                                  "WHERE c.NodeProperties.CoreNodeID = 1 ORDER BY c.DownloadTime")
    assert "duplex half" in change["Config"].iloc[-1] and "duplex half" not in change["Config"].iloc[0]
    t0 = swis.swis.t0
    assert t0 - timedelta(minutes=5) < change["At"].iloc[-1].to_pydatetime() < t0
    assert isinstance(t0, datetime)


def test_the_timeline_puts_cause_change_and_author_on_one_utc_clock(swis):
    df = client(swis).execute_query({"timeline": {"start": "-3h"}})
    assert df["TimeUtc"].is_monotonic_increasing and "not readable" not in set(df["Source"])
    change = df[df["Detail"].str.contains("std-port-template", na=False)].iloc[0]
    diff = df[df["Detail"].str.contains("duplex half", na=False)].iloc[0]
    down = df[(df["Source"] == "event") & df["Detail"].str.contains("has stopped responding")].iloc[0]
    alert = df[(df["Source"] == "alert") & df["Detail"].str.contains("Node is down")].iloc[0]
    assert (change["Who"], change["Device"], diff["Device"]) == ("ACME\\jlee", "dc1-core-sw01", "dc1-core-sw01")
    assert "interface TenGigabitEthernet1/0/49" in diff["Detail"]
    # Events are kept in server time and alerts in UTC; the same failure has to land at the same minute.
    assert down["TimeUtc"].floor("min") == alert["TimeUtc"].floor("min") and change["TimeUtc"] < down["TimeUtc"]


def test_a_timeline_says_which_source_it_could_not_read(swis, monkeypatch):
    source = client(swis)
    ask = source._swql
    monkeypatch.setattr(source, "_swql", lambda q, *a, **k: (_ for _ in ()).throw(SwisError("no NCM", status=400))
                        if "NCM." in q else ask(q, *a, **k))
    df = source.execute_query('{"timeline": "-3h"}')
    assert df[df["Source"] == "not readable"]["What"].tolist() == ["configs"] and len(df) > 5


@pytest.mark.parametrize("spec", [{}, {"start": "yesterday-ish"}, {"start": "-1h", "end": "-2h"}, {"from": "-1h"}])
def test_a_timeline_window_that_makes_no_sense_is_refused(swis, spec):
    with pytest.raises(ValueError):
        client(swis).execute_query({"timeline": spec})
    assert not swis.queries


def test_secrets_inside_a_device_configuration_are_removed():
    before = "hostname a\nsnmp-server community OLDCOMM RO\n"
    after = ("hostname a\nsnmp-server community NEWCOMM RO\nenable secret 5 $1$HASHED\nusername bob password 7 0822455D\n"
             "tacacs-server host 10.0.0.1\n key 7 121A0C04\n")
    change = _config_change(before, after)
    assert not re.search("OLDCOMM|NEWCOMM|HASHED|0822455D|121A0C04", change)
    assert change.count("community [removed] RO") == 2 and "host 10.0.0.1" in change
    whole = _without_config_secrets(pd.DataFrame({"Text": [after, "one line about password resets"]}))["Text"]
    assert "NEWCOMM" not in whole[0] and whole[1] == "one line about password resets"


def test_every_note_is_also_in_the_metadata_that_the_catalog_keeps(tables):
    assert "timeline" in tables and "alert::Node is down" in tables
    assert all(t.metadata_json["solarwinds"]["description"] == t.description for t in tables.values())
