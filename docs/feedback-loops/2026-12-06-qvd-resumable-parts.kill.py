"""Run qvd2parquet with --parts-dir and SIGKILL it partway, like the OOM kill.

    python3 2026-12-06-qvd-resumable-parts.kill.py <bin> <in.qvd> <out.parquet> <parts_dir> \
        <kill_at_fraction> [part_bytes]

kill_at_fraction: 0.75 kills once 75% of rows are converted; "merge" kills
right after the last part is reported (during the merge). Prints JSON with the
parts on disk afterwards. Run the same command without the kill to resume.
"""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def main() -> None:
    bin_path, qvd, out, parts_dir, kill_at = sys.argv[1:6]
    cmd = [bin_path, qvd, out, "--parts-dir", parts_dir]
    if len(sys.argv) > 6:
        cmd += ["--part-bytes", sys.argv[6]]
    proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True)
    killed_at = None
    total = None
    for line in proc.stderr:
        words = line.split()
        if words[1:2] == ["resume"]:
            total = int(words[4])
        if kill_at == "merge":
            if words[1:2] == ["part"] and int(words[4]) == total:
                proc.send_signal(signal.SIGKILL)
                killed_at = "merge"
                break
        elif words[1:2] == ["progress"] and total and int(words[2]) >= float(kill_at) * total:
            proc.send_signal(signal.SIGKILL)
            killed_at = int(words[2])
            break
    proc.wait()
    parts = sorted(p.name for p in Path(parts_dir).iterdir()) if Path(parts_dir).exists() else []
    print(json.dumps({
        "killed_at_row": killed_at,
        "returncode": proc.returncode,
        "files_in_parts_dir": parts,
        "output_exists": os.path.exists(out),
    }))


if __name__ == "__main__":
    main()
