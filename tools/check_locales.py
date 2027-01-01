#!/usr/bin/env python3
"""Every locale catalog must have the keys of en.json, and only its placeholders.

A missing key falls back to English on screen, so nothing else notices it.

    python3 tools/check_locales.py
"""
import json
import re
import sys
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "locales"
# Vue I18n: a literal such as {'@'} is text, not a placeholder.
PLACEHOLDER = re.compile(r"\{\s*([A-Za-z_][\w.]*|\d+)\s*\}")


def flatten(node, prefix=""):
    out = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(flatten(value, f"{path}."))
        else:
            out[path] = value
    return out


def load(path):
    duplicates = []

    def pairs(items):
        seen = {}
        for key, value in items:
            if key in seen:
                duplicates.append(key)
            seen[key] = value
        return seen

    return flatten(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)), duplicates


def placeholders(value):
    return set(PLACEHOLDER.findall(value)) if isinstance(value, str) else set()


def check(catalog, english):
    problems = [f"missing: {k}" for k in english if k not in catalog]
    problems += [f"not in en.json: {k}" for k in catalog if k not in english]
    for key in english.keys() & catalog.keys():
        if isinstance(english[key], str) and english[key].strip() and not str(catalog[key]).strip():
            problems.append(f"empty: {key}")
        unknown = placeholders(catalog[key]) - placeholders(english[key])
        # Leaving one out is fine: "one report" needs no {n}. Inventing one prints it raw.
        if unknown:
            problems.append(f"unknown placeholder: {key} {sorted(unknown)}")
    return problems


def main():
    english, duplicates = load(LOCALES / "en.json")
    failed = False
    for path in sorted(LOCALES.glob("*.json")):
        catalog, repeated = (english, duplicates) if path.name == "en.json" else load(path)
        problems = [f"key written twice: {k}" for k in repeated] + check(catalog, english)
        if problems:
            failed = True
            print(f"{path.name}: {len(problems)} problem(s)")
            for problem in problems[:40]:
                print(f"  {problem}")
            if len(problems) > 40:
                print(f"  … and {len(problems) - 40} more")
        else:
            print(f"{path.name}: ok ({len(catalog)} keys)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
