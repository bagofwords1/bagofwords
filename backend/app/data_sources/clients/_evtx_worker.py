"""Parse one Windows event log inside the decoder sandbox.

Invoked as an isolated Python subprocess (`python -I`): the log arrives on
stdin, its display information (an `.MTA` copy) on the inherited descriptor
named by the only argument,
and each record leaves as one JSON line on stdout. The parser is imported
first; then the process loses root, its sockets, its ability to start
processes and every filesystem path before it reads a byte of the log.
"""

import json
import os
import resource
import sys
from pathlib import Path

# Must match _evtx_parquet.
SANDBOX_UNAVAILABLE_EXIT = 78
UNREADABLE_EXIT = 65
CPU_LIMIT_SECONDS = 300


def confine():
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_SECONDS, CPU_LIMIT_SECONDS + 5))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    if sys.platform != "linux":
        raise RuntimeError("Unsupported decoder sandbox platform")
    resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _tshark_worker import deny_sockets, drop_root, sandbox_modules

    landlock, seccomp = sandbox_modules()
    drop_root()
    deny_sockets()
    # No path at all: the log and its messages are already-open descriptors.
    report = landlock.restrict_self(read_paths=[])
    if not report.applied or report.rule_errors:
        raise RuntimeError(f"Decoder filesystem sandbox unavailable: {report.reason or report.rule_errors}")
    seccomp.install_no_process_creation()


def main():
    try:
        import warnings

        import evtx

        confine()
    except Exception as exc:  # nothing was parsed
        print(f"decoder sandbox unavailable: {type(exc).__name__}: {exc}", file=sys.stderr)
        os._exit(SANDBOX_UNAVAILABLE_EXIT)

    # An inherited anonymous memory file the parent filled with the .MTA:
    # reopening it needs no path rule.
    messages = f"/proc/self/fd/{int(sys.argv[1])}" if len(sys.argv) > 1 else None
    out = sys.stdout
    skipped = 0
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            parser = evtx.PyEvtxParser(sys.stdin.buffer, number_of_threads=1, skip_errors=True, mta=messages)
            for record in parser.records_json():
                out.write(json.dumps({"id": record["event_record_id"], "data": record["data"]}) + "\n")
                skipped += len(caught)
                caught.clear()
            skipped += len(caught)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"unreadable event log: {exc}", file=sys.stderr)
        out.flush()
        os._exit(UNREADABLE_EXIT)
    # The trailer tells a complete parse from a killed one.
    out.write(json.dumps({"done": True, "skipped": skipped}) + "\n")
    out.flush()


if __name__ == "__main__":
    main()
