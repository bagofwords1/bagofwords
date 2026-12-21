#!/usr/bin/env python3
"""Run a Python module as on a machine without /etc/mime.types.

The production image has none (no `media-types` package), so Python only knows
its built-in types there: .xlsx, .docx and .pptx are unknown on 3.13. A dev
machine usually has the file, which hides bugs that depend on it.

    cd backend && uv run python ../tools/agent/without_mime_types.py uvicorn main:app --port 8000
"""
import mimetypes
import os
import runpy
import sys

mimetypes.knownfiles = []
mimetypes.init([])
sys.argv = sys.argv[1:]
sys.path[0] = os.getcwd()
runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
