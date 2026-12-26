#!/usr/bin/env python3
"""List groups of functions with identical bodies (cleanup plan, Phase 3).

Two functions are in one group when their bodies are the same syntax tree
after dropping the docstring: names, arguments and decorators may differ, the
statements may not. Trivial bodies are ignored (see --min-nodes), as are
functions that only raise, pass or return a constant.

    python tools/agent/find_duplicate_functions.py                 # backend/app
    python tools/agent/find_duplicate_functions.py backend/tests --min-nodes 40
    python tools/agent/find_duplicate_functions.py --json > groups.json

Exit code is 0 whatever it finds: this is a survey, not a gate. A path that
is not a directory is a usage error (exit code 2).
"""
from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]


def _body_key(fn: ast.AST, min_nodes: int) -> str | None:
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    if not body:
        return None
    if all(isinstance(s, (ast.Pass, ast.Raise)) or (isinstance(s, ast.Return) and isinstance(s.value, (ast.Constant, type(None))))
           for s in body):
        return None
    module = ast.Module(body=body, type_ignores=[])
    if sum(1 for _ in ast.walk(module)) < min_nodes:
        return None
    # The argument names matter to the body's meaning, the function name does not.
    return hashlib.sha1((ast.dump(fn.args) + ast.dump(module)).encode()).hexdigest()


def scan(root: pathlib.Path, min_nodes: int) -> list[list[dict]]:
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    for path in sorted(root.rglob("*.py")):
        if any(part in {"__pycache__", "node_modules", ".venv", "versions"} for part in path.parts):
            continue
        if "_pb2" in path.name:  # generated protobuf / gRPC stubs
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                key = _body_key(node, min_nodes)
                if key:
                    groups[key].append({
                        "file": str(path.relative_to(REPO)) if path.is_relative_to(REPO) else str(path),
                        "line": node.lineno,
                        "name": node.name,
                        "lines": (node.end_lineno or node.lineno) - node.lineno + 1,
                    })
    out = [g for g in groups.values() if len(g) > 1]
    out.sort(key=lambda g: (-len(g), -g[0]["lines"], g[0]["file"]))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("path", nargs="?", default="backend/app", help="directory to scan, relative to the repo root")
    parser.add_argument("--min-nodes", type=int, default=25, help="ignore bodies smaller than this many syntax nodes (default 25)")
    parser.add_argument("--json", action="store_true", help="print the groups as JSON")
    args = parser.parse_args()

    root = (REPO / args.path).resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {args.path} (paths are relative to the repo root)")
    groups = scan(root, args.min_nodes)
    if args.json:
        json.dump(groups, sys.stdout, indent=2)
        return 0
    for group in groups:
        names = sorted({f["name"] for f in group})
        print(f"{len(group)} copies, {group[0]['lines']} lines: {', '.join(names)}")
        for f in group:
            print(f"    {f['file']}:{f['line']}  {f['name']}")
    copies = sum(len(g) for g in groups)
    print(f"\n{len(groups)} groups, {copies} functions, {copies - len(groups)} removable copies "
          f"({args.path}, --min-nodes {args.min_nodes})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
