"""The AI's reference for monitoring queries is generated from the grammar:
every key is described, and every query it teaches parses."""
import re

import pytest

from app.data_sources.clients.bow_client import BowClient, query_reference
from app.services.diagnosis import fields as F
from app.services.diagnosis.grammar import parse


def test_every_grammar_key_is_described():
    ref = query_reference()
    for f in F.FIELDS:
        assert re.search(rf"^- {re.escape(f.name)}\b", ref, re.M), f.name
        for v in f.values:
            assert v in ref, (f.name, v)


def test_every_query_the_reference_teaches_parses():
    ref = query_reference()
    # key:value terms written in the glossary, e.g. tool.outcome:(error OR empty)
    examples = re.findall(r"\b([a-z][a-z_.]*:(?:\([^)]*\)|\"[^\"]*\"|[^\s,;/)]+))", ref)
    # <value>-style placeholders are not queries; numeric ops like <3 are.
    keys = {e.rstrip(".") for e in examples if F.resolve(e.split(":", 1)[0]) and not re.search(r"<[a-z]", e)}
    assert len(keys) >= 6
    for q in keys:
        parse(q)


def test_the_source_description_carries_the_reference():
    text = BowClient.description_for("rep-1")
    assert query_reference() in text
    assert text.endswith("current_report_id: rep-1")


@pytest.mark.parametrize("name", ["status", "tool.status"])
def test_ambiguous_keys_get_the_ai_wording(name):
    line = next(l for l in query_reference().splitlines() if l.startswith(f"- {name} "))
    assert "error body" in line or "RUN" in line
