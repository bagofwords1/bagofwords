"""Decode a Windows event log (.evtx) into one encrypted Parquet of its records.

The parser (pyevtx-rs) runs in `_evtx_worker.py`, a sandboxed subprocess with
no filesystem, network or process creation; this side only turns its JSON
lines into rows.

Event Viewer builds a record's message from templates inside the provider's
Windows binaries, which a log does not carry. When the log was saved *with
display information*, Windows writes those messages next to it, in
`LocaleMetaData/<log name>_<LCID>.MTA`; then each row has its `message`.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread

import pyarrow as pa
import pyarrow.parquet as pq

from app.data_sources.clients._pcap_parquet import CPU_LIMIT_SECONDS, WALL_LIMIT_SECONDS, DecodeError, _watch_decoder
from app.data_sources.fast.parquet_crypto import encryption_properties

logger = logging.getLogger(__name__)

# Must match _evtx_worker.
SANDBOX_UNAVAILABLE_EXIT = 78
UNREADABLE_EXIT = 65

EVENT_SCHEMA = pa.schema(
    [
        ("log_file", pa.string()),
        ("record_id", pa.int64()),
        ("time_created", pa.timestamp("us", tz="UTC")),
        ("event_id", pa.int64()),
        ("level", pa.int64()),
        ("level_name", pa.string()),
        ("provider", pa.string()),
        ("channel", pa.string()),
        ("computer", pa.string()),
        ("task", pa.int64()),
        ("opcode", pa.int64()),
        ("keywords", pa.string()),
        ("process_id", pa.int64()),
        ("thread_id", pa.int64()),
        ("user_sid", pa.string()),
        ("message", pa.string()),
        ("event_data", pa.string()),
    ]
)

# Event Viewer's names for the standard levels. Level 0 (LogAlways) is shown
# as Information, as Security audit events are.
LEVEL_NAMES = {0: "Information", 1: "Critical", 2: "Error", 3: "Warning", 4: "Information", 5: "Verbose"}


def display_information(log: Path, candidates) -> list:
    """The `.MTA` names Event Viewer writes for `log`, best first."""
    prefix = log.stem.lower() + "_"
    return sorted(
        (name for name in candidates if name.lower().startswith(prefix) and name.lower().endswith(".mta")),
        # English (1033) first when several languages were exported.
        key=lambda name: (not name.lower().endswith("_1033.mta"), name),
    )


def _attr(node, key):
    return node.get("#attributes", {}).get(key) if isinstance(node, dict) else None


def _text(node):
    return node.get("#text") if isinstance(node, dict) else node


def _int(value):
    try:
        return int(_text(value), 0) if isinstance(_text(value), str) else int(_text(value))
    except (TypeError, ValueError):
        return None


def _str(value):
    value = _text(value)
    return None if value is None else str(value)


def _time(value):
    """Windows writes 100 ns ticks (7 digits); Parquet keeps microseconds."""
    if not isinstance(value, str):
        return None
    try:
        head, _, fraction = value.rstrip("Z").partition(".")
        moment = datetime.strptime(head, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
        digits = "".join(c for c in fraction if c.isdigit())[:6]
        return moment.replace(microsecond=int(digits.ljust(6, "0"))) if digits else moment
    except ValueError:
        return None


def event_row(record_id, data, log_file):
    event = json.loads(data).get("Event") or {}
    system = event.get("System") or {}
    rendering = event.get("RenderingInfo") or {}
    provider = system.get("Provider")
    level = _int(system.get("Level"))
    payload = event.get("EventData", event.get("UserData"))
    return {
        "log_file": log_file,
        # Event Viewer's Event Record ID; the parser's own count is a fallback.
        "record_id": _int(system.get("EventRecordID")) or record_id,
        "time_created": _time(_attr(system.get("TimeCreated"), "SystemTime")),
        "event_id": _int(system.get("EventID")),
        "level": level,
        "level_name": _str(rendering.get("Level")) or LEVEL_NAMES.get(level),
        "provider": _attr(provider, "Name") or _attr(provider, "EventSourceName"),
        "channel": _str(system.get("Channel")),
        "computer": _str(system.get("Computer")),
        "task": _int(system.get("Task")),
        "opcode": _int(system.get("Opcode")),
        "keywords": _str(system.get("Keywords")),
        "process_id": _int(_attr(system.get("Execution"), "ProcessID")),
        "thread_id": _int(_attr(system.get("Execution"), "ThreadID")),
        "user_sid": _attr(system.get("Security"), "UserID"),
        "message": _str(rendering.get("Message")),
        "event_data": None if payload is None else json.dumps(payload, ensure_ascii=False),
    }


def _failure(returncode, killed):
    if returncode == SANDBOX_UNAVAILABLE_EXIT:
        return DecodeError("The event log decoder sandbox is unavailable on this host", retryable=True)
    if returncode == UNREADABLE_EXIT:
        return DecodeError("Not a readable Windows event log")
    if killed == "time" or returncode == -signal.SIGXCPU:
        return DecodeError(
            f"Decoding exceeded the time limit ({CPU_LIMIT_SECONDS} s CPU, {WALL_LIMIT_SECONDS} s total)"
        )
    if killed == "memory" or returncode in (-signal.SIGABRT, -signal.SIGKILL):
        return DecodeError("Decoding exceeded the memory limit")
    if returncode < 0:
        return DecodeError(f"The decoder crashed on this event log (signal {-returncode})")
    return DecodeError(f"The event log could not be decoded (exit {returncode})")


def _messages_fd(path: Path):
    """An anonymous copy the sandboxed parser can open without any path rule."""
    fd = os.memfd_create("evtx-messages", os.MFD_CLOEXEC)
    with path.open("rb") as source:
        while chunk := source.read(1 << 20):
            os.write(fd, chunk)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def convert_event_log(source: Path, log_file: str, destination: Path, checkpoint=None, messages: Path | None = None):
    """Write every record of `source` to `destination`, `messages` (an .MTA) supplying their text."""
    launcher = Path(__file__).with_name("_evtx_worker.py")
    messages_fd = _messages_fd(messages) if messages is not None else None
    argv = [sys.executable, "-I", str(launcher)] + ([str(messages_fd)] if messages_fd is not None else [])
    try:
        with source.open("rb") as log, subprocess.Popen(
            argv,
            stdin=log,
            cwd=destination.parent,
            env={"LC_ALL": "C", "TZ": "UTC"},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=() if messages_fd is None else (messages_fd,),
        ) as proc:
            done, killed = Event(), {}
            watchdog = Thread(target=_watch_decoder, args=(proc, done, killed), daemon=True)
            watchdog.start()
            trailer = None
            try:
                with pq.ParquetWriter(
                    destination, EVENT_SCHEMA, compression="zstd", encryption_properties=encryption_properties()
                ) as writer:
                    rows = []
                    for line in proc.stdout:
                        item = json.loads(line)
                        if item.get("done"):
                            trailer = item
                            break
                        rows.append(event_row(item["id"], item["data"], log_file))
                        if len(rows) >= 4096:
                            writer.write_table(pa.Table.from_pylist(rows, schema=EVENT_SCHEMA))
                            rows.clear()
                            if checkpoint:
                                checkpoint()
                    if rows:
                        writer.write_table(pa.Table.from_pylist(rows, schema=EVENT_SCHEMA))
            except BaseException:
                proc.kill()
                raise
            finally:
                proc.stdout.close()
                returncode = proc.wait()
                done.set()
                watchdog.join()
    finally:
        if messages_fd is not None:
            os.close(messages_fd)
    if returncode or killed:
        raise _failure(returncode, killed.get("reason"))
    if trailer is None:
        raise DecodeError("The decoder returned an incomplete event log")
    if trailer.get("skipped"):
        logger.warning("Skipped %s damaged records or chunks in %s", trailer["skipped"], log_file)
