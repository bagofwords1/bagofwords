"""The sources an answer's markers name, as the completions API lists them.

The contract (app.ai.citations.resolve_citations): one entry per source the
text names, numbered in order of first mention across the message's blocks —
the same numbers the web report shows — with the ids as written so a caller
can find each marker in the text; a marker that names nothing, or more than
one source, is never listed; markers in a code fence are quoted text.
"""
import uuid

from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3
from app.ai.citations import cited_ids, resolve_citations
from app.schemas.ai.planner import PlannerInput


def _viz(n: int = 3):
    return {str(uuid.uuid4()): f"Result {i}" for i in range(n)}


def test_sources_are_numbered_by_first_mention_across_the_blocks():
    sources = _viz(3)
    a, b, c = sources
    texts = [
        f"Orders rose. {{{{cite:{b[:8]}}}}}",
        f"Revenue too. {{{{cite:{a[:10]}}}}} Orders again. {{{{cite:{b}}}}}",
        "No marker here.",
    ]
    out = resolve_citations(texts, sources)

    assert [e["id"] for e in out] == [b, a], "only cited sources, in order of first mention"
    assert [e["number"] for e in out] == [1, 2]
    assert out[0]["marker_ids"] == [b[:8], b], "every id as written, each once"
    assert out[1]["marker_ids"] == [a[:10]]
    assert all(e["type"] == "visualization" for e in out)
    assert out[0]["title"] == sources[b]
    assert c not in {e["id"] for e in out}


def test_every_listed_marker_id_is_found_in_the_text_as_written():
    """A caller replaces markers by the ids the list gives: each one must be
    exactly what the text holds."""
    sources = _viz(2)
    a, b = sources
    text = f"One. {{{{cite:{a[:8].upper()}}}}} Two. {{{{ cite : {b[:12]} }}}}"
    out = resolve_citations([text], sources)
    assert len(out) == 2
    for entry in out:
        for marker_id in entry["marker_ids"]:
            assert marker_id in cited_ids(text)


def test_a_marker_that_names_nothing_or_several_sources_is_not_listed():
    a = "3f9a1c2e-0000-4000-8000-000000000001"
    b = "3f9a1c2e-0000-4000-8000-000000000002"
    sources = {a: "A", b: "B"}
    texts = [
        "Ambiguous. {{cite:3f9a1c2e}}",  # names both
        "Made up. {{cite:deadbeef}}",  # names none
        "Too short. {{cite:3f9a}}",
    ]
    assert resolve_citations(texts, sources) == []


def test_markers_inside_a_code_fence_are_quoted_not_listed():
    sources = _viz(1)
    (a,) = sources
    text = f"```\n{{{{cite:{a[:8]}}}}}\n```\nNothing cited outside."
    assert resolve_citations([text], sources) == []


def test_a_figure_shares_the_numbering_and_marks_its_source_shown():
    sources = _viz(2)
    a, b = sources
    text = f"Revenue rose. {{{{cite:{a[:8]}}}}}\n\n{{{{show:{b[:8]} highlight=\"USA\"}}}}\n\nAs shown. {{{{cite:{b[:8]}}}}}"
    out = resolve_citations([text], sources)
    assert [(e["id"], e["number"], e["shown"]) for e in out] == [(a, 1, False), (b, 2, True)]


def test_a_file_lists_the_pages_cited_on_it_once_ascending():
    file_id = str(uuid.uuid4())
    sources = {file_id: "report.pdf"}
    text = (
        f"Churn was 4%. {{{{cite:{file_id[:8]} page=\"23\"}}}} "
        f"Margin fell. {{{{cite:{file_id[:8]} page=\"3\"}}}} "
        f"Again. {{{{cite:{file_id[:8]} page=\"23\"}}}}"
    )
    out = resolve_citations([text], sources, file_ids=[file_id], read_file_ids=[file_id])
    assert len(out) == 1
    assert out[0]["type"] == "file" and out[0]["title"] == "report.pdf"
    assert out[0]["pages"] == [3, 23]


def test_a_page_is_kept_only_on_a_file_the_agent_read():
    viz = str(uuid.uuid4())
    saved = str(uuid.uuid4())  # a sandbox run saved it; nothing read it
    sources = {viz: "Chart", saved: "out.pdf"}
    text = f"A. {{{{cite:{viz[:8]} page=\"2\"}}}} B. {{{{cite:{saved[:8]} page=\"4\"}}}}"
    out = resolve_citations([text], sources, file_ids=[saved], read_file_ids=[])
    assert [e["pages"] for e in out] == [[], []]
    assert [e["type"] for e in out] == ["visualization", "file"]


def test_a_file_read_under_several_ids_is_one_source():
    canonical, session_copy = str(uuid.uuid4()), str(uuid.uuid4())
    sources = {canonical: "deck.pdf"}
    text = f"A. {{{{cite:{canonical[:8]}}}}} B. {{{{cite:{session_copy[:8]} page=\"5\"}}}}"
    out = resolve_citations(
        [text], sources, file_ids=[canonical], aliases={session_copy: canonical}, read_file_ids=[canonical],
    )
    assert len(out) == 1
    assert out[0]["id"] == canonical
    assert out[0]["marker_ids"] == [canonical[:8], session_copy[:8]]
    assert out[0]["pages"] == [5]


def test_an_untitled_source_has_no_title_rather_than_an_empty_one():
    viz = str(uuid.uuid4())
    out = resolve_citations([f"A. {{{{cite:{viz[:8]}}}}}"], {viz: "  "})
    assert out[0]["title"] is None


def test_text_without_markers_lists_nothing():
    assert resolve_citations(["", None, "Plain answer."], _viz(2)) == []


def _system(**overrides) -> str:
    return PromptBuilderV3.build(PlannerInput(
        user_message="how many orders last month?",
        organization_name="Acme",
        organization_ai_analyst_name="Ada",
        **overrides,
    )).system


def test_a_request_without_citations_is_not_told_the_marker_grammar():
    """prompt.citations=false: the planner is asked for no marker at all —
    neither citations nor figures — on any surface that would otherwise cite."""
    assert "{{cite:" in _system() and "{{show:" in _system(), "precondition: the web report cites"
    for overrides in ({}, {"external_platform": "teams"}, {"external_platform": "google_chat"}):
        system = _system(citations_enabled=False, **overrides)
        assert "{{cite:" not in system, overrides
        assert "{{show:" not in system, overrides
        assert not cited_ids(system), overrides
