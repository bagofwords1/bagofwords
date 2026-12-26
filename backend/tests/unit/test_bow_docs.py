"""BOW's docs, as the agent's help tool searches them.

Contract: a question in ordinary words finds the section that answers it, a
search never invents a match, every result can be opened again by its id or its
docs link, and the exporter's format is parsed into plain markdown pages.
"""
import importlib.util
from pathlib import Path

import pytest

from app.ai.bow_docs import read_index, snippet

FIXTURE = Path(__file__).parents[1] / "fixtures" / "bow_docs" / "docs.jsonl"


@pytest.fixture(scope="module")
def index():
    return read_index(FIXTURE)


@pytest.mark.parametrize("question, page", [
    ("how do I schedule a report", "guides/scheduled-tasks"),
    ("scheduling reports", "guides/scheduled-tasks"),
    ("connect to snowflake", "data-sources/snowflake"),
    ("inviting users", "users/roles"),
    ("what is BOW?", "introduction"),
])
def test_ordinary_questions_find_their_page(index, question, page):
    assert index.search(question)[0].path == page


@pytest.mark.parametrize("question", ["", "   ", "pizza recipe", "צור דוח"])
def test_a_question_the_docs_do_not_cover_finds_nothing(index, question):
    assert index.search(question) == []


def test_lists_of_links_are_not_answers(index):
    assert "Related" not in {s.heading for s in index.search("schedule a broadcast")}


def test_every_section_opens_by_its_id_and_by_its_link(index):
    assert index.sections
    for section in index.sections:
        for ref in (section.id, section.url):
            page, found = index.find(ref)
            assert page.path == section.path
            if section.anchor:
                assert found == section


def test_a_reference_outside_the_docs_opens_nothing(index):
    assert index.find("../../etc/passwd") == (None, None)
    assert index.find("https://example.com/users/roles") == (None, None)


def test_headings_inside_code_do_not_split_a_section(index):
    _, section = index.find("data-sources/snowflake#add-the-connection")
    assert "GRANT USAGE" in section.text


def test_a_snippet_keeps_setting_names_readable(index):
    _, section = index.find("guides/scheduled-tasks#create-the-task")
    assert "cron_expression" in snippet(section.text, "cron")


def test_the_download_turns_the_export_into_plain_pages():
    script = Path(__file__).parents[3] / "scripts" / "sync_bow_docs.py"
    if not script.is_file():
        pytest.skip("the scripts directory is not part of this checkout")
    spec = importlib.util.spec_from_file_location("sync_bow_docs", script)
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    export = (
        "# Second\nSource: https://docs.bow.ai/b/second\n\nIn short\n\nSee [first](/a/first).\n\n"
        "> [!TIP]\n> Do this.\n\n```bash theme={null}\n# Not a page\nls\n```\n\n![shot](https://x/y.png)\n\n"
        "# First\nSource: https://docs.bow.ai/a/first\n\nHello there.\n"
    )
    pages = {p["path"]: p for p in sync.parse(export)}
    assert set(pages) == {"a/first", "b/second"}
    body = pages["b/second"]["body"]
    assert "https://docs.bow.ai/a/first" in body and "**Tip:**" in body and "# Not a page" in body
    assert "theme=" not in body and "[!TIP]" not in body and "y.png" not in body
