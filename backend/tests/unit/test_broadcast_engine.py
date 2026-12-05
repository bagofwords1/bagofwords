"""Pure helpers behind broadcasts (app/services/broadcast_engine.py): merge
fields, sample picking, and the code checks that stand between a written
draft and a send (every number must come from that person's data; no other
recipient may be named)."""
from datetime import datetime

import pytest

from app.services import broadcast_engine as eng


# ── matching keys ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("a,b", [("Dana@X.com ", "dana@x.com"), (12, 12.0), ("A-7", "a-7")])
def test_keys_match_regardless_of_case_whitespace_and_int_float(a, b):
    assert eng.key_of(a) == eng.key_of(b)


@pytest.mark.parametrize("v,expected", [("false", False), ("No", False), ("0", False), ("", False), (None, False),
                                         ("yes", True), ("TRUE", True), (1, True), (0, False)])
def test_send_column_values(v, expected):
    assert eng.truthy(v) is expected


# ── merge fields ──────────────────────────────────────────────────────────

def test_render_fills_known_fields_case_insensitively_and_keeps_unknown_visible():
    fields = eng.merge_fields({"Quota": 120000, "closed_won": 108000.0}, name="Dana Levi", email="d@x.com")
    out = eng.render("Hi {{first_name}}: {{ closed_won }} of {{QUOTA}} {{missing}}", fields)
    assert out == "Hi Dana: 108,000 of 120,000 {{missing}}"
    assert eng.unknown_fields("{{quota}} {{missing}} {{ai}}", ["Quota"]) == ["missing"]


def test_the_ai_slot_takes_the_written_text_and_no_template_means_only_ai_text():
    assert eng.render("Hello\n{{ai}}\nBye", {}, ai_text="middle") == "Hello\nmiddle\nBye"
    assert eng.render("", {}, ai_text="all of it") == "all of it"


@pytest.mark.parametrize("name,email,expected", [("Omar Haddad", None, "Omar"), (None, "maria.lopez@x.com", "Maria"),
                                                 ("", "j_doe@x.com", "J"), (None, None, "")])
def test_first_name_falls_back_to_the_email(name, email, expected):
    assert eng.first_name(name, email) == expected


@pytest.mark.parametrize("cols,expected", [(["email", "rep_name", "quota"], "rep_name"), (["Full_Name", "x"], "Full_Name"),
                                            (["email", "region_name"], None), (["email", "quota"], None)])
def test_name_column_detection(cols, expected):
    assert eng.name_column(cols) == expected


# ── samples ───────────────────────────────────────────────────────────────

def test_samples_cover_top_median_bottom_and_an_edge_row():
    rows = [{"email": f"r{i}@x", "attain": v} for i, v in enumerate([50, 120, 0, 90, 70, 101])]
    picked = dict((label, i) for i, label in eng.pick_samples(rows, "email"))
    assert rows[picked["top"]]["attain"] == 120
    assert rows[picked["bottom"]]["attain"] == 0
    assert "median" in picked
    assert len({i for i, _ in eng.pick_samples(rows, "email")}) == len(eng.pick_samples(rows, "email")) <= eng.SAMPLE_COUNT


def test_samples_with_fewer_rows_than_the_sample_count_take_them_all_once():
    rows = [{"email": "a@x", "v": 1}, {"email": "b@x", "v": 2}]
    assert sorted(i for i, _ in eng.pick_samples(rows, "email")) == [0, 1]
    assert eng.pick_samples([], "email") == []


# ── number check ──────────────────────────────────────────────────────────

FACTS = {"quota": 120000, "closed_won": 138500, "attainment": 1.154, "team_avg": 0.85, "rank": 1}


@pytest.mark.parametrize("text", [
    "You closed $138,500 against a $120,000 quota.",
    "That is 115% of quota (team 85%).",          # percentages of fractions, rounded
    "About 138.5k closed.",                         # k suffix, rounded
    "You are #1, in 2026, top 3.",                  # small counts and years are fine
    "Updated 2026-03-31 at 08:00.",                 # dates and times are not facts
])
def test_numbers_from_the_persons_row_pass(text):
    assert eng.check_numbers(text, eng.allowed_numbers(FACTS)) == []


@pytest.mark.parametrize("text,bad", [
    ("You closed $140,200.", "$140,200"),
    ("Omar is at 88,000.", "88,000"),
    ("That is 97% of quota.", "97%"),
    ("About 2.4M in pipeline.", "2.4M"),
])
def test_a_number_not_in_the_persons_data_is_reported(text, bad):
    found = eng.check_numbers(text, eng.allowed_numbers(FACTS))
    assert any(bad.replace("$", "") in f for f in found), found


def test_numbers_from_detail_rows_shared_tables_and_the_authors_text_are_allowed():
    allowed = eng.allowed_numbers(FACTS, [{"deal": "Acme", "amount": 42000}], [{"team_total": 910000}], "Target is 95,000")
    assert eng.check_numbers("Acme 42,000; team 910,000; target 95,000", allowed) == []


# ── leakage check ─────────────────────────────────────────────────────────

def test_another_recipients_name_is_leakage_but_ones_own_and_substrings_are_not():
    others = ["Omar Haddad", "Li", "dana.levi@x.com"]
    assert eng.check_leakage("Great job, ahead of Omar Haddad!", others, set()) == ["Omar Haddad"]
    # Too short to judge, a substring of another word, own name.
    assert eng.check_leakage("Lisa and Omar Haddadi", others, set()) == []
    assert eng.check_leakage("Omar Haddad leads the shared board", others, {"omar haddad"}) == []


def test_run_checks_flags_a_draft_that_quotes_another_persons_figures():
    checks = eng.run_checks(subject="Your quota", body="You hit 138,500. Omar Haddad hit 88,000.",
                            facts=FACTS, detail_rows={}, shared={}, author_text="", other_names=["Omar Haddad"],
                            own_names=["Dana Levi"], reachable=True)
    failed = {c["name"] for c in checks if not c["ok"]}
    assert failed == {"numbers", "leakage"}
    assert not eng.checks_ok(checks)
    clean = eng.run_checks(subject="Your quota", body="You hit 138,500 of 120,000.", facts=FACTS, detail_rows={},
                           shared={}, author_text="", other_names=["Omar Haddad"], own_names=["Dana Levi"], reachable=True)
    assert eng.checks_ok(clean)


def test_an_unreachable_person_fails_the_reachable_check():
    checks = eng.run_checks(subject="s", body="b", facts={}, detail_rows={}, shared={}, author_text="",
                            other_names=[], own_names=[], reachable=False)
    assert {c["name"] for c in checks if not c["ok"]} == {"reachable"}


# ── model reply ───────────────────────────────────────────────────────────

def test_parse_reply_needs_a_body():
    assert eng.parse_reply('{"subject": "S", "body": "Hello", "short_body": "Hi"}') == {"subject": "S", "body": "Hello", "short_body": "Hi"}
    assert eng.parse_reply('```json\n{"body": "x"}\n```')["body"] == "x"
    assert eng.parse_reply('{"subject": "S", "body": "  "}') is None
    assert eng.parse_reply("not json") is None


# ── send window ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("window,hour,inside", [("08-18", 8, True), ("08-18", 18, False), ("22-06", 23, True),
                                                ("22-06", 3, True), ("22-06", 12, False), ("", 3, True), ("junk", 3, True)])
def test_send_window_in_utc_hours(window, hour, inside):
    assert eng.in_send_window(window, datetime(2026, 1, 5, hour, 30)) is inside


# ── previews ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("body,expected", [
    ("Hi rep1,\n\nKickoff is Monday at 9.", "Kickoff is Monday at 9."),
    ("Team:\nNumbers are in.", "Numbers are in."),
    ("You closed 138,500 this quarter, well ahead of plan,\nmore", "You closed 138,500 this quarter, well ahead of plan,"),
    ("Hi Dana,", "Hi Dana,"),          # nothing after the greeting: keep it
    ("", ""), (None, ""),
])
def test_preview_line_skips_a_salutation(body, expected):
    assert eng.preview_line(body) == expected


def test_an_empty_message_fails_the_content_check():
    checks = eng.run_checks(subject="", body="  ", facts={}, detail_rows={}, shared={}, author_text="",
                            other_names=[], own_names=[], reachable=True)
    assert not eng.checks_ok(checks)
    assert any(c["name"] == "content" and not c["ok"] for c in checks)


def test_no_checks_is_not_a_pass():
    assert not eng.checks_ok([])
    assert not eng.checks_ok(None)


def test_a_failed_or_empty_sample_is_not_usable():
    ok = [{"name": "numbers", "ok": True}]
    assert eng.sample_usable("drafted", "S", "Body", ok)
    assert eng.sample_usable("flagged", "S", "Body", ok)
    assert not eng.sample_usable("failed", "S", "Body", ok)
    assert not eng.sample_usable("pending", None, None, [])
    assert not eng.sample_usable("drafted", "S", "   ", ok)


def test_model_failures_get_a_short_reason():
    assert "not available" in eng.llm_failure_reason(Exception("Error code: 404 - not_found_error model: x"))
    assert "API key" in eng.llm_failure_reason(Exception("Error code: 401 authentication_error"))
    assert "busy" in eng.llm_failure_reason(Exception("Error code: 429 rate_limit_error"))
    assert eng.llm_failure_reason(Exception("boom")).startswith("The model call failed")
