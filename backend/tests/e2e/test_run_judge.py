"""The live judge end to end: a finished run is judged and the result shows in
the trace, the diagnosis explorer, monitoring and Review; who may write and
read an organization's own questions. Only the model's replies are fake."""
import asyncio
import json
import uuid

import pytest

from app.dependencies import async_session_maker

pytestmark = pytest.mark.e2e

GOOD = {"completed": "answered", "grounded": "supported", "followed_instructions": "followed", "right_data": "right",
        "asked_well": "did_not_ask", "missing_context": "no", "quality": "4", "previous": "none"}
PROBLEM = {"verdict": "confirmed", "why": "It used the wrong table.", "quote": "gross revenue", "cause": "wrong_data_choice",
           "fix": "Use net revenue.", "step": 1}


@pytest.fixture
def judge(monkeypatch):
    """Scripted replies. ``first``: answers that differ from a good run's;
    ``yes``: own questions answered yes; ``second``: {check: verdict fields}."""
    from app.ai.llm import LLM

    class Script:
        first, second, new, yes, broken, prompts = {}, {}, [], (), False, []

        def run(self, *run_ids):
            from app.services.run_judge_service import judge_run

            async def go():
                for run_id in run_ids:
                    await judge_run(run_id, async_session_maker)
            asyncio.run(go())
    script = Script()
    script.prompts = []

    async def reply(self, prompt, *args, usage_scope=None, **kwargs):
        script.prompts.append((usage_scope, prompt))
        if script.broken:
            return "no idea"
        if "# Flagged problems" in prompt:
            return json.dumps({"problems": [{"key": k, **v} for k, v in script.second.items()], "new": script.new})
        names = [line.split('"')[1] for line in prompt.split("# Questions")[1].splitlines() if line.startswith('"')]
        own = {line.split('"')[1]: line for line in prompt.splitlines() if line.startswith('"custom_')}
        answers = {**GOOD, **script.first}
        answers |= {k: "yes" if any(y in line for y in script.yes) else "no" for k, line in own.items()}
        return json.dumps({n: {"answer": answers[n], "confidence": 0.9} for n in names})

    monkeypatch.setattr(LLM, "ainference", reply)
    monkeypatch.setattr("app.services.run_judge_service.PREVIOUS_WAIT", (0,))
    return script


@pytest.fixture
def world(create_user, login_user, whoami, create_report, create_data_source, seed_agent_executions, test_client):
    owner = create_user()
    token = login_user(owner["email"], owner["password"])
    me = whoami(token)
    org = me["organizations"][0]["id"]
    h = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
    member_email = f"member_{uuid.uuid4().hex[:6]}@test.com"
    test_client.post(f"/api/organizations/{org}/members", headers=h,
                     json={"organization_id": org, "email": member_email, "role": "member"})
    create_user(email=member_email, password="test123")
    member = login_user(member_email, "test123")
    # The judge never uses the main default model on its own, so there is a small one.
    provider = test_client.post("/api/llm/providers", headers=h, json={
        "name": "P", "provider_type": "openai", "credentials": {"api_key": "sk-test"},
        "models": [{"model_id": m, "name": m, "is_custom": True} for m in ("big", "small")]})
    assert provider.status_code == 200, provider.text
    models = {m["model_id"]: m["id"] for m in test_client.get("/api/llm/models", headers=h).json()}
    for name, small in (("big", False), ("small", True)):
        assert test_client.post(f"/api/llm/models/{models[name]}/set_default", headers=h,
                                params={"small": small}).status_code == 200

    class World:
        owner_id, member_id = me["id"], whoami(member)["id"]

        def get(self, path, as_member=False, **params):
            return self.call("get", path, as_member, params=params)

        def call(self, method, path, as_member=False, **kwargs):
            headers = {**h, "Authorization": f"Bearer {member}"} if as_member else h
            return test_client.request(method, f"/api{path}", headers=headers, **kwargs)

        def report(self, title="Revenue"):
            return create_report(title=title, user_token=token, org_id=org)["id"]

        def seed(self, report_id, *runs):
            tool = {"name": "create_data", "action": "execute_sql", "status": "success", "result_summary": "gross revenue 10"}
            return seed_agent_executions(org, report_id, [
                {"user_id": self.owner_id, "prompt": "What is revenue?", "status": "success", "tools": [tool], **r}
                for r in runs])

        def trace(self, report_id, as_member=False):
            r = self.get(f"/console/reports/{report_id}/conversation", as_member)
            assert r.status_code == 200, r.text
            return [t["judgement"] for t in r.json()["turns"]]

        def settings(self, **values):
            r = self.call("put", "/organization/settings", json={"config": {k: {"value": v} for k, v in values.items()}})
            assert r.status_code == 200, r.text

        def rewind(self, report_id, run_id):
            """Take back the turn of this run and every later one."""
            async def asked():
                from app.models.agent_execution import AgentExecution
                from app.models.completion import Completion
                async with async_session_maker() as db:
                    run = await db.get(AgentExecution, run_id)
                    return (await db.get(Completion, run.completion_id)).parent_id
            r = self.call("post", f"/reports/{report_id}/rewind", json={"completion_id": asyncio.run(asked())})
            assert r.status_code == 200, r.text

        def bow(self, as_member=False, **request):
            async def go():
                from app.models.organization import Organization
                from app.models.user import User
                from app.services.bow_source_service import BowSourceService
                async with async_session_maker() as db:
                    return await BowSourceService().query(
                        db, await db.get(Organization, org),
                        await db.get(User, self.member_id if as_member else self.owner_id), request)
            return json.loads(asyncio.run(go()).to_json(orient="records"))

        def found(self, q):
            r = self.get("/console/diagnosis/runs", q=q, include="items,summary,problems")
            assert r.status_code == 200, r.text
            return r.json()
    w = World()
    w.models, w.org, w.token = models, org, token
    w.agent = create_data_source(name="Sales", type="sqlite", config={"database": ":memory:"},
                                 user_token=token, org_id=org)["id"]
    w.settings(enable_llm_judgement=True, judge_recheck_percent=0)
    return w


def _by_key(judgement):
    return {c["key"]: c for c in judgement["checks"]}


def test_a_good_answer_passes_without_a_second_look(world, judge):
    report = world.report()
    [run] = world.seed(report, {})
    judge.run(run)
    [j] = world.trace(report)
    assert (j["status"], j["double_checked"], j["second_model"]) == ("passed", False, None)
    assert j["first_model"] == "small" and _by_key(j)["completed"]["answer"] == "answered"
    assert [item["id"] for item in world.found("judge.status:passed")["items"]] == [run]
    assert world.get("/console/metrics").json()["task_completed"] == 100


def test_a_confirmed_problem_is_explained_and_can_be_filtered(world, judge):
    report = world.report()
    [run] = world.seed(report, {})
    judge.first, judge.second = {"right_data": "wrong", "completed": "partial"}, {
        "right_data": PROBLEM, "completed": {"verdict": "rejected", "why": "It was all there."}}
    judge.run(run)
    [j] = world.trace(report)
    wrong, completed = (_by_key(j)[k] for k in ("right_data", "completed"))
    assert j["status"] == "confirmed" and j["double_checked"]
    assert (wrong["verdict"], wrong["quote"], wrong["cause"]) == ("confirmed", PROBLEM["quote"], PROBLEM["cause"])
    assert wrong["tool_execution_id"] and wrong["suggested_fix"] == PROBLEM["fix"]
    assert completed["verdict"] == "rejected"

    hit = world.found("judge.issue:wrong_data judge.cause:wrong_data_choice")
    assert [item["id"] for item in hit["items"]] == [run]
    assert hit["items"][0]["judge"]["issues"] == ["wrong_data"]
    assert [(p["issue"], p["runs"], p["confirmed"]) for p in hit["problems"]] == [("wrong_data", 1, 1)]
    # A rejected problem is not a problem: it neither filters nor counts.
    assert world.found("judge.issue:not_completed")["items"] == []
    assert world.get("/console/metrics").json()["task_completed"] == 100


def test_a_problem_nobody_could_confirm_is_told_apart(world, judge):
    report = world.report()
    rejected, unread = world.seed(report, {}, {})
    judge.first, judge.second = {"grounded": "unsupported"}, {"grounded": {"verdict": "rejected", "why": "It matches."}}
    judge.run(rejected)
    judge.second = {}   # the second look leaves the flag out
    judge.run(unread)
    assert {j["status"] for j in world.trace(report)} == {"unconfirmed"}


@pytest.mark.parametrize("run,broken,reason", [
    ({"status": "error", "error": "boom"}, False, "run_failed"), ({"status": "sigkill"}, False, "stopped"),
    ({"tools": []}, False, "no_answer"), ({}, True, "judge_failed"),
])
def test_what_cannot_be_judged_says_why_and_is_never_a_score(world, judge, run, broken, reason):
    report = world.report()
    [run_id] = world.seed(report, run)
    judge.broken = broken
    judge.run(run_id)
    [j] = world.trace(report)
    assert (j["status"], j["reason"], j["quality"]) == ("not_scored", reason, None)
    assert bool(judge.prompts) is broken, "nothing is sent to a model for a run without an answer"
    assert world.get("/console/metrics").json()["task_completed"] is None


def test_turned_off_writes_nothing(world, judge):
    report = world.report()
    [run] = world.seed(report, {})
    world.settings(enable_llm_judgement=False)
    judge.run(run)
    assert world.trace(report) == [None] and judge.prompts == []


def test_the_next_message_corrects_the_answer_before_it(world, judge):
    from datetime import datetime, timedelta
    report, now = world.report(), datetime.utcnow()
    first, second = world.seed(report, {"created_at": now - timedelta(minutes=5)},
                               {"prompt": "No, I meant net revenue", "created_at": now})
    judge.run(first)
    judge.first, judge.second = {"previous": "corrects"}, {"reaction": PROBLEM}
    judge.run(second)
    before, after = world.trace(report)
    assert (before["status"], before["reaction"]) == ("confirmed", "corrects")
    assert _by_key(before)["reaction"]["issue"] == "user_corrected"
    assert after["status"] == "passed"
    assert [i["id"] for i in world.found("user.reaction:corrects")["items"]] == [first]


def test_a_rewound_turn_is_neither_corrected_nor_forgotten(world, judge):
    """The next message follows the answer that is still there, and the
    console keeps counting the turn that was taken back."""
    from datetime import datetime, timedelta
    report, now = world.report(), datetime.utcnow()
    kept, gone = world.seed(report, {"created_at": now - timedelta(minutes=9)}, {"created_at": now - timedelta(minutes=5)})
    judge.run(kept, gone)
    messages = world.get("/console/metrics").json()["total_messages"]
    world.rewind(report, gone)
    [after] = world.seed(report, {"prompt": "No, net revenue", "created_at": now})
    judge.first = {"previous": "corrects"}
    judge.run(after)
    assert [j["reaction"] for j in world.trace(report)] == ["corrects", None, None]
    assert world.get("/console/metrics").json()["total_messages"] == messages + 2
    assert gone in {i["id"] for i in world.found("judge.status:passed")["items"]}


def test_a_thumbs_down_given_before_the_judge_ran_still_counts(world, judge):
    report = world.report()
    [run] = world.seed(report, {"feedback": {"direction": -1, "message": "only tracks over five minutes"}})
    judge.run(run)
    [j] = world.trace(report)
    assert j["status"] == "passed" and j["signals"] == ["thumbs_down"] and j["double_checked"]
    assert "only tracks over five minutes" in judge.prompts[-1][1]


def test_a_private_follow_up_is_not_quoted_on_the_answer_before_it(world, judge):
    from datetime import datetime, timedelta
    report, now = world.report(), datetime.utcnow()
    first, second = world.seed(report, {"created_at": now - timedelta(minutes=5)},
                               {"prompt": "No, the mail from my doctor", "created_at": now, "content_private": True})
    judge.run(first)
    judge.first, judge.second = {"previous": "corrects"}, {"reaction": PROBLEM}
    judge.run(second)
    before, _ = world.trace(report)
    assert (before["status"], before["reaction"], before["double_checked"]) == ("flagged", "corrects", False)


def test_a_problem_only_the_second_look_found_counts_like_any_other(world, judge):
    report = world.report()
    [run] = world.seed(report, {})
    world.settings(judge_recheck_percent=100)
    judge.first = {"followed_instructions": "none_apply"}
    judge.new = [{"key": "followed_instructions", "why": "It ignored the format.", "cause": "model_mistake"}]
    judge.run(run)
    [j] = world.trace(report)
    found = _by_key(j)["followed_instructions"]
    assert (j["status"], found["found_by"], found["answer"]) == ("confirmed", "second", "ignored")
    assert world.get("/console/metrics").json()["followed_instructions"] == 0
    [row] = world.bow(dataset="judge_checks", columns=["check", "result", "problem"], query="judge.issue:ignored_instruction")
    assert (row["check"], row["result"], bool(row["problem"])) == ("followed_instructions", "ignored", True)


def test_a_private_runs_checks_tell_a_dataset_reader_no_more_than_the_trace(world, judge):
    report = world.report()
    [run] = world.seed(report, {"user_id": world.member_id, "content_private": True})
    judge.first, judge.second = {"right_data": "wrong"}, {"right_data": PROBLEM}
    judge.run(run)
    rows = world.bow(dataset="judge_checks", columns=[
        "check", "issue", "verdict", "result", "probability", "cause", "call_id", "why", "quote", "suggested_fix"])
    assert "wrong_data" in {r["issue"] for r in rows}
    for r in rows:
        assert not any(r[k] for k in ("result", "probability", "cause", "call_id", "why", "quote", "suggested_fix")), r
    assert world.found("judge.cause:wrong_data_choice")["items"] == []


def test_a_random_sample_of_good_answers_is_checked_again(world, judge):
    report = world.report()
    [run] = world.seed(report, {})
    world.settings(judge_recheck_percent=100)
    judge.run(run)
    [j] = world.trace(report)
    assert (j["status"], j["sampled"], j["double_checked"]) == ("passed", True, True)


def test_the_chosen_models_judge_and_a_disabled_one_falls_back(world, judge):
    report = world.report()
    world.settings(judge_first_model_id=world.models["big"])
    one, two = world.seed(report, {}, {})
    judge.run(one)
    other = world.call("post", "/llm/providers", json={
        "name": "Q", "provider_type": "openai", "credentials": {"api_key": "sk-test"},
        "models": [{"model_id": "third", "name": "third", "is_custom": True}]}).json()
    third = next(m["id"] for m in world.get("/llm/models").json() if m["model_id"] == "third")
    world.settings(judge_first_model_id=third)
    assert world.call("delete", f"/llm/providers/{other['id']}").status_code == 200
    judge.run(two)
    assert sorted(j["first_model"] for j in world.trace(report)) == ["big", "small"]
    choices = world.get("/judge/models").json()
    assert choices["automatic_first"]["id"] == choices["automatic_second"]["id"] == world.models["small"]
    assert third not in {m["id"] for m in choices["first"]}


def test_private_runs_show_the_problem_but_none_of_the_words(world, judge):
    report = world.report()
    [run] = world.seed(report, {"user_id": world.member_id, "content_private": True})
    judge.first, judge.second = {"right_data": "wrong"}, {"right_data": PROBLEM}
    judge.run(run)
    [j] = world.trace(report)
    assert (j["status"], j["withheld"]) == ("confirmed", True)
    assert [c["issue"] for c in j["checks"]] == ["wrong_data"]
    assert PROBLEM["why"] not in json.dumps(j) and PROBLEM["quote"] not in json.dumps(j)


def test_review_gets_one_item_once_a_problem_keeps_coming_back(world, judge):
    from app.services.review_producers import ANSWER_PROBLEM_MIN_RUNS as enough
    report = world.report()
    runs = world.seed(report, *[{"prompt": f"Revenue {i}?", "exposed": [world.agent], "used": [world.agent]}
                                for i in range(enough + 1)])
    judge.first, judge.second = {"right_data": "wrong"}, {"right_data": PROBLEM}

    def items():
        return [i for i in world.get("/review").json()["items"] if i["type"] == "answer_problem"]
    judge.run(*runs[:enough - 1])
    assert items() == []
    judge.run(*runs[enough - 1:])
    [item] = items()
    assert item["subject"]["issue"] == "wrong_data"
    context = world.get(f"/review/{item['id']}/training-context").json()
    assert context["examples"] and all(e["fix"] == PROBLEM["fix"] and e["completion_id"] for e in context["examples"])
    assert world.get("/review", as_member=True).json()["items"] == []

    # Handled is handled: the same answers do not raise it again.
    done = world.call("post", f"/review/{item['id']}/dismiss")
    assert done.status_code == 200, done.text
    judge.run(*world.seed(report, {"prompt": "Once more?", "exposed": [world.agent], "used": [world.agent]}))
    assert items() == []


# ── your own questions ───────────────────────────────────────────────────

def test_own_questions_are_asked_where_they_apply(world, judge):
    harness = world.call("post", "/harnesses", json={"name": "Finance"}).json()["id"]
    made = {text: world.call("post", f"/harnesses/{where}/judge-questions", json={"question": text}).json()["id"]
            for where, text in (("default", "Is it rude?"), (harness, "Is the currency missing?"))}
    listed = world.get(f"/harnesses/{harness}/judge-questions").json()
    assert [q["question"] for q in listed["own"]] == ["Is the currency missing?"]
    assert [q["question"] for q in listed["inherited"]] == ["Is it rude?"]

    report = world.report()
    [run] = world.seed(report, {})
    judge.yes, judge.second = ("Is it rude?",), {f"custom:{made['Is it rude?']}": PROBLEM}
    judge.run(run)
    [j] = world.trace(report)
    [own] = [c for c in j["checks"] if c["source"] != "builtin"]
    assert (own["question"], own["issue"]) == ("Is it rude?", "custom")
    assert [i["id"] for i in world.found('judge.question:"rude"')["items"]] == [run]


def test_rewording_a_question_leaves_past_results_as_asked(world, judge):
    made = world.call("post", "/harnesses/default/judge-questions", json={"question": "Is it rude?"}).json()
    report = world.report()
    [run] = world.seed(report, {})
    judge.run(run)
    edited = world.call("put", f"/judge/questions/{made['id']}", json={"question": "Is it too long?"}).json()
    assert edited["id"] != made["id"]
    assert [q["id"] for q in world.get("/harnesses/default/judge-questions").json()["own"]] == [edited["id"]]
    assert "Is it rude?" in {c["question"] for c in world.trace(report)[0]["checks"]}
    assert world.call("delete", f"/judge/questions/{edited['id']}").status_code == 200
    assert world.call("delete", f"/judge/questions/{edited['id']}").json()["error_code"] == "judge.question_not_found"


def test_questions_have_limits(world):
    path = "/harnesses/default/judge-questions"
    for bad in ("", "  a ", "x" * 301):
        assert world.call("post", path, json={"question": bad}).status_code == 422
    limit = world.get(path).json()["limit"]
    for i in range(limit):
        assert world.call("post", path, json={"question": f"Question {i}?"}).status_code == 200
    over = world.call("post", path, json={"question": "One more?"})
    assert over.json()["error_code"] == "judge.question_limit" and over.json()["params"]["limit"] == limit


def test_members_neither_see_nor_change_what_is_checked(world):
    made = world.call("post", "/harnesses/default/judge-questions", json={"question": "Is it rude?"}).json()["id"]
    for method, path in (("get", "/judge/models"), ("get", "/harnesses/default/judge-questions"),
                         ("post", "/harnesses/default/judge-questions"), ("put", f"/judge/questions/{made}"),
                         ("delete", f"/judge/questions/{made}")):
        kwargs = {"json": {"question": "Mine now?"}} if method in ("post", "put") else {}
        assert world.call(method, path, as_member=True, **kwargs).status_code == 403, (method, path)
    [kept] = world.get("/harnesses/default/judge-questions").json()["own"]
    assert (kept["id"], kept["question"]) == (made, "Is it rude?")


def test_an_agents_manager_sees_problems_but_not_the_organizations_questions(world, judge):
    made = world.call("post", "/harnesses/default/judge-questions", json={"question": "Is it rude?"}).json()["id"]
    report = world.report()
    [run] = world.seed(report, {"exposed": [world.agent], "used": [world.agent]})
    judge.yes, judge.first = ("Is it rude?",), {"right_data": "wrong"}
    judge.second = {f"custom:{made}": PROBLEM, "right_data": {**PROBLEM, "why": "Gross, not net."}}
    judge.run(run)
    granted = world.call("post", f"/organizations/{world.org}/resource-grants", json={
        "resource_type": "data_source", "resource_id": world.agent, "principal_type": "user",
        "principal_id": world.member_id, "permissions": ["manage"]})
    assert granted.status_code == 200, granted.text

    [j] = world.trace(report, as_member=True)
    assert _by_key(j)["right_data"]["why"] == "Gross, not net."
    [own] = [c for c in j["checks"] if c["source"] != "builtin"]
    assert (own["issue"], own["verdict"]) == ("custom", "confirmed")
    assert "Is it rude?" not in json.dumps(j) and PROBLEM["why"] not in json.dumps(j)
    found = world.get("/console/diagnosis/runs", as_member=True, q='judge.question:"rude"').json()
    assert found["items"] == [], "searching must not give the question away"


def test_settings_reject_values_that_make_no_sense(world):
    for key, value in (("judge_recheck_percent", 101), ("judge_recheck_percent", -1)):
        r = world.call("put", "/organization/settings", json={"config": {key: {"value": value}}})
        assert r.status_code in (400, 422), (key, value)


def test_eval_runs_and_their_problems_stay_out_of_review(world, judge):
    """An eval run has a judge of its own; it never becomes a live problem."""
    report = world.report()
    runs = world.seed(report, *[{"is_eval_run": True, "exposed": [world.agent], "used": [world.agent]}] * 6)
    judge.first, judge.second = {"right_data": "wrong"}, {"right_data": PROBLEM}
    judge.run(*runs)
    assert [i for i in world.get("/review").json()["items"] if i["type"] == "answer_problem"] == []
