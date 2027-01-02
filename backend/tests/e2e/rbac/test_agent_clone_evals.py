"""Evals when cloning an agent: copy or leave out.

Contracts:
- copy: every eval that targets the source gets a copy that targets the clone,
  with its checks and status; the source's evals are as they were.
- Copies sit in the clone's own suites, named "<suite> (<clone>)".
- What a copy mentions (agent, tables, saved queries, instructions) is the
  clone's.
- An eval that also targets other agents keeps them, and its copy is a draft, so
  their self-learning runs what it ran before. When the cloner may not
  manage evals there it is left out, and only counted.
- Agent-less evals already run against the clone, and a folder's own are the
  folder's: not copied.
- A self-learning setting narrowed to suites follows the clone's copies, and
  never widens. It does not run on the clone because of the cloning itself, only
  from the next change on.
- A suite's YAML, exported and imported back, updates that suite and no other.
- Every kind of eval, wherever it is filed, comes across column for column, and runs.
"""
import uuid

import pytest

from tests.e2e.rbac.test_agent_clone import _clone, _h, _tables, world  # noqa: F401  (fixture)
from tests.e2e.rbac.test_run_eval_folder import _run_eval
from tests.e2e.test_smart_instructions_planner_prompt import llm  # noqa: F401  (fixture)

pytestmark = pytest.mark.e2e


def _call(test_client, world, method, path, actor="admin", **kw):
    r = test_client.request(method, f"/api{path}", headers=_h(world[actor]["token"], world["org_id"]), **kw)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _suite(test_client, world, name, agent_id=None):
    return _call(test_client, world, "POST", "/tests/suites", json={"name": name, "data_source_id": agent_id})["id"]


def _case(test_client, world, suite_id, name, agents, prompt=None, rules=()):
    return _call(test_client, world, "POST", f"/tests/suites/{suite_id}/cases", json={
        "name": name, "prompt_json": prompt or {"content": f"{name}?"},
        "expectations_json": {"spec_version": 1, "rules": list(rules)}, "data_source_ids_json": agents,
    })


def _suites(test_client, world, agent_id):
    return {s["id"]: s["name"] for s in _call(test_client, world, "GET", "/tests/suites",
                                             params={"data_source_id": agent_id, "limit": 100})}


def _cases(test_client, world, agent_id):
    """{name: case} of the evals that name the agent."""
    rows = _call(test_client, world, "GET", "/tests/cases", params={"data_source_id": agent_id, "limit": 200})
    return {c["name"]: c for c in rows if agent_id in (c["data_source_ids_json"] or [])}


def _agent(test_client, world):
    return _call(test_client, world, "POST", "/data_sources", json={
        "name": f"Other {uuid.uuid4().hex[:6]}", "connection_ids": [world["sql"]]})["id"]


def test_evals_are_copied_onto_the_clone_in_suites_of_its_own(test_client, world):
    src = world["agent"]["id"]
    own, shared = _suite(test_client, world, "Revenue checks", src), _suite(test_client, world, "Company")
    rule = {"type": "tool.calls", "tool": "create_data", "min_calls": 1}
    _case(test_client, world, own, "Total", [src], rules=[rule])
    draft = _case(test_client, world, own, "Half done", [src])
    _call(test_client, world, "PATCH", f"/tests/cases/{draft['id']}/status", json={"status": "draft"})
    _case(test_client, world, shared, "By region", [src])
    _case(test_client, world, shared, "For everyone", [])
    before = _cases(test_client, world, src)

    body = _clone(test_client, world, {"name": "Twin"}).json()
    clone = body["data_source"]["id"]
    assert body["summary"]["evals"]["copied"] == 3 and body["summary"]["evals"]["skipped"] == []
    copies, suites = _cases(test_client, world, clone), _suites(test_client, world, clone)
    assert {n: (c["status"], c["data_source_ids_json"], suites[c["suite_id"]]) for n, c in copies.items()} == {
        "Total": ("active", [clone], "Revenue checks (Twin)"),
        "Half done": ("draft", [clone], "Revenue checks (Twin)"),
        "By region": ("active", [clone], "Company (Twin)"),
    }
    assert copies["Total"]["expectations_json"] == before["Total"]["expectations_json"]
    assert _cases(test_client, world, src) == before


def test_none_leaves_them_out(test_client, world):
    src = world["agent"]["id"]
    _case(test_client, world, _suite(test_client, world, "Checks", src), "Total", [src])
    clone = _clone(test_client, world, {"evals": "none"}).json()["data_source"]["id"]
    assert _cases(test_client, world, clone) == {} and _suites(test_client, world, clone) == {}
    assert _clone(test_client, world, {"evals": "link"}).status_code == 422


def test_what_an_eval_mentions_is_the_clones(test_client, world):
    agent = world["agent"]
    src, name = agent["id"], agent["name"]
    table = _tables(test_client, world, src)[world["target"]]
    rule = _call(test_client, world, "POST", "/instructions", json={
        "text": "Revenue is net of refunds", "status": "published", "category": "general", "data_source_ids": [src]})
    query = _call(test_client, world, "POST", "/entities", json={
        "type": "model", "title": "Revenue", "slug": "revenue", "status": "published", "data_source_ids": [src],
        "code": "def generate_df(ds_clients, excel_files):\n    return None\n", "data": {}})
    _case(test_client, world, _suite(test_client, world, "Checks", src), "Total", [src], prompt={
        "content": f'@"{name}" revenue from {query["id"]}',
        "mentions": [{"name": "DATA SOURCES", "items": [{"id": src, "name": name}]},
                     {"name": "TABLES", "items": [{"id": table["id"], "name": table["name"], "datasource_id": src}]},
                     {"name": "INSTRUCTIONS", "items": [{"id": rule["id"], "title": "Net"}]}],
    }, rules=[{"type": "judge", "prompt": f'Uses @"{name}"'},
              {"type": "field", "target": {"category": "tool:create_data", "field": "code"},
               "matcher": {"type": "text.contains", "value": query["id"]}},
              {"type": "field", "target": {"category": "judge", "field": "prompt"},
               "matcher": {"type": "text.equals", "value": f'Uses @"{name}"'}}])

    clone = _clone(test_client, world).json()["data_source"]
    copy = _cases(test_client, world, clone["id"])["Total"]
    for old in (src, name, table["id"], rule["id"], query["id"]):
        assert old not in str(copy), old
    [new_query] = _call(test_client, world, "GET", "/entities", params={"data_source_ids": clone["id"]})
    groups = {g["name"]: g["items"][0] for g in copy["prompt_json"]["mentions"]}
    assert groups["DATA SOURCES"] == {"id": clone["id"], "name": clone["name"]}
    assert groups["TABLES"]["id"] == _tables(test_client, world, clone["id"])[world["target"]]["id"]
    new_rule = _call(test_client, world, "GET", f"/instructions/{groups['INSTRUCTIONS']['id']}")
    assert [d["id"] for d in new_rule["data_sources"]] == [clone["id"]]
    assert copy["prompt_json"]["content"] == f'@"{clone["name"]}" revenue from {new_query["id"]}'
    judge, field, old_judge = copy["expectations_json"]["rules"]
    assert judge["prompt"] == old_judge["matcher"]["value"] == f'Uses @"{clone["name"]}"' and field["matcher"]["value"] == new_query["id"]


def test_an_eval_on_several_agents_needs_authority_over_all_of_them(test_client, world, grant_resource):
    src, other = world["agent"]["id"], _agent(test_client, world)
    suite = _suite(test_client, world, "Routing", src)
    _case(test_client, world, suite, "Alone", [src])
    _case(test_client, world, suite, "Which agent", [other, src])
    for conn in (world["sql"], world["api"]):
        r = grant_resource(resource_type="connection", resource_id=conn, principal_type="user",
                           principal_id=world["manager"]["user_id"], permissions=["create_data_sources"],
                           user_token=world["admin"]["token"], org_id=world["org_id"])
        assert r.status_code in (200, 201), r.text

    body = _clone(test_client, world).json()
    clone = body["data_source"]["id"]
    copy = _cases(test_client, world, clone)["Which agent"]
    assert (copy["data_source_ids_json"], copy["status"]) == ([other, clone], "draft")
    assert [(c["name"], c["reason"]) for c in body["summary"]["evals"]["to_check"]] == [
        ("Which agent", "also_tests_other_agents")]
    # What the other agent's self-learning runs is what it ran before.
    assert _call(test_client, world, "GET", f"/data_sources/{other}/automation")["eval_case_count"] == 1

    r = _clone(test_client, world, actor="manager")
    assert r.status_code == 201, r.text
    part = r.json()["summary"]["evals"]
    assert part["copied"] == 1 and [s["reason"] for s in part["skipped"]] == ["other_agent_unmanaged"]
    assert "Which agent" not in r.text  # they can't see that eval
    assert set(_cases(test_client, world, r.json()["data_source"]["id"])) == {"Alone"}


@pytest.mark.parametrize("evals", ["copy", "none"])
def test_narrowed_self_learning_follows_the_copies(test_client, world, evals):
    """Never wider than the source's: leaving out evals must not turn "these
    suites" into "every suite"."""
    src = world["agent"]["id"]
    gate, mixed, shared = (_suite(test_client, world, n, a) for n, a in (("Gate", src), ("Mixed", src), ("Company", None)))
    for suite, name, agents in ((gate, "Total", [src]), (mixed, "Mine", [src]), (mixed, "No PII", []), (shared, "All", [])):
        _case(test_client, world, suite, name, agents)
    path, chosen = "/data_sources/{}/automation", [gate, mixed, shared]
    _call(test_client, world, "PATCH", path.format(src), json={"mode": "eval_review", "suite_ids": chosen})
    clone = _clone(test_client, world, {"evals": evals, "name": "Twin"}).json()["data_source"]["id"]
    new = {name: i for i, name in _suites(test_client, world, clone).items()}
    # "Mixed" also holds an eval for every agent, the clone included.
    expected = [new["Gate (Twin)"], mixed, new["Mixed (Twin)"], shared] if evals == "copy" else chosen
    assert _call(test_client, world, "GET", path.format(clone))["effective"]["suite_ids"] == expected
    assert _call(test_client, world, "GET", path.format(src))["effective"]["suite_ids"] == chosen


@pytest.mark.parametrize("instructions", ["copy", "link"])
def test_cloning_does_not_check_the_clone(test_client, world, create_instruction, monkeypatch, instructions):
    """The clone's instructions go live with it; that alone must not run its
    copied evals. The next change does, and only for the agents it concerns:
    a linked instruction is the source's too, a global one is everyone's."""
    from app.services.agent_reliability_service import AgentReliabilityService as Service
    from tests.fixtures.aio import run

    scheduled, checked = [], []

    async def check(self, db, org, ds, trigger, **kw):
        checked.append(str(ds.id))

    monkeypatch.setattr(Service, "schedule_for_build", lambda self, **kw: scheduled.append(kw))
    monkeypatch.setattr(Service, "run_automation", check)

    def checked_by_last_build():
        checked.clear()
        kw = dict(scheduled[-1])
        run(Service()._run_build_fanout(kw.pop("organization_id"), kw.pop("build_id"), **kw))
        return set(checked)

    def instruction(text, *agents):
        create_instruction(text=text, data_source_ids=list(agents), status="published",
                           user_token=world["admin"]["token"], org_id=world["org_id"])

    src = world["agent"]["id"]
    _case(test_client, world, _suite(test_client, world, "Own", src), "Total", [src])
    instruction("Amounts are in USD.", src)
    before = len(scheduled)
    clone = _clone(test_client, world, {"instructions": instructions}).json()["data_source"]["id"]
    assert len(scheduled) == before + 1
    assert checked_by_last_build() == ({src} if instructions == "link" else set())

    instruction("Weeks start on Sunday.", clone)
    assert len(scheduled) == before + 2
    assert checked_by_last_build() == {clone}

    instruction("Answer in short sentences.")
    assert {src, clone} <= checked_by_last_build()


def test_suites_of_the_same_name_stay_apart(test_client, world):
    src = world["agent"]["id"]
    for home in (src, None):
        _case(test_client, world, _suite(test_client, world, "Checks", home), "Total", [src])
    clone = _clone(test_client, world, {"name": "Twin"}).json()["data_source"]["id"]
    assert sorted(_suites(test_client, world, clone).values()) == ["Checks (Twin 2)", "Checks (Twin)"]


def test_checks_on_code_look_for_the_clones_clients(test_client, world):
    src, name = world["agent"]["id"], world["agent"]["name"]
    conn = next(c["name"] for c in _call(test_client, world, "GET", f"/data_sources/{src}")["connections"] if c["id"] == world["sql"])
    values = [f'ds_clients["{name}:{conn}"]', f"{name}:{conn}", f'ds_clients["{name}"]', f'["{name}"]', f'"Pre-{name}:{conn}"']
    _case(test_client, world, _suite(test_client, world, "Code", src), "Client", [src], rules=[
        _field("code", {"type": "text.contains", "value": v}) for v in values
    ] + [_field("code", {"type": "text.regex", "pattern": rf'ds_clients\["{name}:{conn}"\]'})])
    body = _clone(test_client, world, {"name": "Twin"}).json()
    clone = body["data_source"]["id"]
    assert [(c["name"], c["reason"]) for c in body["summary"]["evals"]["to_check"]] == [("Client", "names_source_agent")]
    rules = [r["matcher"] for r in _cases(test_client, world, clone)["Client"]["expectations_json"]["rules"]]
    # A quoted name that is not a key may be any word, and another agent's key is not ours.
    assert [r["value"] for r in rules[:-1]] == [
        f'ds_clients["Twin:{conn}"]', f"Twin:{conn}", 'ds_clients["Twin"]', *values[3:]]
    import re
    assert re.search(rules[-1]["pattern"], f'x = ds_clients["Twin:{conn}"].execute_query()')


@pytest.mark.parametrize("pattern", [
    r"""ds_clients\[["']Sales \(EU\):wh["']\]""", r"""ds_clients\.get\("Sales\ \(EU\):wh"\)""",
    r"""ds_clients\[\"Sales \(EU\)\"\]""", r"""ds_clients\[["']Sales \(EU\)["']\]""", r"""Sales \(EU\):wh""",
])
def test_regex_checks_follow_however_they_are_written(pattern):
    import re
    from app.services.agent_clone_evals import _names_source, _rename_keys

    keys = {"Sales (EU)": "Twin+", "Sales (EU):wh": "Twin+:wh"}
    code = re.sub(r"\\(.)", r"\1", pattern.replace("""["']""", '"'))
    assert re.search(pattern, code)
    out = _rename_keys(pattern, keys, re.escape)
    assert re.search(out, code.replace("Sales (EU)", "Twin+")) and not re.search(out, code)

    def named(text):
        return _names_source({"rules": [{"target": {"field": "code"}, "matcher": {"pattern": text}}]}, ["Sales (EU)"])
    assert named(pattern) and not named(out) and named('ds_clients["Sales (EU):') and not named('"Pre-Sales (EU):wh"')


def test_a_judge_check_naming_a_table_keeps_it(test_client, world):
    """The agent is named like one of its tables; the eval's mentions say which is meant."""
    src = world["agent"]["id"]
    table = _tables(test_client, world, src)[world["target"]]
    _call(test_client, world, "PUT", f"/data_sources/{src}", json={"name": table["name"]})
    text = f'Uses @"{table["name"]}"'
    mentions = [{"name": "TABLES", "items": [{"id": table["id"], "name": table["name"], "datasource_id": src}]}]
    _case(test_client, world, _suite(test_client, world, "Own", src), "Total", [src],
          prompt={"content": text, "mentions": mentions}, rules=[{"type": "judge", "prompt": text}])
    clone = _clone(test_client, world, {"name": "Twin"}).json()["data_source"]["id"]
    copy = _cases(test_client, world, clone)["Total"]
    assert copy["prompt_json"]["content"] == copy["expectations_json"]["rules"][0]["prompt"] == text


def test_a_suites_yaml_goes_back_to_that_suite(test_client, world):
    src = world["agent"]["id"]
    suite = _suite(test_client, world, "Nightly", src)
    _case(test_client, world, suite, "Total", [src])
    clone = _clone(test_client, world, {"name": "Twin"}).json()["data_source"]["id"]
    _clone(test_client, world, {"name": "Third"})
    h = _h(world["admin"]["token"], world["org_id"])
    for agent, suite_id in ((clone, next(iter(_suites(test_client, world, clone)))), (src, suite)):
        name = _suites(test_client, world, agent)[suite_id]
        text = test_client.get(f"/api/tests/suites/{suite_id}/export", headers=h).text
        assert test_client.get(f"/api/evals/{name}.yaml", headers=h).text == text
        cases = {a: _cases(test_client, world, a)["Total"]["id"] for a in (src, clone)}
        for path in ("/tests/suites/import", "/evals/apply"):
            done = _call(test_client, world, "POST", path, content=text)
            assert (done.get("suite_id") or done.get("id")) == suite_id, done
        assert {a: _cases(test_client, world, a)["Total"]["id"] for a in (src, clone)} == cases


# ── every kind of eval, in every place one can be filed ────────────────────

def _field(field, matcher, category="tool:create_data"):
    return {"type": "field", "target": {"category": category, "field": field}, "matcher": matcher}


_RULES = {
    "text.contains": _field("code", {"type": "text.contains", "value": "sum"}),
    "text.not_contains": _field("code", {"type": "text.not_contains", "value": "drop"}),
    "text.equals": _field("question", {"type": "text.equals", "value": "Which year?"}, "tool:clarify"),
    "text.regex": _field("code", {"type": "text.regex", "pattern": "gr.*by"}),
    "number.cmp": _field("rows_count", {"type": "number.cmp", "op": "gte", "value": 5}),
    "list.contains_any": _field("tables", {"type": "list.contains_any", "values": ["a", "b"]}),
    "list.contains_all": _field("columns", {"type": "list.contains_all", "values": ["x"]}),
    "length.cmp": _field("visualization_ids", {"type": "length.cmp", "op": "gt", "value": 0}, "tool:create_artifact"),
    "tool.calls": {"type": "tool.calls", "tool": "create_data", "min_calls": 0, "max_calls": 9, "turn": 1},
    "ordering": {"type": "ordering", "mode": "flexible", "sequence": [{"tool_or_bind": "create_data"}]},
    "phase": {"type": "phase", "phase": "knowledge", "occurred": False},
    "judge": {"type": "judge", "prompt": "Is it right?", "model": "gpt-x", "phase": "main"},
    "judge, older shape": _field("prompt", {"type": "text.equals", "value": "Is it right?"}, "judge"),
}
_KINDS = {
    **{name: {"expectations_json": {"spec_version": 1, "order_mode": "flexible", "rules": [rule]}}
       for name, rule in _RULES.items()},
    "no checks": {"expectations_json": {}},
    "draft": {"status": "draft"},
    "auto draft": {"status": "draft", "auto_generated": True, "tags_json": ["auto", "feedback"]},
    "archived": {"status": "archived"},
    "several turns": {"additional_turns_json": [{"prompt": {"content": "And by month?"}}, {"prompt": {"content": "Why?"}}]},
    "fixtures": {"fixtures_json": {"instructions": [{"text": "Net of refunds", "category": "general"}]}},
    "prompt options": {"prompt_json": {"content": "Q", "mode": "deep", "model_id": "gpt-x", "reasoning_effort": "high",
                                       "files": ["f1"], "mentions": []}},
}


@pytest.mark.parametrize("in_folder", [False, True], ids=["top-level", "in-a-folder"])
def test_every_kind_of_eval_in_every_place(test_client, world, in_folder):
    """Rows are written and read in the database: some shapes only come from
    chat, feedback or YAML, and the API doesn't return every column."""
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.eval import TestCase, TestSuite
    from app.models.folder import folder_eval_suites
    from tests.fixtures.aio import run

    src, other = world["agent"]["id"], _agent(test_client, world)
    folder = _call(test_client, world, "POST", "/folders", json={"name": "Dept"})["id"]
    inner = _call(test_client, world, "POST", "/folders", json={"name": "Team", "parent_id": folder})["id"]
    if in_folder:
        _call(test_client, world, "PUT", f"/folders/items/agent/{src}/placement", json={"parent_id": inner})
    # place: (suite, targets, name of the copy's suite; None = stays behind)
    places = {
        "agent suite": (_suite(test_client, world, "Own", src), [src], "Own (Twin)"),
        "agent suite, two agents": (_suite(test_client, world, "Pairs", src), [other, src], "Pairs (Twin)"),
        "agent drafts": (_suite(test_client, world, "Drafts", src), [src], "Drafts (Twin)"),
        "org drafts": (_suite(test_client, world, "Drafts"), [src], "Drafts (Twin 2)"),
        "org suite": (_suite(test_client, world, "Company"), [src], "Company (Twin)"),
        "other agent's suite": (_suite(test_client, world, "Theirs", other), [src], "Theirs (Twin)"),
        "agent suite shown in a folder": (_suite(test_client, world, "Shown", src), [src], "Shown (Twin)"),
        "org suite, no agent": (_suite(test_client, world, "Everyone"), [], None),
        "org suite, agent never set": (_suite(test_client, world, "Everyone 2"), None, None),
        "other agent only": (_suite(test_client, world, "Not ours", other), [other], None),
        "deleted suite": (_suite(test_client, world, "Gone", src), [src], None),
        "folder suite": (_call(test_client, world, "POST", f"/folders/{folder}/knowledge/evals", json={"name": "Routing"})["id"], [], None),
        "folder suite, pinned": (_call(test_client, world, "POST", f"/folders/{inner}/knowledge/evals", json={"name": "Pinned"})["id"], [src], None),
    }
    _call(test_client, world, "PUT", f"/folders/{folder}/knowledge/evals/{places['agent suite shown in a folder'][0]}")

    async def seed():
        async with async_session_maker() as db:
            for place, (suite_id, targets, _) in places.items():
                for kind, values in _KINDS.items():
                    db.add(TestCase(**{"suite_id": suite_id, "name": f"{place} | {kind}", "prompt_json": {"content": kind},
                                       "expectations_json": {"rules": []}, "data_source_ids_json": targets, **values}))
            gone = TestCase(suite_id=places["agent suite"][0], name="deleted", prompt_json={}, expectations_json={},
                            data_source_ids_json=[src])
            db.add(gone)
            await db.flush()
            for row in (gone, await db.get(TestSuite, places["deleted suite"][0])):
                row.deleted_at = row.created_at
            await db.commit()

    async def rows():
        async with async_session_maker() as db:
            cases = {str(c.id): {k.key: getattr(c, k.key) for k in TestCase.__table__.columns}
                     for c in await db.scalars(select(TestCase))}
            # JSON columns left empty are SQL NULL, not the text 'null'.
            nulls = {c.key: set(await db.scalars(select(TestCase.id).where(c.is_(None))))
                     for c in (TestCase.additional_turns_json, TestCase.tags_json, TestCase.fixtures_json)}
            suites = {str(s.id): s for s in await db.scalars(select(TestSuite))}
            shown = set(await db.scalars(select(folder_eval_suites.c.suite_id)))
            return cases, suites, shown, nulls

    run(seed())
    before, suites_before, shown_before, _ = run(rows())
    body = _clone(test_client, world, {"name": "Twin"}).json()
    clone = body["data_source"]["id"]
    after, suites, shown, nulls = run(rows())

    assert {i: after[i] for i in before} == before  # nothing that was there changed
    assert shown == shown_before  # and no folder shows the clone's
    new = {c["name"]: c for i, c in after.items() if i not in before}
    originals = {c["name"]: c for c in before.values()}
    expected = {f"{place} | {kind}": where for place, (_, _, where) in places.items() if where for kind in _KINDS}
    assert set(new) == set(expected) and len(after) - len(before) == len(expected)
    assert body["summary"]["evals"]["copied"] == len(expected) and body["summary"]["evals"]["skipped"] == []
    for name, copy in new.items():
        old, suite = originals[name], suites[copy["suite_id"]]
        assert (suite.name, str(suite.data_source_id), suite.owner_folder_id) == (expected[name], clone, None), name
        assert copy["data_source_ids_json"] == [clone if a == src else a for a in old["data_source_ids_json"]], name
        changed = {k for k in copy if copy[k] != old[k]} - {"id", "created_at", "updated_at"}
        # Active on another agent too: the copy waits as a draft.
        waits = {"status"} if len(old["data_source_ids_json"]) > 1 and old["status"] == "active" else set()
        assert changed == {"suite_id", "data_source_ids_json"} | waits, (name, changed)
        assert not waits or copy["status"] == "draft", name
        assert all((copy["id"] in ids) == (copy[k] is None) for k, ids in nulls.items()), name
    assert len({s.id for i, s in suites.items() if i not in suites_before}) == len(set(expected.values()))
    listed = _cases(test_client, world, clone)
    assert set(listed) == set(expected)


def test_copied_evals_run_on_the_clone(test_client, world, llm, create_llm_provider_and_models, monkeypatch):  # noqa: F811
    """The agent loop and the evaluator are real, only the LLM is faked: a copy
    ends as its original does, each on its own agent."""
    from app.dependencies import async_session_maker
    from app.models.eval import TestCase
    from app.services.test_run_service import TestRunService
    from tests.fixtures.aio import run

    monkeypatch.setenv("OPENAI_API_KEY_TEST", "local-test-double")
    monkeypatch.setattr(TestRunService, "_schedule_eval_wake", lambda self, run_id: None)
    create_llm_provider_and_models(user_token=world["admin"]["token"], org_id=world["org_id"])
    src = world["agent"]["id"]
    suite = _suite(test_client, world, "Own", src)

    async def seed():
        async with async_session_maker() as db:
            for kind, values in _KINDS.items():
                if values.get("status", "active") == "active" and kind != "prompt options":
                    db.add(TestCase(**{"suite_id": suite, "name": kind, "prompt_json": {"content": kind},
                                       "expectations_json": {"rules": []}, "data_source_ids_json": [src], **values}))
            await db.commit()

    run(seed())
    clone = _clone(test_client, world).json()["data_source"]["id"]
    who = {"user_id": world["admin"]["user_id"], "org": world["org_id"]}

    def outcome(agent):
        report = _call(test_client, world, "POST", "/reports", json={"title": "Evals", "mode": "training"})["id"]
        [suite_id] = _suites(test_client, world, agent)
        out, results, done = run(_run_eval(who, {"suite_id": suite_id}, report))
        assert out["success"], out
        assert all(targets == [agent] for *_, targets in results), results
        names = {c["id"]: n for n, c in _cases(test_client, world, agent).items()}
        rows = _call(test_client, world, "GET", f"/tests/runs/{done.id}/results")
        return {names[x["case_id"]]: (x["status"], [r.get("status") for r in (x["result_json"] or {}).get("rule_results", [])])
                for x in rows}

    original = outcome(src)
    assert original["tool.calls"][0] == original["several turns"][0] == original["no checks"][0] == "pass", original
    assert original["number.cmp"][0] != "pass"
    assert outcome(clone) == original
