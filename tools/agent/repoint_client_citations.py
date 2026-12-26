"""Keep `file.py:LINE` citations valid after editing a cited backend file.

`backend/app/ai/code_execution/client_profiles.py` and
`backend/tests/unit/test_client_classification.py` justify their declarations
by citing positions such as `mysql_client.py:214`. Some of those citations are
checked by tests, most are not, so an edit that adds or removes a line above a
cited position can leave them pointing at the wrong line without anything
failing.

This maps every citation of a file that differs from the base revision to its
new line (by diffing the base version of the cited file against the working
tree) and rewrites it, in every Python file under `backend/app` and
`backend/tests`.

It can be run any number of times: the line a citation should point at is
always derived from the citation as written in the base revision, not from
the number currently in the file.

Reported, never rewritten:
- LOST: the cited line itself was changed or removed. Re-point it by hand.
- SKIP: a citing file whose list of citations no longer lines up with the
  base revision (citations were added, removed or reordered there), or a
  cited name that more than one changed file has.

Usage (from anywhere in the repo):
    python tools/agent/repoint_client_citations.py [base_ref=origin/main] [--check]

`--check` rewrites nothing and exits 1 if a citation would move or is lost.
"""
import difflib
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = next((a for a in sys.argv[1:] if not a.startswith("--")), "origin/main")
CHECK = "--check" in sys.argv
CITATION = re.compile(r"\b([\w]+\.py):(\d+)\b")


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True).stdout


def changed_backend_files() -> dict:
    """basename -> repo-relative path, for backend/app files that differ from BASE.
    A basename shared by several changed files maps to None (ambiguous)."""
    out: dict = {}
    for path in git("diff", "--name-only", BASE, "--", "backend/app").split():
        if path.endswith(".py"):
            name = pathlib.Path(path).name
            out[name] = None if name in out else path
    return out


_line_maps: dict = {}


def line_map(relpath: str) -> dict:
    """Line number in BASE -> line number in the working tree, for unchanged lines."""
    if relpath not in _line_maps:
        old = git("show", f"{BASE}:{relpath}").split("\n")
        current = ROOT / relpath
        new = current.read_text().split("\n") if current.exists() else []
        mapping = {}
        matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
        for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
            if tag == "equal":
                for k in range(i2 - i1):
                    mapping[i1 + k + 1] = j1 + k + 1
        _line_maps[relpath] = mapping
    return _line_maps[relpath]


def main() -> int:
    changed = changed_backend_files()
    moved = lost = skipped = 0
    for folder in ("backend/app", "backend/tests"):
        for citing in sorted((ROOT / folder).rglob("*.py")):
            text = citing.read_text()
            now = list(CITATION.finditer(text))
            if not any(m.group(1) in changed for m in now):
                continue
            rel = str(citing.relative_to(ROOT))
            base_text = git("show", f"{BASE}:{rel}")
            if not base_text:
                continue  # new file: its citations were written against the working tree
            base = CITATION.findall(base_text)
            if [name for name, _ in base] != [m.group(1) for m in now]:
                print(f"SKIP  {rel}: its citations do not line up with {BASE}")
                skipped += 1
                continue
            pieces, last = [], 0
            for match, (name, base_line) in zip(now, base):
                target = match.group(0)
                if name in changed:
                    path = changed[name]
                    if path is None:
                        print(f"SKIP  {rel}: {name} is the name of more than one changed file")
                        skipped += 1
                    else:
                        new_line = line_map(path).get(int(base_line))
                        if new_line is None:
                            print(f"LOST  {rel}: {name}:{base_line} (the cited line itself changed)")
                            lost += 1
                        else:
                            target = f"{name}:{new_line}"
                if target != match.group(0):
                    moved += 1
                pieces.append(text[last:match.start()] + target)
                last = match.end()
            new_text = "".join(pieces) + text[last:]
            if new_text != text:
                print(f"{'would move' if CHECK else 'moved'}  {rel}")
                if not CHECK:
                    citing.write_text(new_text)
    print(f"citations moved: {moved}; lost: {lost}; skipped: {skipped}")
    return 1 if lost or (CHECK and moved) else 0


if __name__ == "__main__":
    sys.exit(main())
