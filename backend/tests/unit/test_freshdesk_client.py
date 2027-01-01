"""Freshdesk client against a mock of the documented REST API on a real socket.

Expected values are computed from the mock's own records, so a number here is
what an analyst counting in Freshdesk would get, not what the client returned.
"""
import copy
import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.data_sources.clients import freshdesk_client as fc
from app.schemas.data_sources.configs import FreshdeskConfig, FreshdeskCredentials, freshdesk_subdomain

_MOCK = Path(__file__).resolve().parents[3] / "tools" / "freshdesk" / "mock_server.py"
ADA, BOB = "adaKey1234567890abcd", "bobKey1234567890abcd"


@pytest.fixture(scope="session")
def freshdesk_server():
    spec = importlib.util.spec_from_file_location("freshdesk_mock", _MOCK)
    mock = importlib.util.module_from_spec(spec)
    sys.modules["freshdesk_mock"] = mock
    spec.loader.exec_module(mock)
    server = mock.serve(0)
    yield mock, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def freshdesk(freshdesk_server, monkeypatch):
    mock, url = freshdesk_server
    monkeypatch.setenv("BOW_FRESHDESK_BASE_URL", url)
    monkeypatch.setattr(fc, "_sleep", lambda s: None)
    mock.reset()
    fc.clear_cache()
    yield mock
    fc.clear_cache()


def client(key=ADA, own=False, **kw):
    c = fc.FreshdeskClient(subdomain="acme", api_key=key, **kw)
    if own:
        c.credential_identity = "user"
    return c


def query(c=None, **spec):
    return (c or client()).execute_query(json.dumps(spec))


def days_ago(mock, n):
    return mock.STATE["now"] - timedelta(days=n)


def created(t):
    return datetime.fromisoformat(t["created_at"].replace("Z", "+00:00"))


def calls(mock, method="GET", path=None):
    return [c for c in mock.LOG if c[0] == method and (path is None or c[1] == "/api/v2" + path)]


def notice(df):
    return df.attrs.get("bow_notice") or ""


# ── Address, credentials, connection test ──────────────────────────────────

@pytest.mark.parametrize("typed", ["acme", "ACME", " acme.freshdesk.com ", "https://acme.freshdesk.com/a/tickets/filters/x"])
def test_any_form_of_the_account_address_names_the_account(typed):
    assert FreshdeskConfig(subdomain=typed).subdomain == "acme"


@pytest.mark.parametrize("typed", ["", "support.acme.com", "acme.freshdesk.com.evil.test", "acme@evil.test", "evil.test#",
                                   "acme:8080", "127.0.0.1"])
def test_an_address_that_could_send_the_key_elsewhere_is_refused(typed):
    with pytest.raises(ValueError):
        freshdesk_subdomain(typed)
    with pytest.raises(ValueError):
        fc.FreshdeskClient(subdomain=typed, api_key=ADA)


def test_the_key_goes_to_the_accounts_own_host_over_https(monkeypatch):
    monkeypatch.delenv("BOW_FRESHDESK_BASE_URL", raising=False)
    assert client()._api == "https://acme.freshdesk.com/api/v2"


def test_a_credential_error_never_shows_the_key():
    with pytest.raises(ValueError) as exc:
        FreshdeskCredentials(api_key="secret key with spaces")
    assert "secret key" not in str(exc.value)


def test_connection_test_names_the_agent(freshdesk):
    result = client(BOB).test_connection()
    assert result["success"] and result["details"]["identity"] == "bob@example.com"


@pytest.mark.parametrize("status,refused", [(401, True), (403, False), (404, False), (500, False), (302, False)])
def test_connection_test_explains_a_failure(freshdesk, status, refused):
    freshdesk.STATE["fail_next"] = [status]
    result = client().test_connection()
    assert result["success"] is False and result["message"]
    assert (result.get("login_refused") == "rejected") is refused


# ── Tickets: complete, or it says so ───────────────────────────────────────

def test_a_period_returns_every_ticket_created_in_it(freshdesk):
    since, before = days_ago(freshdesk, 90), days_ago(freshdesk, 10)
    df = query(table="tickets", created_since=since.isoformat(), created_before=before.isoformat(), fields=["id", "created_at"])
    expected = {t["id"] for t in freshdesk.TICKETS.values() if since <= created(t) < before}
    assert len(expected) > 200 and set(df["id"]) == expected and len(df) == len(expected)
    assert not notice(df)


def test_without_a_period_the_30_day_window_is_said(freshdesk):
    df = query(table="tickets", fields=["id"])
    assert set(df["id"]) == {t["id"] for t in freshdesk.TICKETS.values() if created(t) >= days_ago(freshdesk, 30)}
    assert "30 days" in notice(df)


def test_a_period_reaching_the_archive_is_said(freshdesk):
    df = query(table="tickets", created_since=days_ago(freshdesk, 400).isoformat(), fields=["id"])
    assert set(df["id"]) == set(freshdesk.TICKETS) and "archived" in notice(df)


def test_updated_since_finds_old_tickets_with_new_activity(freshdesk):
    df = query(table="tickets", updated_since=days_ago(freshdesk, 5).isoformat(), fields=["id"])
    assert 500 in set(df["id"])


def test_a_result_cut_by_the_limit_is_said_and_a_full_one_is_not(freshdesk):
    since = days_ago(freshdesk, 30).isoformat()
    full = query(table="tickets", created_since=since, fields=["id"])
    assert not notice(full)
    assert not notice(query(table="tickets", created_since=since, fields=["id"], limit=len(full)))
    cut = query(table="tickets", created_since=since, fields=["id"], limit=len(full) - 1)
    assert len(cut) == len(full) - 1 and "more match" in notice(cut)
    capped = query(client(max_rows=7), table="tickets", created_since=since, fields=["id"], limit=5000)
    assert len(capped) == 7 and "more match" in notice(capped)


def test_more_pages_than_freshdesk_serves_is_refused_not_shortened(freshdesk, monkeypatch):
    monkeypatch.setattr(fc, "MAX_PAGES", 2)
    c = client()
    c.max_rows = 5000
    with pytest.raises(fc.FreshdeskError, match="partial"):
        query(c, table="tickets", created_since=days_ago(freshdesk, 119).isoformat(), fields=["id"])


def test_labels_and_names_are_resolved_custom_status_included(freshdesk):
    df = query(table="tickets", created_since=days_ago(freshdesk, 60).isoformat(),
               fields=["id", "status", "priority", "group_name", "agent_name", "cf_region", "cf_seats", "tags"])
    assert "Waiting on Vendor" in set(df["status"])
    for row in df.head(50).to_dict("records"):
        t = freshdesk.TICKETS[row["id"]]
        assert row["status"] == freshdesk.STATUS_CHOICES[str(t["status"])][0]
        assert row["group_name"] == freshdesk.GROUPS.get(t["group_id"])
        assert row["agent_name"] == freshdesk.AGENT_NAMES.get(t["responder_id"])
        assert (row["cf_region"], row["cf_seats"]) == (t["custom_fields"]["cf_region"], t["custom_fields"]["cf_seats"])
        assert (row["tags"] or "") == ", ".join(t["tags"])


def test_filters_match_labels_lists_tags_and_blanks(freshdesk):
    since = days_ago(freshdesk, 60)
    pool = [t for t in freshdesk.TICKETS.values() if created(t) >= since]

    def ids(**filters):
        return set(query(table="tickets", created_since=since.isoformat(), fields=["id"], filters=filters)["id"])
    assert ids(status=["open", "Pending"], cf_region="EU") == {
        t["id"] for t in pool if t["status"] in (2, 3) and t["custom_fields"]["cf_region"] == "EU"}
    assert ids(tags="vip") == {t["id"] for t in pool if "vip" in t["tags"]}
    assert ids(agent_id=None) == {t["id"] for t in pool if t["responder_id"] is None}
    assert ids(group_name="Billing", priority=4) == {t["id"] for t in pool if t["group_id"] == 21 and t["priority"] == 4}


def test_times_support_resolution_analysis_and_ids_stay_whole(freshdesk):
    df = query(table="tickets", created_since=days_ago(freshdesk, 60).isoformat(),
               fields=["id", "agent_id", "created_at", "resolved_at"])
    solved = df[df["resolved_at"].notna()]
    hours = (solved["resolved_at"] - solved["created_at"]).dt.total_seconds() / 3600
    assert len(solved) and (hours > 0).all()
    assert df["agent_id"].isna().any() and str(df["agent_id"].dtype) == "Int64"


def test_paid_extras_are_requested_only_when_needed(freshdesk):
    since = days_ago(freshdesk, 5).isoformat()
    query(table="tickets", created_since=since, fields=["id", "status"])
    assert "include" not in calls(freshdesk, path="/tickets")[-1][2]
    query(table="tickets", created_since=since, fields=["id", "resolved_at"])
    assert calls(freshdesk, path="/tickets")[-1][2]["include"] == "stats"
    df = query(table="tickets", created_since=since)
    assert "description_text" not in df.columns
    df = query(table="tickets", created_since=since, fields=["description_text"])
    assert df["description_text"].str.startswith("Details").all()


def test_an_agent_who_may_not_list_agents_is_told_why_names_are_blank(freshdesk):
    df = query(client(BOB), table="tickets", created_since=days_ago(freshdesk, 5).isoformat(), fields=["id", "agent_name"])
    assert len(df) and df["agent_name"].isna().all() and "agent_name is blank" in notice(df)
    with pytest.raises(fc.FreshdeskError):
        query(client(BOB), table="agents")


# ── Search ─────────────────────────────────────────────────────────────────

def test_a_search_returns_every_match_across_pages(freshdesk):
    df = query(table="tickets", query="priority:4 AND type:'Refund'", fields=["id"])
    expected = {t["id"] for t in freshdesk.TICKETS.values() if t["priority"] == 4 and t["type"] == "Refund"}
    assert len(expected) > 30 and set(df["id"]) == expected


def test_a_search_above_freshdesks_cap_is_refused_unless_few_rows_were_asked(freshdesk):
    with pytest.raises(fc.FreshdeskError, match=str(len(freshdesk.TICKETS))):
        query(table="tickets", query="priority:>1")
    with pytest.raises(fc.FreshdeskError):        # a filter over a capped search could miss matches
        query(table="tickets", query="priority:>1", filters={"type": "Refund"}, limit=5)
    df = query(table="tickets", query="priority:>1", limit=5)
    assert len(df) == 5 and "more match" in notice(df)


def test_time_columns_are_not_blanked_by_a_search(freshdesk):
    assert "resolved_at" not in query(table="tickets", query="status:4", limit=3).columns
    with pytest.raises(fc.FreshdeskError, match="resolved_at"):
        query(table="tickets", query="status:4", fields=["id", "resolved_at"])


# ── Specs that must not be answered with something else ────────────────────

@pytest.mark.parametrize("spec", [
    "SELECT * FROM tickets", {}, {"table": "secrets"}, {"table": "tickets", "created_after": "2026-01-01"},
    {"table": "tickets", "created_since": "last month"}, {"table": "tickets", "fields": ["nope"]},
    {"table": "tickets", "filters": {"nope": 1}}, {"table": "tickets", "filters": {"status": "Opne"}},
    {"table": "tickets", "created_before": "2026-01-01"}, {"table": "tickets", "limit": 0},
    {"table": "tickets", "query": "status:2", "created_since": "2026-01-01"}, {"table": "tickets", "query": 'type:"x"'},
    {"table": "tickets", "query": "status:2 AND (" }, {"table": "conversations", "ticket_ids": ["1/../2"]},
    {"table": "conversations", "ticket_ids": [1], "created_since": "2026-01-01"}, {"table": "groups", "status": "x"},
])
def test_a_spec_that_cannot_be_honoured_is_an_error(freshdesk, spec):
    with pytest.raises(fc.FreshdeskError):
        client().execute_query(spec if isinstance(spec, str) else json.dumps(spec))


def test_queries_only_read(freshdesk):
    for table in client().tables:
        try:
            query(table=table, **({"ticket_ids": [1]} if table == "conversations" else {}))
        except fc.FreshdeskError:
            pass
    assert {c[0] for c in freshdesk.LOG} == {"GET"}


# ── Other tables ───────────────────────────────────────────────────────────

def test_conversations_of_live_and_archived_tickets(freshdesk):
    df = query(table="conversations", ticket_ids=[1, 900])
    assert set(df["ticket_id"]) == {1, 900} and len(df) == 6
    assert set(df["kind"]) == {"Reply", "Note"} and df["private"].sum() == 2


def test_conversations_over_too_many_tickets_are_refused_before_reading_them(freshdesk):
    with pytest.raises(fc.FreshdeskError, match="ticket_ids"):
        query(table="conversations", created_since=days_ago(freshdesk, 60).isoformat())
    assert not [c for c in freshdesk.LOG if c[1].endswith("/conversations")]


def test_time_entries_sum_in_hours(freshdesk):
    df = query(table="time_entries", billable=True)
    assert set(df["billable"]) == {True} and df["hours"].sum() == 5 * 1.5


def test_satisfaction_ratings_have_labels(freshdesk):
    df = query(table="satisfaction_ratings", created_since=days_ago(freshdesk, 10).isoformat())
    assert dict(zip(df["ticket_id"], df["rating"])) == {418: "Extremely happy", 413: "Unhappy"}


def test_the_newer_surveys_are_read_to_the_last_page_on_our_host_only(freshdesk):
    freshdesk.STATE["new_csat"] = True
    df = query(table="survey_answers")
    assert len(df) == 4 and set(df["ticket_id"]) == {417, 418}
    assert set(df.loc[df["question_id"] == "Q_1", "answer"]) == {"5", "4"}


def test_reference_tables(freshdesk):
    assert set(query(table="agents")["name"]) == set(freshdesk.AGENT_NAMES.values())
    assert set(query(table="companies", filters={"domains": "contoso.example"})["name"]) == {"Contoso"}
    assert list(query(table="contacts", company_id=31)["email"]) == ["dana@example.com"]
    assert query(table="products").empty
    assert "cf_region" in set(query(table="ticket_fields", filters={"custom": True})["name"])


# ── Schema ─────────────────────────────────────────────────────────────────

def test_the_schema_has_the_accounts_custom_fields_and_joins(freshdesk):
    tickets = next(t for t in client().get_schemas() if t.name == "tickets")
    assert {"cf_region": "str", "cf_seats": "int"}.items() <= {c.name: c.dtype for c in tickets.columns}.items()
    assert {(f.column.name, f.references_name) for f in tickets.fks} >= {("agent_id", "agents"), ("company_id", "companies")}
    only = client(tables="tickets, groups")
    assert [t.name for t in only.get_schemas()] == ["tickets", "groups"]
    with pytest.raises(fc.FreshdeskError):
        query(only, table="contacts")


# ── Rate limit and failures ────────────────────────────────────────────────

def test_a_read_waits_out_the_rate_limit_and_a_long_wait_is_an_error(freshdesk):
    freshdesk.STATE["rate_limit_next"] = 2
    assert len(query(table="groups")) == 2
    freshdesk.STATE.update(rate_limit_next=1, retry_after=3000)
    with pytest.raises(fc.FreshdeskError, match="rate limit"):
        query(table="groups")


# ── Tools ──────────────────────────────────────────────────────────────────

WRITES = {
    "add_private_note": {"ticket_id": 1, "body": "note"},
    "update_ticket": {"ticket_id": 1, "status": "Resolved"},
    "reply_to_ticket": {"ticket_id": 1, "body": "hi"},
    "create_ticket": {"requester_email": "new@example.com", "subject": "s", "description": "d"},
}


def run(c, tool, **args):
    return c.call_tool(tool, args)


def writes(mock):
    return [c for c in mock.LOG if c[0] != "GET"]


def test_every_write_starts_off_asks_and_needs_the_persons_own_key():
    by_name = {a.name: a for a in fc.FRESHDESK_ACTIONS}
    changing = {n for n, a in by_name.items() if a.effect != "read"}
    assert changing == set(WRITES)
    for name in changing:
        assert by_name[name].defaults() == (False, "ask") and by_name[name].own_credentials_only
        assert by_name[name].preview(WRITES[name])
    assert {by_name[n].effect for n in ("reply_to_ticket", "create_ticket")} == {"external"}


@pytest.mark.parametrize("tool", list(WRITES))
def test_a_write_with_the_shared_key_never_reaches_freshdesk(freshdesk, tool):
    result = run(client(), tool, **WRITES[tool])
    assert result["success"] is False and result["error_code"] == "refused" and "own" in result["error"]
    assert freshdesk.LOG == []


def test_a_note_is_private_and_its_text_is_not_markup(freshdesk):
    result = run(client(BOB, own=True), "add_private_note", ticket_id=1, body="<b>hi</b> & bye\nline 2")
    assert result["success"], result
    (method, path, _, key, body), = writes(freshdesk)
    assert (method, path, key) == ("POST", "/api/v2/tickets/1/notes", BOB)
    assert body == {"body": "&lt;b&gt;hi&lt;/b&gt; &amp; bye<br>line 2", "private": True}


def test_a_reply_reports_who_got_it(freshdesk):
    result = run(client(BOB, own=True), "reply_to_ticket", ticket_id=1, body="Done", cc_emails=["cc@example.com"])
    assert result["data"]["sent_to"] == ["dana@example.com"] and result["data"]["cc"] == ["cc@example.com"]


def test_an_update_changes_only_what_was_given_and_keeps_other_tags(freshdesk):
    before = dict(freshdesk.TICKETS[5])
    result = run(client(BOB, own=True), "update_ticket", ticket_id=5, status="waiting on vendor", assign_to_me=True,
                 add_tags=["Urgent", "VIP"], remove_tags=["refund"])
    assert result["success"], result
    after = freshdesk.TICKETS[5]
    assert (after["status"], after["responder_id"], after["tags"]) == (6, 12, ["vip", "Urgent"])
    assert {k for k in before if before[k] != after[k]} <= {"status", "responder_id", "tags", "updated_at"}
    assert result["data"]["status"] == "Waiting on Vendor"


def test_a_ticket_is_created_with_codes_from_labels(freshdesk):
    result = run(client(BOB, own=True), "create_ticket", **WRITES["create_ticket"], priority="High", type="Incident",
                 tags=["a"], custom_fields={"cf_region": "EU"})
    body = writes(freshdesk)[0][4]
    assert result["success"] and result["data"]["ticket_id"] in freshdesk.TICKETS
    assert (body["status"], body["priority"], body["type"], body["email"]) == (2, 3, "Incident", "new@example.com")


@pytest.mark.parametrize("args,says", [
    ({"status": "Opne"}, "Waiting on Vendor"),            # the account's own statuses are offered
    ({}, "Nothing to change"), ({"agent_id": 1, "assign_to_me": True}, "not both"), ({"type": "Nope"}, "Question")])
def test_an_update_that_cannot_be_made_says_what_to_correct(freshdesk, args, says):
    result = run(client(own=True), "update_ticket", ticket_id=1, **args)
    assert result["success"] is False and says in result["error"]


@pytest.mark.parametrize("state", [{"drop_writes": True}, {"fail_next": [502]}, {"rate_limit_next": 1}])
@pytest.mark.parametrize("tool", ["reply_to_ticket", "add_private_note"])
def test_a_write_is_sent_once_and_an_unknown_outcome_is_said(freshdesk, tool, state):
    freshdesk.STATE.update(copy.deepcopy(state))
    result = run(client(own=True), tool, **WRITES[tool])
    assert result["success"] is False and len(writes(freshdesk)) == 1
    unknown = "rate_limit_next" not in state
    assert ("may or may not" in result["error"]) is unknown
    assert result["error_code"] == ("execution_unknown" if unknown else "refused")


def test_an_unknown_outcome_never_tells_the_agent_to_retry():
    from app.ai.tools.implementations.execute_mcp import ExecuteMCPTool

    schema = fc.FRESHDESK_ACTIONS[-1].input_schema
    payload = ExecuteMCPTool._failure_payload("create_ticket", fc._UNCERTAIN, schema, outcome="execution_unknown")
    assert payload["output"]["execution_state"] == "unknown" and "input_schema" not in payload["output"]
    assert "Check in Freshdesk before trying again" in payload["observation"]["summary"]
    assert "Retry with arguments" not in payload["observation"]["summary"]


def _answer(monkeypatch, c, method, status, content=b"", path=""):
    """Replace Freshdesk's answer to matching requests; the request is still made."""
    real = c._session.request

    def request(m, url, **kw):
        resp = real(m, url, **kw)
        if m == method and url.endswith(path):
            resp.raw.read(decode_content=True)
            resp.status_code = status
            resp.raw.read = lambda *a, **k: content
        return resp
    monkeypatch.setattr(c._session, "request", request)


@pytest.mark.parametrize("content", [b"<html>ok</html>", b""])
def test_a_change_with_an_unreadable_confirmation_is_unknown_not_failed(freshdesk, monkeypatch, content):
    c = client(own=True)
    _answer(monkeypatch, c, "POST", 201, content)
    result = run(c, "reply_to_ticket", **WRITES["reply_to_ticket"])
    assert result["error_code"] == "execution_unknown" and len(writes(freshdesk)) == 1


def test_a_change_that_was_made_is_not_reported_as_failed_by_a_later_lookup(freshdesk, monkeypatch):
    c = client(own=True)
    _answer(monkeypatch, c, "GET", 429, path="/ticket_fields")
    result = run(c, "update_ticket", ticket_id=1, priority="High")
    assert result["success"] and freshdesk.TICKETS[1]["priority"] == 3


def test_a_change_does_not_wait_out_the_rate_limit_or_go_out_late(freshdesk, monkeypatch):
    """The agent runner repeats a call silent for 180 s, which would send the change twice."""
    waits = []
    monkeypatch.setattr(fc, "_sleep", waits.append)
    freshdesk.STATE["rate_limit_next"] = 1
    assert run(client(own=True), "create_ticket", **WRITES["create_ticket"])["success"] is False
    assert waits == [] and writes(freshdesk) == []
    monkeypatch.setattr(fc, "_WRITE_PREPARE_S", -1)
    late = run(client(own=True), "create_ticket", **WRITES["create_ticket"])
    assert "was not sent" in late["error"] and writes(freshdesk) == []


def test_the_longest_change_ends_before_the_agent_runner_repeats_it():
    import inspect

    from app.ai import agent_v2

    assert "idle_timeout_s=180" in inspect.getsource(agent_v2)
    assert fc._WRITE_PREPARE_S + sum(fc._WRITE_LOOKUP_TIMEOUT) + sum(fc._TIMEOUT) < 180


def test_a_handler_called_directly_with_the_shared_key_is_refused_too(freshdesk):
    with pytest.raises(fc.ActionError, match="own Freshdesk API key"):
        client().reply_to_ticket(1, "hi")
    assert freshdesk.LOG == []


def test_a_search_says_archived_tickets_are_not_covered(freshdesk):
    assert "archived" in notice(query(table="tickets", query="status:2"))


def test_a_key_that_may_not_list_ticket_fields_is_said(freshdesk, monkeypatch):
    c = client()
    _answer(monkeypatch, c, "GET", 403, path="/ticket_fields")
    assert "may not list ticket fields" in notice(query(c, table="tickets", limit=5))
    with pytest.raises(fc.FreshdeskError):
        query(c, table="ticket_fields")


@pytest.mark.parametrize("value", [{"gte": "2026-12-01"}, [{"gte": 1}]])
def test_a_condition_in_filters_is_refused_not_matched_to_nothing(freshdesk, value):
    with pytest.raises(fc.FreshdeskError, match="created_since"):
        query(table="tickets", filters={"created_at": value})


def test_reading_a_ticket_gives_the_whole_thread(freshdesk):
    text = run(client(), "get_ticket", ticket_id=1)["data"]
    for part in ("Details of request 1", "It still fails", "Private Note", "We are on it", "acme.freshdesk.com/a/tickets/1"):
        assert part in text
    assert text.index("It still fails") < text.index("We are on it")


def test_reading_finds_an_archived_ticket_and_reports_a_missing_one(freshdesk):
    assert "Archived: yes" in run(client(), "get_ticket", ticket_id=900)["data"]
    missing = run(client(), "get_ticket", ticket_id=99999)
    assert missing["success"] is False and "99999" in missing["error"]


def test_the_knowledge_base_is_searched_and_read(freshdesk):
    found = run(client(), "search_knowledge_base", term="refund")["data"]["articles"]
    assert [a["title"] for a in found] == ["Refund policy"]
    assert "14 days" in run(client(), "get_article", article_id=found[0]["id"])["data"]
    assert run(client(), "get_article", article_id=5)["success"] is False


def test_no_error_carries_the_key_or_an_address(freshdesk):
    for status in (400, 401, 403, 404, 500, 302):
        freshdesk.STATE["fail_next"] = [status]
        with pytest.raises(fc.FreshdeskError) as exc:
            query(table="groups")
        assert ADA not in str(exc.value) and "127.0.0.1" not in str(exc.value)
