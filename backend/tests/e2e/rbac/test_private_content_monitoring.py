"""Private connections in Monitoring.

A connection's ``monitoring_level`` is ``full`` or ``metadata``. A run that
used a ``metadata`` connection is stamped ``content_private``; Monitoring then
shows everyone its row (who, when, status, tools, cost) and shows its content
(prompt, answer, tool arguments and results, context, report title) only to
the person who ran it. Full admins are not an exception. The one way in is
the org setting ``allow_admin_private_content``: with it on, a full admin may
reveal one run at a time, and each reveal is audited.

Cast:
    admin     — full admin, org-wide console
    settings  — custom role with ``manage_settings`` only: org-wide console,
                not a full admin
    manager   — ``manage`` on the agent, console scoped to it
    owner     — the member whose runs are seeded; also manages the agent, so
                they can open their own runs in the console
"""
import uuid
from datetime import datetime, timedelta

import pytest

pytestmark = pytest.mark.e2e

NOW = datetime.utcnow().replace(microsecond=0)
START = NOW - timedelta(days=1)

SECRET_PROMPT = "summarise the zebrafish letter from my doctor"
SECRET_ANSWER = "Your doctor wrote about the quokka biopsy result"
SECRET_ARG = "from:clinic wombat"
SECRET_RESULT = "narwhal invoice attached"
SECRET_TOOL_ERROR = "folder Axolotl not found"
SECRET_TITLE = "Platypus health letters"
SECRET_RUN_ERROR = "could not open the Kiwifruit attachment"
SECRET_FEEDBACK = "it missed the Okapi memo"
PUBLIC_PROMPT = "how many invoices last month"
EVERY_SECRET = (SECRET_PROMPT, SECRET_ANSWER, "zebrafish", "quokka", "wombat", "narwhal", "Axolotl", "Platypus")


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _iso(dt):
    return dt.isoformat() + "Z"


def _window():
    return {"start": _iso(START - timedelta(days=1)), "end": _iso(NOW + timedelta(days=1))}


@pytest.fixture
def world(bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource, create_role, assign_role,
          create_report, seed_agent_executions, rollup_agent_executions):
    admin = bootstrap_admin("privmon")
    org_id = admin["org_id"]
    tag = uuid.uuid4().hex[:6]
    agent = sqlite_data_source(name=f"assistant_{tag}", user_token=admin["token"], org_id=org_id)

    owner = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    manager = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    settings = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    for who in (owner, manager):
        g = grant_resource(resource_type="data_source", resource_id=agent["id"], principal_type="user",
                           principal_id=who["user_id"], permissions=["manage"],
                           user_token=admin["token"], org_id=org_id)
        assert g.status_code in (200, 201), g.json()
    role = create_role(name=f"settings_only_{tag}", permissions=["manage_settings"],
                       user_token=admin["token"], org_id=org_id)
    assert role.status_code in (200, 201), role.json()
    a = assign_role(role_id=role.json()["id"], principal_type="user", principal_id=settings["user_id"],
                    user_token=admin["token"], org_id=org_id)
    assert a.status_code in (200, 201), a.json()

    # The owner's own conversations, as a live run leaves them.
    private_report = create_report(title=SECRET_TITLE, user_token=owner["token"], org_id=org_id,
                                   data_sources=[agent["id"]])
    public_report = create_report(title="Invoices", user_token=owner["token"], org_id=org_id,
                                  data_sources=[agent["id"]])

    def run(prompt, minutes, **extra):
        return {"user_id": owner["user_id"], "prompt": prompt, "created_at": START + timedelta(minutes=minutes),
                "exposed": [agent["id"]], "used": [agent["id"]],
                "usage": [{"prompt_tokens": 1000, "completion_tokens": 0, "cost": 0.25}], **extra}

    private_ids = seed_agent_executions(org_id, private_report["id"], [run(
        SECRET_PROMPT, 1, content_private=True, answer=SECRET_ANSWER, duration_ms=4200,
        judge={"response": 2, "instructions": 3, "context": 4},
        feedback={"direction": -1, "message": SECRET_FEEDBACK}, error=SECRET_RUN_ERROR,
        tools=[
            {"name": "search_email", "status": "success", "duration_ms": 800,
             "arguments": {"query": SECRET_ARG, "connection_id": "c1"}, "result_summary": SECRET_RESULT,
             "result_json": {"messages": [{"subject": SECRET_RESULT}]}},
            {"name": "read_email", "status": "error", "duration_ms": 90, "error": SECRET_TOOL_ERROR,
             "arguments": {"file_id": "m1"}},
        ],
        decisions=[{"token_usage": {"prompt_tokens": 10, "completion_tokens": 5}, "tool": "search_email",
                    "result_json": {"messages": [{"subject": SECRET_RESULT}]}, "content": SECRET_ANSWER}],
    )])
    public_ids = seed_agent_executions(org_id, public_report["id"], [run(
        PUBLIC_PROMPT, 2, answer="there were 412 invoices", duration_ms=1500,
        tools=[{"name": "create_data", "status": "success", "duration_ms": 300,
                "arguments": {"title": "invoice count"}, "result_summary": "412 rows"}],
        decisions=[{"token_usage": {"prompt_tokens": 10, "completion_tokens": 5}, "tool": "create_data",
                    "content": "there were 412 invoices"}],
    )])
    rollup_agent_executions()
    return {
        "org_id": org_id, "admin": admin, "owner": owner, "manager": manager, "settings": settings,
        "agent": agent, "private": private_ids[0], "public": public_ids[0],
        "private_report": private_report["id"], "public_report": public_report["id"],
    }


def _get(test_client, w, who, path, **params):
    return test_client.get(path, params=params, headers=_headers(w[who]["token"], w["org_id"]))


def _post(test_client, w, who, path, **json):
    return test_client.post(path, json=json or None, headers=_headers(w[who]["token"], w["org_id"]))


def _runs(test_client, w, who, q=""):
    resp = _get(test_client, w, who, "/api/console/diagnosis/runs", q=q, **_window())
    assert resp.status_code == 200, resp.text
    return resp.json()


def _run_ids(test_client, w, who, q=""):
    return {i["id"] for i in _runs(test_client, w, who, q)["items"]}


def _set_admins_may_reveal(test_client, w, who, value):
    return test_client.put("/api/organization/settings",
                           json={"config": {"allow_admin_private_content": {"value": value}}},
                           headers=_headers(w[who]["token"], w["org_id"]))


async def _audit_rows(org_id, action):
    # The audit list API is enterprise-gated, so read the rows directly.
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.ee.audit.models import AuditLog

    async with async_session_maker() as db:
        rows = await db.execute(select(AuditLog).where(
            AuditLog.organization_id == str(org_id), AuditLog.action == action))
        return rows.scalars().all()


OTHERS = ["admin", "settings", "manager"]


# ---------------------------------------------------------------------------
# The row stays, the content does not
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", OTHERS)
def test_private_run_keeps_its_row_and_metadata_for_everyone_else(test_client, world, who):
    w = world
    body = _runs(test_client, w, who)
    rows = {i["id"]: i for i in body["items"]}
    assert set(rows) == {w["private"], w["public"]}

    row = rows[w["private"]]
    assert row["content_withheld"] is True
    assert row["prompt"] == ""
    assert row["report"]["title"] is None
    # The run's error and the feedback text can quote what it read.
    assert row["error"] is None and row["feedback_message"] is None
    # What stays: who, when, status, tools, duration, tokens, cost, scores, the thumb.
    assert row["user"]["id"] == w["owner"]["user_id"]
    assert row["tools"] == {"total": 3, "failed": 1}
    assert row["duration_ms"] == 4200
    assert row["cost_usd"] == pytest.approx(0.25)
    assert row["judge"]["confidence"] == 2
    assert row["feedback"] == "negative"
    assert [a["id"] for a in row["agents"]] == [w["agent"]["id"]]
    # Totals still count it.
    assert body["summary"]["matched"] == 2
    assert body["summary"]["cost_usd"] == pytest.approx(0.5)

    other = rows[w["public"]]
    assert other["content_withheld"] is False and other["prompt"] == PUBLIC_PROMPT
    assert other["report"]["title"] == "Invoices"


def test_owner_reads_their_own_private_run_in_full(test_client, world):
    w = world
    rows = {i["id"]: i for i in _runs(test_client, w, "owner")["items"]}
    assert rows[w["private"]]["content_withheld"] is False
    assert rows[w["private"]]["prompt"] == SECRET_PROMPT
    assert rows[w["private"]]["report"]["title"] == SECRET_TITLE
    assert rows[w["private"]]["error"] == SECRET_RUN_ERROR
    assert rows[w["private"]]["feedback_message"] == SECRET_FEEDBACK

    conv = _get(test_client, w, "owner", f"/api/console/reports/{w['private_report']}/conversation").json()
    assert conv["report_title"] == SECRET_TITLE and conv["private_turns"] == 0
    turn = conv["turns"][0]
    assert turn["content_withheld"] is False and turn["user_prompt"] == SECRET_PROMPT
    assert turn["assistant_content"] == SECRET_ANSWER

    trace = _get(test_client, w, "owner", f"/api/console/agent_executions/{w['private']}").json()
    assert trace["content_withheld"] is False
    assert trace["head_prompt_snippet"] == SECRET_PROMPT
    assert any(b["content"] == SECRET_ANSWER for b in trace["completion_blocks"])

    calls = _get(test_client, w, "owner", "/api/console/diagnosis/runs/tool_calls", run_ids=w["private"]).json()
    assert {c["error"] for c in calls[w["private"]]} == {None, SECRET_TOOL_ERROR}
    assert _run_ids(test_client, w, "owner", "tool.args:wombat") == {w["private"]}


@pytest.mark.parametrize("who", OTHERS)
def test_no_console_surface_returns_private_content(test_client, world, who):
    """Every read a non-owner can make about the run, checked as raw text."""
    w = world
    surfaces = [
        _get(test_client, w, who, "/api/console/diagnosis/runs", q="", **_window()),
        _get(test_client, w, who, "/api/console/diagnosis/runs/tool_calls", run_ids=w["private"]),
        _get(test_client, w, who, "/api/console/agent_executions/summaries",
             start_date=_window()["start"], end_date=_window()["end"]),
        _get(test_client, w, who, f"/api/console/reports/{w['private_report']}/conversation"),
        _get(test_client, w, who, f"/api/console/agent_executions/{w['private']}"),
        _get(test_client, w, who, "/api/console/diagnosis/facets/table", **_window()),
    ]
    for resp in surfaces:
        assert resp.status_code == 200, resp.text
        for secret in EVERY_SECRET:
            assert secret not in resp.text, (resp.request.url, secret)


@pytest.mark.parametrize("who", OTHERS)
def test_trace_of_a_private_run_keeps_tools_and_timing_only(test_client, world, who):
    w = world
    resp = _get(test_client, w, who, f"/api/console/agent_executions/{w['private']}")
    assert resp.status_code == 200, resp.text
    trace = resp.json()
    assert trace["content_withheld"] is True
    assert trace["can_reveal"] is False
    assert trace["head_prompt_snippet"] is None and trace["head_context_snapshot"] is None
    assert trace["agent_execution"]["status"] == "completed"
    assert trace["agent_execution"]["total_duration_ms"] == 4200
    assert trace["agent_execution"]["error_json"] is None
    assert not (trace.get("latest_feedback") or {}).get("message")
    blocks = trace["completion_blocks"]
    assert [b["title"] for b in blocks] == ["search_email"]
    for b in blocks:
        assert b["content"] is None and b["reasoning"] is None
        te = b["tool_execution"]
        assert te["tool_name"] == "search_email" and te["status"] == "success" and te["duration_ms"] == 100
        assert te["arguments_json"] == {} and te["result_json"] is None and te["result_summary"] is None
    assert [i["tool_name"] for i in trace["timing_breakdown"]["iterations"]] == ["search_email"]

    by_completion = _get(test_client, w, who,
                         f"/api/console/agent_executions/by-completion/{trace['agent_execution']['completion_id']}")
    assert by_completion.status_code == 200 and by_completion.json()["content_withheld"] is True


@pytest.mark.parametrize("who", OTHERS)
def test_conversation_keeps_the_turn_and_withholds_its_content(test_client, world, who):
    w = world
    conv = _get(test_client, w, who, f"/api/console/reports/{w['private_report']}/conversation").json()
    assert conv["report_title"] is None
    assert conv["private_turns"] == 1 and conv["hidden_turns"] == 0 and conv["total_turns"] == 1
    assert conv["can_reveal_private"] is False
    turn = conv["turns"][0]
    assert turn["content_withheld"] is True
    assert turn["user_prompt"] is None and turn["assistant_content"] is None
    assert turn["completion_blocks"] == [] and turn["step_titles"] == [] and turn["judge"] is None
    assert turn["tool_names"] == ["search_email", "read_email"]
    assert turn["total_tools"] == 3 and turn["total_failed_tools"] == 1
    assert turn["response_score"] == 2 and turn["feedback_status"] == "negative"
    assert turn["feedback_message"] is None
    assert turn["total_duration_ms"] == 4200


@pytest.mark.parametrize("who", OTHERS)
def test_tool_calls_of_a_private_run_show_what_ran_not_what_it_read(test_client, world, who):
    w = world
    calls = _get(test_client, w, who, "/api/console/diagnosis/runs/tool_calls",
                 run_ids=f"{w['private']},{w['public']}").json()
    private = calls[w["private"]]
    assert sorted((c["tool"], c["status"]) for c in private) == [
        ("read_email", "error"), ("search_email", "success"), ("search_email", "success")]
    for c in private:
        assert c["content_withheld"] is True
        assert c["error"] is None and c["args_preview"] is None and c["output_preview"] is None
        assert c["result_summary"] is None and c["tables"] == []
    assert sorted(c["duration_ms"] for c in private) == [90, 100, 800]
    public = calls[w["public"]]
    assert public[0]["args_preview"] == "title=invoice count" and public[0]["output_preview"] == "412 rows"


@pytest.mark.parametrize("who", OTHERS)
def test_legacy_whole_report_trace_refuses_a_private_conversation(test_client, world, who):
    w = world
    trace = _get(test_client, w, who, f"/api/console/agent_executions/{w['private']}").json()
    completion_id = trace["agent_execution"]["completion_id"]
    resp = _get(test_client, w, who, f"/api/console/trace/{w['private_report']}/{completion_id}")
    assert resp.status_code == 403, resp.text
    for secret in EVERY_SECRET:
        assert secret not in resp.text


# ---------------------------------------------------------------------------
# A search cannot probe private content
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", OTHERS)
@pytest.mark.parametrize("q", [
    "zebrafish", "doctor", "Axolotl", "Kiwifruit", "error:Kiwifruit*",
    "tool.args:wombat", "tool.output:narwhal", "tool.error:Axolotl",
    "tool:search_email tool.args:wombat", "report:\"Platypus health letters\"", "report:Platypus*",
])
def test_content_terms_never_match_someone_elses_private_run(test_client, world, who, q):
    w = world
    body = _runs(test_client, w, who, q)
    assert w["private"] not in {i["id"] for i in body["items"]}
    assert body["summary"]["matched"] == 0


@pytest.mark.parametrize("who", OTHERS)
@pytest.mark.parametrize("true_of_it,false_of_it", [
    ("NOT tool.args:wombat", "NOT tool.args:nomatchatall"),
    ("NOT tool.output:narwhal", "NOT tool.output:nomatchatall"),
    ("NOT zebrafish", "NOT nomatchatall"),
    ("NOT Kiwifruit", "NOT nomatchatall"),
    ("NOT error:Kiwifruit*", "NOT error:Nomatch*"),
    ("NOT report:Platypus*", "NOT report:Nomatch*"),
    ("status:success OR tool.args:wombat", "status:success OR tool.args:nomatchatall"),
    ("status:error OR zebrafish", "status:error OR nomatchatall"),
])
def test_a_private_run_answers_content_terms_the_same_whatever_it_holds(test_client, world, who,
                                                                        true_of_it, false_of_it):
    """No query can be the oracle: under NOT or OR, a term that is true of the
    private run's content gets the answer a term that is false of it gets."""
    w = world
    hit = w["private"] in _run_ids(test_client, w, who, true_of_it)
    miss = w["private"] in _run_ids(test_client, w, who, false_of_it)
    assert hit == miss
    if true_of_it.startswith("NOT tool") or true_of_it.startswith("NOT report"):
        # The owner's own search does tell the two apart: the pair is a real probe.
        assert (w["private"] in _run_ids(test_client, w, "owner", true_of_it)) != \
               (w["private"] in _run_ids(test_client, w, "owner", false_of_it))


@pytest.mark.parametrize("who", OTHERS)
@pytest.mark.parametrize("q", [
    "tool:search_email", "tool.status:error", "status:success", "feedback:negative",
    "judge.confidence:<3", "duration:>4s", "cost:>$0.2", "tools.failed:>0",
])
def test_metadata_terms_still_find_a_private_run(test_client, world, who, q):
    assert world["private"] in _run_ids(test_client, world, who, q)


@pytest.mark.parametrize("who", OTHERS)
def test_matched_tool_calls_are_not_marked_on_a_private_run(test_client, world, who):
    """The public run's args match too, so the query returns rows; the private
    run must not be among them, nor carry matched call ids."""
    w = world
    body = _runs(test_client, w, who, "tool.args:invoice")
    assert {i["id"] for i in body["items"]} == {w["public"]}
    body = _runs(test_client, w, who, "tool:search_email")
    row = next(i for i in body["items"] if i["id"] == w["private"])
    assert len(row["matched_tool_call_ids"]) == 2  # which tool ran is metadata


@pytest.mark.parametrize("who", OTHERS)
def test_prompt_search_in_summaries_skips_private_runs(test_client, world, who):
    w = world
    window = {"start_date": _window()["start"], "end_date": _window()["end"]}
    everything = _get(test_client, w, who, "/api/console/agent_executions/summaries", **window).json()
    by_id = {i["agent_execution_id"]: i for i in everything["items"]}
    assert by_id[w["private"]]["content_withheld"] is True
    assert by_id[w["private"]]["prompt"] == "" and by_id[w["private"]]["report_name"] == ""
    assert by_id[w["private"]]["tool_names"] == ["search_email", "read_email"]
    assert by_id[w["public"]]["prompt"] == PUBLIC_PROMPT

    hits = _get(test_client, w, who, "/api/console/agent_executions/summaries",
                prompt_search="zebrafish", **window).json()
    assert hits["items"] == []
    own = _get(test_client, w, "owner", "/api/console/agent_executions/summaries",
               prompt_search="zebrafish", **window).json()
    assert [i["agent_execution_id"] for i in own["items"]] == [w["private"]]


# ---------------------------------------------------------------------------
# Reveal: org setting + full admin, audited
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("who", OTHERS)
async def test_nobody_can_reveal_while_the_setting_is_off(test_client, world, who):
    w = world
    resp = _post(test_client, w, who, f"/api/console/agent_executions/{w['private']}/reveal")
    assert resp.status_code == 403, resp.text
    for secret in EVERY_SECRET:
        assert secret not in resp.text
    assert await _audit_rows(w["org_id"], "monitoring.private_content_revealed") == []
    denied = await _audit_rows(w["org_id"], "monitoring.private_content_reveal_denied")
    assert [r.user_id for r in denied] == [w[who]["user_id"]]
    assert denied[0].resource_id == w["private"] and denied[0].outcome == "denied"


@pytest.mark.parametrize("who", ["settings", "manager", "owner"])
def test_only_a_full_admin_can_change_who_may_view_private_content(test_client, world, who,
                                                                    get_organization_settings):
    w = world
    resp = _set_admins_may_reveal(test_client, w, who, True)
    assert resp.status_code == 403, resp.text
    cfg = get_organization_settings(user_token=w["admin"]["token"], org_id=w["org_id"])["config"]
    assert cfg["allow_admin_private_content"]["value"] is False
    # Their other settings writes are untouched by the guard.
    if who == "settings":
        other = test_client.put("/api/organization/settings", json={"config": {"allow_forks": {"value": False}}},
                                headers=_headers(w[who]["token"], w["org_id"]))
        assert other.status_code == 200, other.text


@pytest.mark.asyncio
async def test_full_admin_reveals_one_run_and_it_is_audited(test_client, world):
    w = world
    assert _set_admins_may_reveal(test_client, w, "admin", True).status_code == 200
    changed = await _audit_rows(w["org_id"], "settings.admin_private_content_changed")
    assert [(r.details["from"], r.details["to"]) for r in changed] == [(False, True)]

    # The setting alone shows nothing: the trace says it can be revealed.
    trace = _get(test_client, w, "admin", f"/api/console/agent_executions/{w['private']}").json()
    assert trace["content_withheld"] is True and trace["can_reveal"] is True
    conv = _get(test_client, w, "admin", f"/api/console/reports/{w['private_report']}/conversation").json()
    assert conv["can_reveal_private"] is True and conv["turns"][0]["user_prompt"] is None
    assert await _audit_rows(w["org_id"], "monitoring.private_content_revealed") == []

    resp = _post(test_client, w, "admin", f"/api/console/agent_executions/{w['private']}/reveal")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["trace"]["content_withheld"] is False
    assert body["trace"]["head_prompt_snippet"] == SECRET_PROMPT
    assert any(b["content"] == SECRET_ANSWER for b in body["trace"]["completion_blocks"])
    assert body["turn"]["content_withheld"] is False
    assert body["turn"]["user_prompt"] == SECRET_PROMPT and body["turn"]["assistant_content"] == SECRET_ANSWER

    rows = await _audit_rows(w["org_id"], "monitoring.private_content_revealed")
    assert len(rows) == 1
    assert rows[0].user_id == w["admin"]["user_id"] and rows[0].resource_id == w["private"]
    assert rows[0].details["run_user_id"] == w["owner"]["user_id"]
    assert rows[0].details["report_id"] == w["private_report"]
    for secret in EVERY_SECRET:
        assert secret not in str(rows[0].details)

    # Nothing is remembered: the next read is withheld again, and a second
    # reveal is a second audit entry.
    again = _get(test_client, w, "admin", f"/api/console/agent_executions/{w['private']}").json()
    assert again["content_withheld"] is True
    assert _post(test_client, w, "admin", f"/api/console/agent_executions/{w['private']}/reveal").status_code == 200
    assert len(await _audit_rows(w["org_id"], "monitoring.private_content_revealed")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["settings", "manager"])
async def test_setting_on_still_admits_full_admins_only(test_client, world, who):
    """Org-wide console access through ``manage_settings`` is not full admin,
    and neither is managing the agent."""
    w = world
    assert _set_admins_may_reveal(test_client, w, "admin", True).status_code == 200
    trace = _get(test_client, w, who, f"/api/console/agent_executions/{w['private']}").json()
    assert trace["content_withheld"] is True and trace["can_reveal"] is False
    resp = _post(test_client, w, who, f"/api/console/agent_executions/{w['private']}/reveal")
    assert resp.status_code == 403, resp.text
    assert await _audit_rows(w["org_id"], "monitoring.private_content_revealed") == []


def test_reveal_is_for_withheld_runs_only(test_client, world):
    w = world
    assert _set_admins_may_reveal(test_client, w, "admin", True).status_code == 200
    assert _post(test_client, w, "admin", f"/api/console/agent_executions/{w['public']}/reveal").status_code == 400
    assert _post(test_client, w, "owner", f"/api/console/agent_executions/{w['private']}/reveal").status_code == 400


def test_turning_the_setting_off_closes_reveal_again(test_client, world):
    w = world
    assert _set_admins_may_reveal(test_client, w, "admin", True).status_code == 200
    assert _post(test_client, w, "admin", f"/api/console/agent_executions/{w['private']}/reveal").status_code == 200
    assert _set_admins_may_reveal(test_client, w, "admin", False).status_code == 200
    assert _post(test_client, w, "admin", f"/api/console/agent_executions/{w['private']}/reveal").status_code == 403


# ---------------------------------------------------------------------------
# Ordinary runs are untouched
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("who", OTHERS)
def test_runs_on_ordinary_connections_read_as_before(test_client, world, who):
    w = world
    trace = _get(test_client, w, who, f"/api/console/agent_executions/{w['public']}").json()
    assert trace["content_withheld"] is False and trace["head_prompt_snippet"] == PUBLIC_PROMPT
    assert trace["completion_blocks"][0]["content"] == "there were 412 invoices"
    conv = _get(test_client, w, who, f"/api/console/reports/{w['public_report']}/conversation").json()
    assert conv["report_title"] == "Invoices" and conv["private_turns"] == 0
    assert conv["turns"][0]["user_prompt"] == PUBLIC_PROMPT
    assert conv["turns"][0]["content_withheld"] is False
    assert _run_ids(test_client, w, who, "invoices") == {w["public"]}


# ---------------------------------------------------------------------------
# Outside Monitoring: the admin "read any" bypass does not open it either
# ---------------------------------------------------------------------------

REPORT_READS = ["/api/reports/{report}", "/api/reports/{report}/completions",
                "/api/reports/{report}/completions/search?q=zebrafish"]


@pytest.mark.parametrize("path", REPORT_READS)
def test_full_admin_cannot_open_a_private_conversation_directly(test_client, world, path):
    """Withholding it in Monitoring would mean nothing if the report page
    still opened: a full admin may read any report except one that used
    someone else's private connection."""
    w = world
    resp = test_client.get(path.format(report=w["private_report"]), headers=_headers(w["admin"]["token"], w["org_id"]))
    assert resp.status_code == 403, resp.text
    for secret in EVERY_SECRET:
        assert secret not in resp.text


@pytest.mark.parametrize("path", REPORT_READS[:2])
def test_full_admin_still_opens_ordinary_conversations(test_client, world, path):
    w = world
    resp = test_client.get(path.format(report=w["public_report"]), headers=_headers(w["admin"]["token"], w["org_id"]))
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("path", REPORT_READS[:2])
def test_owner_still_opens_their_own_private_conversation(test_client, world, path):
    w = world
    resp = test_client.get(path.format(report=w["private_report"]), headers=_headers(w["owner"]["token"], w["org_id"]))
    assert resp.status_code == 200, resp.text


def test_owner_is_told_which_of_their_conversations_became_private(test_client, world):
    """The report page shows its owner a lock on a conversation that used a
    private connection, and none on an ordinary one."""
    w = world
    headers = _headers(w["owner"]["token"], w["org_id"])
    private = test_client.get(f"/api/reports/{w['private_report']}/monitoring-privacy", headers=headers)
    assert private.status_code == 200 and private.json() == {"private": True}
    public = test_client.get(f"/api/reports/{w['public_report']}/monitoring-privacy", headers=headers)
    assert public.status_code == 200 and public.json() == {"private": False}
    # The report itself reads as it always did: no new field for its other readers.
    assert "monitoring_private" not in test_client.get(f"/api/reports/{w['private_report']}", headers=headers).json()
    # Not for the people the content is withheld from.
    for who in OTHERS:
        resp = test_client.get(f"/api/reports/{w['private_report']}/monitoring-privacy",
                               headers=_headers(w[who]["token"], w["org_id"]))
        assert resp.status_code in (403, 404), (who, resp.status_code)


@pytest.mark.parametrize("who", ["settings", "manager"])
def test_non_admins_never_had_the_bypass(test_client, world, who):
    w = world
    for report in (w["private_report"], w["public_report"]):
        resp = test_client.get(f"/api/reports/{report}/completions", headers=_headers(w[who]["token"], w["org_id"]))
        assert resp.status_code == 403, resp.text


# ---------------------------------------------------------------------------
# The built-in monitoring source (what an agent reads when asked about runs)
# ---------------------------------------------------------------------------

def _source(world, who, request):
    import asyncio
    import os
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.bow_source_service import BowSourceService

    async def go():
        url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace(
            "postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                user = await db.get(User, world[who]["user_id"])
                org = await db.get(Organization, world["org_id"])
                return await BowSourceService().query(db, org, user, request)
        finally:
            await engine.dispose()
    return asyncio.run(go())


RUN_CONTENT = ["prompt", "report_title", "answer", "judge_reasoning"]
CALL_CONTENT = ["error", "args_preview", "output_preview", "output", "step_id"]


def _blank(value) -> bool:
    return value is None or value != value or value == ""  # None, NaN or empty


@pytest.mark.parametrize("who", OTHERS)
def test_monitoring_source_returns_private_runs_without_their_content(world, who):
    w = world
    runs = _source(w, who, {"dataset": "runs", "query": "",
                            "columns": ["run_id", "user_id", "cost_usd", "tool_count", *RUN_CONTENT]})
    rows = {r["run_id"]: r for r in runs.to_dict("records")}
    assert set(rows) == {w["private"], w["public"]}
    private = rows[w["private"]]
    assert all(_blank(private[c]) for c in RUN_CONTENT), private
    assert private["user_id"] == w["owner"]["user_id"] and private["tool_count"] == 3
    assert private["cost_usd"] == pytest.approx(0.25)
    assert rows[w["public"]]["prompt"] == PUBLIC_PROMPT and rows[w["public"]]["report_title"] == "Invoices"

    calls = _source(w, who, {"dataset": "tool_calls", "query": f"run_id:{w['private']}",
                             "columns": ["call_id", "run_id", "tool", "status", "duration_ms", *CALL_CONTENT]})
    records = calls.to_dict("records")
    assert sorted(r["tool"] for r in records) == ["read_email", "search_email", "search_email"]
    for r in records:
        assert all(_blank(r[c]) for c in CALL_CONTENT), r
    for secret in EVERY_SECRET:
        assert secret not in runs.to_json() and secret not in calls.to_json()


def test_monitoring_source_gives_the_owner_their_own_content(world):
    w = world
    runs = _source(w, "owner", {"dataset": "runs", "query": f"run_id:{w['private']}",
                                "columns": ["run_id", *RUN_CONTENT]}).to_dict("records")
    assert runs[0]["prompt"] == SECRET_PROMPT and runs[0]["report_title"] == SECRET_TITLE
    assert runs[0]["answer"] == SECRET_ANSWER
    calls = _source(w, "owner", {"dataset": "tool_calls", "query": f"run_id:{w['private']}",
                                 "columns": ["call_id", "tool", "error", "args_preview", "output_preview", "output"]})
    text = calls.to_json()
    assert "wombat" in text and "narwhal" in text and "Axolotl" in text


@pytest.mark.parametrize("who", OTHERS)
@pytest.mark.parametrize("query", [
    "tool.output:narwhal", "tool.args:wombat", "tool.error:Axolotl", "zebrafish",
    # A group of call terms names one call, like a single term does.
    "(tool.output:narwhal OR tool.args:wombat)", "tool:search_email (tool.args:wombat OR tool.args:nomatchatall)",
])
def test_monitoring_source_search_cannot_probe_private_content(world, who, query):
    """tool.output reads each call's full result; none of a private run's is read."""
    w = world
    for dataset in ("runs", "tool_calls"):
        found = _source(w, who, {"dataset": dataset, "query": query, "columns": ["run_id"]})
        assert w["private"] not in set(found["run_id"]), (dataset, query)
        mine = _source(w, "owner", {"dataset": dataset, "query": query, "columns": ["run_id"]})
        assert w["private"] in set(mine["run_id"]), (dataset, query)


@pytest.mark.parametrize("who", OTHERS)
def test_monitoring_source_cannot_group_private_prompts(world, who):
    w = world
    grouped = _source(w, who, {"dataset": "runs", "query": "", "group_by": ["prompt"],
                               "metrics": [{"name": "n", "op": "count"}]})
    assert SECRET_PROMPT not in grouped.to_json()
    assert int(grouped["n"].sum()) == 2
