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


def test_render_fills_hebrew_column_names():
    """Customer trace: {{סוכן}} and {{top1_לקוח}} stayed in every sample while
    {{rows_count}} was filled, and unknown_fields did not flag them."""
    facts = {"סוכן": "דודו גרידיש", "rows_count": 63, "top1_לקוח": "טיב טעם נתניה", "top1_פוטנציאל": 587863.19}
    fields = eng.merge_fields(facts, name=None, email="soh289@x.com")
    out = eng.render("שלום {{סוכן}}, {{rows_count}}: {{ top1_לקוח }} | {{top1_פוטנציאל}} {{חסר}}", fields)
    assert out == "שלום דודו גרידיש, 63: טיב טעם נתניה | 587,863.19 {{חסר}}"
    assert eng.unknown_fields("{{סוכן}} {{top1_לקוח}} {{חסר}}", list(facts)) == ["חסר"]
    assert eng.render("{{1abc}}", {"1abc": "x"}) == "{{1abc}}"   # still must start with a letter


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


# ── message checks ────────────────────────────────────────────────────────

def test_a_written_message_passes_whatever_numbers_it_contains():
    """No per-message number or name check: arithmetic like 73% or a gap of
    $3,536 is not held back."""
    checks = eng.run_checks(subject="Your quota", body="You're at 73% of target; $3,536 to go in the next 30 days.",
                            reachable=True)
    assert eng.checks_ok(checks)
    assert {c["name"] for c in checks} == {"content", "file", "reachable"}


def test_an_unreachable_person_or_a_missing_file_fails_with_the_reason():
    checks = eng.run_checks(subject="s", body="b", reachable=False)
    assert {c["name"] for c in checks if not c["ok"]} == {"reachable"}
    assert eng.first_failure(checks) == "No channel reaches this person"
    assert eng.first_failure(eng.run_checks(subject="s", body="b", reachable=True, files_ok=False)) \
        == "The attachment could not be made"
    assert eng.first_failure(eng.run_checks(subject="s", body="b", reachable=True)) is None


# ── run warnings (the auto-send guard) ────────────────────────────────────

LAST = {"to_send": 1000, "total": 1020, "not_sent": 20, "columns": ["email", "quota", "closed_won"]}


def test_a_run_like_the_last_send_has_no_warnings():
    now = {"to_send": 1080, "total": 1100, "not_sent": 20, "columns": ["email", "quota", "closed_won", "region"]}
    assert eng.run_warnings(now, LAST) == []
    assert eng.run_warnings(now, None) == []          # first send: nothing to compare with


@pytest.mark.parametrize("now, code", [
    ({"to_send": 3900, "total": 3920, "not_sent": 20, "columns": LAST["columns"]}, "recipients_changed"),
    ({"to_send": 850, "total": 870, "not_sent": 20, "columns": LAST["columns"]}, "recipients_changed"),
    ({"to_send": 1000, "total": 1020, "not_sent": 20, "columns": ["email", "quota"]}, "columns_changed"),
    ({"to_send": 1000, "total": 1400, "not_sent": 400, "columns": LAST["columns"]}, "not_sent_jump"),
])
def test_a_run_that_looks_different_from_the_last_send_is_warned(now, code):
    assert code in [w["code"] for w in eng.run_warnings(now, LAST)]


def test_empty_shared_data_and_unmatched_details_are_warned_even_on_a_first_send():
    now = {"to_send": 10, "total": 10, "not_sent": 0, "columns": [], "empty_shared": ["Team KPIs"],
           "unmatched_details": ["Open deals"]}
    texts = [w["text"] for w in eng.run_warnings(now, None)]
    assert texts == ["The shared data “Team KPIs” is empty", "The details “Open deals” matched no one"]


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
    checks = eng.run_checks(subject="", body="  ", reachable=True)
    assert not eng.checks_ok(checks)
    assert any(c["name"] == "content" and not c["ok"] for c in checks)


def test_no_checks_is_not_a_pass():
    assert not eng.checks_ok([])
    assert not eng.checks_ok(None)


def test_a_failed_or_empty_sample_is_not_usable():
    ok = [{"name": "content", "ok": True}]
    assert eng.sample_usable("drafted", "S", "Body", ok)
    assert not eng.sample_usable("failed", "S", "Body", ok)
    assert not eng.sample_usable("pending", None, None, [])
    assert not eng.sample_usable("drafted", "S", "   ", ok)


def test_model_failures_get_a_short_reason():
    assert "not available" in eng.llm_failure_reason(Exception("Error code: 404 - not_found_error model: x"))
    assert "API key" in eng.llm_failure_reason(Exception("Error code: 401 authentication_error"))
    assert "busy" in eng.llm_failure_reason(Exception("Error code: 429 rate_limit_error"))
    assert eng.llm_failure_reason(Exception("boom")).startswith("The model call failed")


# ── WhatsApp ─────────────────────────────────────────────────────────────

def test_whatsapp_window_is_open_for_a_day_after_their_last_message():
    from datetime import datetime, timedelta
    now = datetime(2026, 3, 1, 12, 0)
    assert eng.in_whatsapp_window(now - timedelta(hours=1), now)
    assert eng.in_whatsapp_window(now - timedelta(hours=23, minutes=59), now)
    assert not eng.in_whatsapp_window(now - timedelta(hours=24, minutes=1), now)
    assert not eng.in_whatsapp_window(None, now)


@pytest.mark.parametrize("rows", [2, 7])
def test_whatsapp_text_turns_a_table_into_one_line_per_row(rows):
    table = eng.markdown_table([{"client": f"C{i}", "amount": i * 100} for i in range(rows)])
    text = eng.whatsapp_text("Your **month**", f"Hi **Dana**\n\n{table}")
    assert "|" not in text and "---" not in text and "**" not in text
    assert text.startswith("*Your month*")
    assert "*Dana*" in text
    for i in range(rows):
        assert any(f"C{i}" in line and str(i * 100) in line for line in text.splitlines())


def test_whatsapp_text_fits_whatsapps_limit():
    text = eng.whatsapp_text("S", "x" * 10_000)
    assert len(text) <= eng.WHATSAPP_MAX_CHARS


RLM = "\u200f"
HEBREW_BODY = (
    "שלום דנה,\n"
    "נמצאו אצלך 12 הזדמנויות מעל 10,000 ₪.\n"
    "- לקוח לדוגמה א · מוצר AB12 · 53,925 ₪\n"
    "- לקוח לדוגמה ב · נייר צילום · 18,400 ₪"
)


def test_whatsapp_text_starts_every_hebrew_line_right_to_left():
    text = eng.whatsapp_text("[Test] הזדמנויות", HEBREW_BODY)
    lines = [line for line in text.split("\n") if line.strip()]
    assert len(lines) == 5
    assert all(line.startswith(RLM) for line in lines)
    assert lines[0] == f"{RLM}*[Test] הזדמנויות*"


def test_whatsapp_text_keeps_hebrew_list_items_off_whatsapps_left_to_right_list():
    text = eng.whatsapp_text("הזדמנויות", HEBREW_BODY)
    items = [line for line in text.split("\n") if "לקוח" in line]
    assert items == [
        f"{RLM}• לקוח לדוגמה א {RLM}·{RLM} מוצר AB12 {RLM}·{RLM} 53,925 ₪",
        f"{RLM}• לקוח לדוגמה ב {RLM}·{RLM} נייר צילום {RLM}·{RLM} 18,400 ₪",
    ]
    assert not any(line.lstrip(RLM).startswith("- ") for line in text.split("\n"))


def test_whatsapp_text_leaves_an_english_line_in_a_hebrew_message_as_is():
    footer = "— Test of the weekly update as user42"
    text = eng.whatsapp_text("הזדמנויות", f"{HEBREW_BODY}\n\n{footer}")
    assert text.split("\n")[-1] == footer


def test_whatsapp_text_leaves_an_english_message_as_is():
    text = eng.whatsapp_text("Your month", "Hi Dana\n- one · two\n- three")
    assert RLM not in text
    assert text == "*Your month*\n\nHi Dana\n- one · two\n- three"


def test_whatsapp_text_fits_whatsapps_limit_in_hebrew():
    text = eng.whatsapp_text("ש", "\n".join(["- שורה · 1"] * 2_000))
    assert len(text) <= eng.WHATSAPP_MAX_CHARS


@pytest.mark.parametrize("days,expected", [(3, 3), (None, 7), ("x", 7), (0, 1), (90, 30), (True, 7)])
def test_whatsapp_wait_follows_the_setting_within_one_to_thirty_days(days, expected):
    assert eng.whatsapp_wait(days).days == expected


def test_channel_counts_count_messages_per_channel_not_people():
    from datetime import datetime
    early, late = datetime(2026, 3, 1), datetime(2026, 3, 8)
    rows = [
        ({"in_app": {"status": "sent"}, "whatsapp": {"status": "sent"}}, None),
        ({"in_app": {"status": "sent"}, "whatsapp": {"status": "queued"}}, early),
        ({"in_app": {"status": "sent"}, "whatsapp": {"status": "queued"}}, late),
        ({"whatsapp": {"status": "expired"}, "email": {"status": "sent"}}, None),
        ({"whatsapp": {"status": "replaced"}, "email": {"status": "failed", "error": "x"}}, None),
    ]
    c = eng.channel_counts(rows)
    assert c["in_app"] == {"sent": 3, "queued": 0, "failed": 0, "expired": 0, "until": None}
    assert c["whatsapp"] == {"sent": 1, "queued": 2, "failed": 0, "expired": 1, "until": late.isoformat()}
    assert c["email"]["sent"] == 1 and c["email"]["failed"] == 1


L, R = "\u200e", "\u200f"


@pytest.mark.parametrize("text, expected", [
    ("פער: -36", f"פער: {L}-36{R}"),
    ("פער: -1,250.75", f"פער: {L}-1,250.75{R}"),
    ("פער: **-36%**.", f"פער: **{L}-36%{R}**."),
    ("פער: (-₪36), ₪-5", f"פער: ({L}-₪36{R}), {L}₪-5{R}"),
    ("פער: \u221236", f"פער: {L}\u221236{R}"),
    ("פער:\n-36", f"פער:\n{L}-36{R}"),
    # A line that opens with the number still starts right to left.
    ("-5 יחידות", f"{R}{L}-5{R} יחידות"),
    ("קבוצה | פער\n--- | ---\nא | -36", f"קבוצה | פער\n--- | ---\nא | {L}-36{R}"),
])
def test_the_minus_stays_left_of_a_negative_number_in_hebrew(text, expected):
    assert eng.keep_minus_left(text) == expected
    assert eng.keep_minus_left(expected) == expected, "marked once"


@pytest.mark.parametrize("text", [
    "Gap: -36", "", "גדל ב-36", "טווח 10-20", "תאריך 2026-12-28", "טלפון 03-5551234", "- 5 יחידות",
    "שלום\nGap: -36 packs",
])
def test_other_hyphens_and_left_to_right_lines_are_left_alone(text):
    assert eng.keep_minus_left(text) == text


def test_whatsapp_text_keeps_the_minus_marks():
    text = eng.whatsapp_text("עדכון", eng.keep_minus_left("קבוצה | פער\nא | -36\nפער: -1.75"))
    assert f"{L}-36{R}" in text and f"{L}-1.75{R}" in text
