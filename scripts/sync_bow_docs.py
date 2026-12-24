#!/usr/bin/env python3
"""Download the copy of docs.bow.ai that the `bow_help` tool searches.

    python3 scripts/sync_bow_docs.py

Run by the Docker build (and tools/agent/boot_stack.sh for a dev checkout), so
the image carries the docs of its own release and help needs no network at
runtime. The file is not committed. A failed or suspiciously small download
fails the build, rather than shipping a release that has lost its docs.
Standard library only. Without the file the tool is simply not offered.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

SOURCE = "https://docs.bow.ai/llms-full.txt"
BASE = "https://docs.bow.ai/"
SNAPSHOT = Path(__file__).resolve().parents[1] / "backend/app/ai/bow_docs/docs.jsonl"
# The docs have ~120 pages; far fewer means a broken export.
MIN_PAGES = 80

_PAGE = re.compile(r"^# (?P<title>.+)\nSource: (?P<url>https://docs\.bow\.ai/\S+)\n", re.M)
_FENCE_ATTRIBUTES = re.compile(r"^([\s>]*```.*?)\s+theme=\{.*\}\s*$", re.M)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def fetch(url: str, attempts: int = 4) -> str:
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "docs-snapshot"})
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read().decode("utf-8")
        except OSError as error:
            if attempt == attempts - 1:
                raise SystemExit(f"cannot download {url}: {error}")
            time.sleep(2 ** (attempt + 1))
    raise AssertionError("unreachable")


_CALLOUT = re.compile(r"^([\s>]*)\[!(\w+)\]\s*$", re.M)
_COMPONENT = re.compile(r"^([\s>]*)\[(?:tab|accordion|card)\][ \t]+(\S.*)$", re.M)


def clean(body: str) -> str:
    """Drop images (the model reads text), the gaps they leave, and the
    exporter's own notation: plain markdown reads the same to the model and in
    the chat. Links between pages become absolute."""
    body = _FENCE_ATTRIBUTES.sub(r"\1", _IMAGE.sub("", body))
    body = _CALLOUT.sub(lambda m: f"{m[1]}**{m[2].capitalize()}:**", body)
    body = _COMPONENT.sub(r"\1**\2**", body)
    body = body.replace("](/", f"]({BASE}")
    return re.sub(r"\n{3,}", "\n\n", body).strip()


def parse(text: str) -> list[dict]:
    matches = list(_PAGE.finditer(text))
    pages = []
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = clean(text[match.end():end])
        # The export puts the page's description on the first line.
        first, _, rest = body.partition("\n\n")
        described = bool(rest) and "\n" not in first and not re.match(r"[#*\-|>`\d]", first)
        pages.append({
            "path": match["url"][len(BASE):].strip("/"),
            "title": match["title"].strip(),
            "description": first if described else "",
            "body": rest.strip() if described else body,
        })
    return sorted((p for p in pages if p["path"] and p["body"]), key=lambda p: p["path"])


def main() -> None:
    pages = parse(fetch(SOURCE))
    if len(pages) < MIN_PAGES:
        sys.exit(f"docs snapshot refused: only {len(pages)} pages in {SOURCE}")
    partial = SNAPSHOT.with_suffix(".partial")
    partial.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in pages), encoding="utf-8")
    partial.replace(SNAPSHOT)
    print(f"BOW docs: {len(pages)} pages, {SNAPSHOT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
