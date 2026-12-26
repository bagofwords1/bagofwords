"""write_csv display-filename derivation.

The saved CSV's display name is derived from the LLM-provided ``title`` so
files read as e.g. ``Software_Houses_Income_Tax_2025.csv`` instead of the
generic ``write_csv_output.csv``. Derivation must stay filename-safe (no path
separators leaking through) and fall back to the default when the title is
missing or slugs to nothing.
"""
from __future__ import annotations

import pytest

from app.ai.tools.implementations.write_csv import (
    _DEFAULT_CSV_FILENAME,
    _derive_csv_filename,
)


@pytest.mark.parametrize("title", [None, "", "   ", "....", "///"])
def test_falls_back_to_default(title):
    assert _derive_csv_filename(title) == _DEFAULT_CSV_FILENAME
