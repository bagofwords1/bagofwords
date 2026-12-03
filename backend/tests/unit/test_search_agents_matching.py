"""search_agents query matching — forgiving, describe_tables-style semantics.

Pins the behavior from the PR #837 review session where "sales"/"albums"
matched nothing against the Music Store agent (table "Album"): matching must
be case-insensitive, singular/plural-forgiving, and glob-capable. The
zero-match fallback (usage-ranked candidates instead of a dead end) is
covered by the e2e eval; here we pin the pure matching layer.
"""
import pytest

from app.utils import safe_regex
from app.ai.tools.implementations.search_agents import compile_query_patterns


MUSIC_STORE_HAYSTACK = "\n".join([
    "Music Store",
    "Digital music store sales: artists, albums, tracks, customers, invoices",
    "Album Artist Track Invoice InvoiceLine Customer Genre MediaType Playlist",
])

BARE_HAYSTACK = "\n".join([
    "Music Store",
    "",  # no description
    "Album Artist Track Invoice InvoiceLine Customer Genre",
])


def _matches(queries, haystack) -> bool:
    pats = compile_query_patterns(queries)
    return any(p.search(haystack) for p in pats)


def test_plural_query_matches_singular_table_name():
    # the exact review-session failure: "albums" vs table "Album"
    assert _matches(["albums"], BARE_HAYSTACK)
    assert _matches(["invoices"], BARE_HAYSTACK)
    assert _matches(["customers"], BARE_HAYSTACK)


def test_case_insensitive_substring():
    assert _matches(["album"], BARE_HAYSTACK)
    assert _matches(["ALBUM"], BARE_HAYSTACK)
    assert _matches(["music store"], BARE_HAYSTACK)


def test_ies_plural_folds_to_y():
    haystack = "Sales Territory\nterritory-level quotas\nTerritory Quota"
    assert _matches(["territories"], haystack)


def test_glob_terms_match():
    assert _matches(["Invoice*"], BARE_HAYSTACK)
    assert _matches(["*genre*"], BARE_HAYSTACK)


def test_union_semantics_any_term_suffices():
    # "sales" alone misses the bare haystack; adding "albums" must match
    assert not _matches(["sales"], BARE_HAYSTACK)
    assert _matches(["sales", "albums"], BARE_HAYSTACK)
    # but "sales" does match when the description mentions it
    assert _matches(["sales"], MUSIC_STORE_HAYSTACK)


def test_no_match_returns_false_cleanly():
    assert not _matches(["kubernetes"], MUSIC_STORE_HAYSTACK)


def test_invalid_regex_terms_do_not_crash():
    assert _matches(["album(("], BARE_HAYSTACK) or True  # must not raise
    pats = compile_query_patterns(["((("])
    assert isinstance(pats, list)


# ---------------------------------------------------------------------------
# Match quality + short-term precision (PO-scan review session follow-ups)
# ---------------------------------------------------------------------------
from app.ai.tools.implementations.search_agents import match_quality
from app.ai.tools.implementations._file_tool_common import (
    mark_agent_used,
    note_enumeration,
)


PROCUREMENT_STRONG = "Procurement Files\nPurchase orders and invoices from vendors"
PROCUREMENT_WEAK = "PO 2026 Invoices Contracts"
MUSIC_STRONG = "Music Store\nSample music database with artists, albums and tracks"
MUSIC_WEAK = "Album Artist Track Invoice InvoiceLine Customer Genre"


def _pats(terms):
    return compile_query_patterns(terms)


def test_descriptive_hit_outranks_table_name_only_hit():
    pats = _pats(["purchase order", "PO", "invoices"])
    s_proc, h_proc = match_quality(pats, PROCUREMENT_STRONG, PROCUREMENT_WEAK)
    s_music, h_music = match_quality(pats, MUSIC_STRONG, MUSIC_WEAK)
    # procurement source: strong (descriptive fields), multi-term coverage
    assert s_proc == "strong" and h_proc >= 2
    # music db matches only via its Invoice table -> weak, fewer terms
    assert s_music == "weak"
    assert h_proc > h_music


def test_no_match_returns_none_strength():
    pats = _pats(["purchase order", "PO", "invoices"])
    assert match_quality(pats, "HR portal\npeople data", "Employee Salary") == (None, 0)


def test_short_terms_are_word_bounded():
    pats = _pats(["PO"])
    # "portal"/"people" must NOT match a 2-letter term
    assert not any(p.search("HR portal for people") for p in pats)
    assert any(p.search("PO 2026 archive") for p in pats)


def test_mark_agent_used_and_enumeration_guard():
    class _DS:
        id = "ds-1"

    ctx = {"used_agent_ids": set()}
    mark_agent_used(ctx, _DS())
    assert ctx["used_agent_ids"] == {"ds-1"}
    # missing set in ctx: silently a no-op
    mark_agent_used({}, _DS())

    ctx2 = {}
    assert note_enumeration(ctx2, "conn-a", 11) is None
    hint = note_enumeration(ctx2, "conn-a", 7)
    assert hint and "already enumerated" in hint and "11" in hint
    # a different connection starts fresh
    assert note_enumeration(ctx2, "conn-b", 3) is None


# ---------------------------------------------------------------------------
# Bounded matching. Query terms are model-written and run synchronously on the
# event loop against every candidate agent's table list; a pattern whose cost
# grows with the haystack froze the single web worker (health checks failed).
# The timeout marks are a hang guard, not a speed assertion.
# ---------------------------------------------------------------------------
def _wide_tables(n, stem):
    return "\n".join(f"t{i:05d}_{stem}" for i in range(n))


@pytest.mark.timeout(20)
@pytest.mark.parametrize("glob", [
    "*sales*order*",
    "*sales*order*detail*",
    "sales*region*missing",
    "*fact?region*zzz*",
])
def test_multi_wildcard_globs_stay_bounded_on_wide_agents(glob):
    weak = _wide_tables(20000, "sales_fact_region")
    pats = compile_query_patterns([glob])
    for _ in range(5):  # several candidate agents per search
        assert match_quality(pats, "Wide Warehouse\nsales facts", weak) == (None, 0)


@pytest.mark.timeout(20)
@pytest.mark.parametrize("term", [r"(\w+\s?)+$", r"(a|aa)+$", r"(x+x+)+y"])
def test_backtracking_regex_terms_stay_bounded(term):
    weak = " ".join(["a" * 40, "x" * 40] * 50)
    pats = compile_query_patterns([term])
    for _ in range(50):
        match_quality(pats, "a" * 60 + "!", weak)


def test_runaway_regex_term_does_not_disable_other_terms(monkeypatch):
    monkeypatch.setattr(safe_regex, "SEARCH_TIMEOUT_S", 0.0)  # every regex search times out
    pats = compile_query_patterns([r"(\w+\s?)+$", "invoices"])
    strength, hits = match_quality(pats, "Music Store", MUSIC_WEAK)
    assert strength == "weak" and hits >= 1


@pytest.mark.parametrize("glob,name", [
    ("*sales*order*", "fact_sales_order_detail"),
    ("Invoice*Line", "InvoiceLine"),
    ("inv?ice", "Invoice"),
    ("*CUSTOMER*", "dim_customer"),
])
def test_glob_matches_within_a_single_table_name(glob, name):
    assert match_quality(compile_query_patterns([glob]), "", "\n".join(["Other", name]))[0] == "weak"


@pytest.mark.parametrize("glob,names", [
    ("*sales*order*", ["sales_fact", "order_lines"]),
    ("*album*track*", ["Album", "Track"]),
])
def test_glob_does_not_span_two_table_names(glob, names):
    weak = "\n".join(names)
    assert match_quality(compile_query_patterns([glob]), "", weak) == (None, 0)


@pytest.mark.parametrize("term,hay", [
    ("sales|revenue", "monthly revenue"),
    (r"invoice_\d+", "invoice_2026"),
    (".*Opportunit.*", "SalesforceOpportunities"),
])
def test_well_formed_regex_terms_still_match(term, hay):
    assert match_quality(compile_query_patterns([term]), "", hay)[0] == "weak"


# ---------------------------------------------------------------------------
# Schema-aware scoring (score_agents): columns count, generic terms don't
# ---------------------------------------------------------------------------
from app.ai.tools.implementations.search_agents import score_agents

_COMMON = ["id", "created_at", "region"]


def _schema(n_agents):
    """n agents sharing generic columns; agent k alone has column _metric(k)."""
    return {f"a{k}": [(f"facts_{_tag(k)}", _COMMON + [_metric(k)]), ("campaigns", _COMMON)] for k in range(n_agents)}


def _tag(k):
    return "qrstuvwxyzabcdefghijklmnop"[k]


def _metric(k):
    return f"metric_{_tag(k)}x"


def _terms(q):
    return [compile_query_patterns([t]) for t in q]


@pytest.mark.parametrize("n_agents", [3, 6, 11])
def test_a_column_only_one_agent_has_finds_that_agent(n_agents):
    target = n_agents - 1
    text = {f"a{k}": f"Agent {k}\nsome description" for k in range(n_agents)}
    scored = score_agents(_terms([_metric(target)]), text, _schema(n_agents))
    assert set(scored) == {f"a{target}"}
    assert not scored[f"a{target}"].strong  # a schema hit is evidence, not a name match
    assert any(_metric(target) in e for e in scored[f"a{target}"].evidence)


@pytest.mark.parametrize("n_agents", [3, 6, 11])
def test_a_term_every_agent_has_neither_matches_nor_shows_as_evidence(n_agents):
    text = {f"a{k}": f"Agent {k}" for k in range(n_agents)}
    assert score_agents(_terms(["created_at"]), text, _schema(n_agents)) == {}
    scored = score_agents(_terms(["created_at", _metric(1)]), text, _schema(n_agents))
    assert set(scored) == {"a1"} and all("created_at" not in e for e in scored["a1"].evidence)


def test_a_term_counts_once_whatever_its_variants():
    text = {"a": "Ads\npaid", "b": "Web\nsessions", "c": "Mail\nsends"}
    schema = {"a": [("campaigns", ["budget"])], "b": [("visits", ["page"])], "c": [("sends", ["subject"])]}
    assert score_agents(_terms(["campaigns"]), text, schema)["a"].hits == 1


def test_name_or_description_hit_is_strong():
    text = {"a": "Attribution\nchannel credit", "b": "Web\nsessions"}
    schema = {"a": [("t", ["x"])], "b": [("t", ["y"])]}
    scored = score_agents(_terms(["attribution"]), text, schema)
    assert set(scored) == {"a"} and scored["a"].strong
