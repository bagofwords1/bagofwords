"""Windows event logs (.evtx) on a network share become the `events` SQL relation.

Real logs decoded by the real parser (fixtures from pyevtx-rs, see
tests/fixtures/evtx/README.md); nothing about the decoder is stubbed.
"""

import shutil
from pathlib import Path

import pytest

from app.data_sources.clients.network_dir_client import NetworkDirClient

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evtx"

pytest.importorskip("evtx")


def bind_selection(client, catalog):
    from app.data_sources.clients._network_dir_tables import attach_catalog

    selected = [
        (t.name, [{"name": c.name} for c in t.columns], t.metadata_json)
        for t in catalog.values()
        if t.metadata_json.get("network_dir_relation")
    ]
    ids = [
        (t.name, t.metadata_json["network_dir"]["cache_version"])
        for t in catalog.values()
        if (t.metadata_json.get("network_dir") or {}).get("sql_table")
    ]
    attach_catalog(client, selected, ids)


def index_and_bind(client):
    catalog = {t.name: t for t in client.get_schemas()}
    bind_selection(client, catalog)
    return catalog


def statuses(client):
    rows = client.execute_query("SELECT file_id, status, reason FROM indexed_files")
    return {r.file_id: (r.status, r.reason) for r in rows.itertuples(index=False)}


@pytest.fixture
def share(tmp_path, monkeypatch):
    from app.services import storage

    monkeypatch.setattr(storage, "UPLOADS_ROOT", tmp_path / "cache")
    root = tmp_path / "share"
    (root / "logs").mkdir(parents=True)
    (root / "notes.txt").write_text("outage at 14:56")
    shutil.copy(FIXTURES / "system-sample.evtx", root / "logs" / "System.evtx")
    # Event Viewer's "Save All Events As..." with display information writes
    # the messages next to the log in LocaleMetaData/<name>_<LCID>.MTA.
    shutil.copy(FIXTURES / "classic.evtx", root / "Application.evtx")
    (root / "LocaleMetaData").mkdir()
    shutil.copy(FIXTURES / "LocaleMetaData" / "classic_1033.MTA", root / "LocaleMetaData" / "Application_1033.MTA")
    return root


def test_every_record_of_every_log_is_queryable(share):
    client = NetworkDirClient(root_path=str(share))
    catalog = index_and_bind(client)

    assert "events" in catalog
    columns = {c.name for c in catalog["events"].columns}
    assert {"log_file", "record_id", "time_created", "event_id", "level", "provider", "computer",
            "message", "event_data"} <= columns
    assert statuses(client) == {"logs/System.evtx": ("ready", None), "Application.evtx": ("ready", None)}

    counts = client.execute_query("SELECT log_file, count(*) AS n FROM events GROUP BY log_file")
    assert dict(counts.itertuples(index=False, name=None)) == {"logs/System.evtx": 80, "Application.evtx": 4}

    # The questions an incident review asks: what happened in a time window,
    # from which provider, with which IDs and payload.
    window = client.execute_query(
        "SELECT time_created, event_id, provider, level_name, event_data FROM events "
        "WHERE log_file = 'logs/System.evtx' "
        "AND time_created BETWEEN TIMESTAMPTZ '2017-07-12 17:17:00+00' AND TIMESTAMPTZ '2017-07-12 17:18:00+00' "
        "ORDER BY time_created"
    )
    assert len(window) and window.time_created.is_monotonic_increasing
    assert window.event_id.notna().all() and window.provider.str.len().gt(0).all()
    first = client.execute_query(
        "SELECT event_id, provider, computer, user_sid, event_data::JSON->>'Turn' AS turn FROM events "
        "WHERE log_file = 'logs/System.evtx' AND record_id = 164"
    ).iloc[0]
    assert (first.event_id, first.provider, first.computer, first.user_sid, first.turn) == (
        22, "Microsoft-Windows-UserModePowerService", "WIN-P4SIAA0SQCO", "S-1-5-18", "1"
    )


def test_display_information_beside_a_log_supplies_its_messages(share):
    client = NetworkDirClient(root_path=str(share))
    index_and_bind(client)
    messages = client.execute_query("SELECT log_file, record_id, message FROM events")
    rendered = messages[messages.log_file == "Application.evtx"].set_index("record_id").message
    # What Windows itself rendered for this export, line breaks and markup kept.
    assert rendered.dropna().tolist() == [
        "Classic information message.", "Classic warning with\r\ntwo lines.", "Classic error <&>."
    ]
    # Without display information there is no message to invent.
    assert messages[messages.log_file == "logs/System.evtx"].message.isna().all()


def test_damaged_log_is_reported_and_not_decoded_again_until_it_changes(share, monkeypatch):
    from app.data_sources.clients import _evtx_parquet

    (share / "broken.evtx").write_bytes(b"ElfFile\0" + b"\0" * 64)
    client = NetworkDirClient(root_path=str(share))
    index_and_bind(client)
    status, reason = statuses(client)["broken.evtx"]
    assert status == "failed" and reason
    assert statuses(client)["Application.evtx"][0] == "ready"

    calls = []
    real = _evtx_parquet.convert_event_log
    monkeypatch.setattr(_evtx_parquet, "convert_event_log", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    index_and_bind(client)
    assert calls == [] and statuses(client)["broken.evtx"] == (status, reason)

    shutil.copy(FIXTURES / "classic.evtx", share / "broken.evtx")
    index_and_bind(client)
    assert calls == ["broken.evtx"] and statuses(client)["broken.evtx"][0] == "ready"


def test_display_information_added_later_is_picked_up(share):
    (share / "LocaleMetaData" / "Application_1033.MTA").unlink()
    client = NetworkDirClient(root_path=str(share))
    index_and_bind(client)
    query = "SELECT count(message) AS n FROM events WHERE log_file = 'Application.evtx'"
    assert client.execute_query(query).iloc[0].n == 0

    shutil.copy(FIXTURES / "LocaleMetaData" / "classic_1033.MTA", share / "LocaleMetaData" / "Application_1033.MTA")
    index_and_bind(client)
    assert client.execute_query(query).iloc[0].n == 3


def test_events_honour_the_connection_scope(share):
    client = NetworkDirClient(root_path=str(share), include_globs="logs/**")
    index_and_bind(client)
    assert set(client.execute_query("SELECT DISTINCT log_file FROM events").log_file) == {"logs/System.evtx"}


def test_a_log_copied_while_being_written_keeps_the_records_it_holds(share):
    whole = (FIXTURES / "system-sample.evtx").read_bytes()
    (share / "logs" / "System.evtx").write_bytes(whole[:20_000])
    client = NetworkDirClient(root_path=str(share))
    index_and_bind(client)
    assert statuses(client)["logs/System.evtx"][0] == "ready"
    n = client.execute_query("SELECT count(*) AS n FROM events WHERE log_file = 'logs/System.evtx'").iloc[0].n
    assert 0 < n < 80


CONFINED_PROBE = """
import socket, sys
sys.path.insert(0, sys.argv[1])
import _evtx_worker
_evtx_worker.confine()
for attempt in (lambda: open(sys.argv[2]).read(), lambda: socket.socket(), lambda: __import__("os").fork()):
    try:
        attempt()
        print("allowed")
    except OSError:
        print("refused")
"""


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="the decoder sandbox is Linux-only")
def test_the_decoder_runs_without_files_network_or_processes():
    import subprocess
    import sys

    from app.data_sources.clients import _evtx_parquet

    clients = Path(_evtx_parquet.__file__).parent
    # World-readable, so only the sandbox, not file permissions, can refuse it.
    readable = "/etc/passwd"
    run = subprocess.run(
        [sys.executable, "-I", "-c", CONFINED_PROBE, str(clients), readable], capture_output=True, text=True
    )
    if run.returncode and "landlock unavailable" in run.stderr:
        pytest.skip("this kernel has no Landlock")
    assert run.stdout.split() == ["refused", "refused", "refused"], run.stderr
