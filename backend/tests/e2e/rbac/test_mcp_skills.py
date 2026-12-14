"""Skills are managed over MCP with the same tools as instructions.

Contract:
- create_instruction with kind 'skill' creates a skill: read back (MCP and the
  web API) as kind 'skill', with the description the caller gave, and
  'intelligent'. It is advertised to reports where it applies (get_context
  lists it as a skill). Without kind, it is a plain instruction, as before.
- A skill only loads on demand: asking for any other load_mode (create or
  edit) is refused, not reported as a change that never happens.
- A description is one line: newlines and runs of whitespace fold to single
  spaces, and the length cap applies to that folded value.
- list_instructions says what each item is (kind, description) and filters
  by kind; without the filter it lists both.
- edit_instruction sets and clears a skill's description and edits its text;
  the skill stays a skill and stays 'intelligent'.
- Rights are those of any instruction: a member without instruction rights on
  the agent can neither create a skill there nor edit one.
"""

import json
import uuid

import pytest


def _h(actor, org):
    return {"Authorization": "Bearer " + actor["token"], "X-Organization-Id": str(org)}


class World:
    def __init__(self, test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source,
                 enable_mcp, create_api_key):
        self.http = test_client
        self.admin = bootstrap_admin("admin")
        self.org = self.admin["org_id"]
        enable_mcp(user_token=self.admin["token"], org_id=self.org)
        self._invite = lambda: invite_user_to_org(org_id=self.org, admin_token=self.admin["token"])
        self._key = lambda actor: create_api_key(user_token=actor["token"], org_id=self.org)["key"]
        self._ds = lambda name: sqlite_data_source(name=name, user_token=self.admin["token"], org_id=self.org)
        self.admin["key"] = self._key(self.admin)

    def user(self):
        u = self._invite()
        u["key"] = self._key(u)
        return u

    def agent(self):
        return self._ds(f"agent {uuid.uuid4().hex[:6]}")["id"]

    def web_get(self, actor, path):
        r = self.http.get("/api/" + path, headers=_h(actor, self.org))
        assert r.is_success, f"GET {path}: {r.status_code} {r.text}"
        return r.json()

    def mcp(self, actor, tool, args):
        r = self.http.post("/api/mcp", headers={"X-API-Key": actor["key"]}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        assert r.status_code == 200, r.text
        result = r.json()["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            return {"_error": text}
        return json.loads(text)


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key):
    return World(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key)


SKILL_TEXT = "1. Pull the weekly totals.\n2. Compare against the prior four weeks.\n3. Name the top driver."


def _create(world, actor, **args):
    args.setdefault("text", SKILL_TEXT)
    args.setdefault("title", f"Skill {uuid.uuid4().hex[:6]}")
    return world.mcp(actor, "create_instruction", args)


def _read(world, actor, inst_id):
    out = world.mcp(actor, "read_instruction", {"instruction_id": inst_id})
    assert out.get("success"), out
    return out["instruction"]


def _list(world, actor, **filters):
    out = world.mcp(actor, "list_instructions", {"limit": 100, **filters})
    assert "_error" not in out, out
    return {i["id"]: i for i in out["instructions"]}


@pytest.mark.parametrize("load_mode_arg", [{}, {"load_mode": "intelligent"}])
def test_create_instruction_with_kind_skill_creates_a_skill(world, load_mode_arg):
    agent = world.agent()
    description = f"Use when asked why a weekly metric moved ({uuid.uuid4().hex[:4]})"
    out = _create(world, world.admin, kind="skill", description=description,
                  data_source_ids=[agent], **load_mode_arg)
    assert out["success"], out
    sid = out["instruction_id"]

    detail = _read(world, world.admin, sid)
    assert detail["kind"] == "skill"
    assert detail["description"] == description
    assert detail["load_mode"] == "intelligent"

    # The web app sees the same skill.
    web = world.web_get(world.admin, f"instructions/{sid}")
    assert web["kind"] == "skill"
    assert web["description"] == description

    # A report on its agent advertises it as a skill.
    report = world.mcp(world.admin, "create_report", {"title": "skill check", "data_source_ids": [agent]})
    assert "_error" not in report, report
    ctx = world.mcp(world.admin, "get_context", {"report_id": report["report_id"]})
    assert "_error" not in ctx, ctx
    advertised = {i["id"]: i for i in ctx["instructions"]}
    assert sid in advertised
    assert advertised[sid]["kind"] == "skill"


@pytest.mark.parametrize("load_mode", ["always", "disabled"])
def test_a_skill_refuses_any_load_mode_but_on_demand(world, load_mode):
    agent = world.agent()
    created = _create(world, world.admin, kind="skill", description="Use for X", load_mode=load_mode,
                      data_source_ids=[agent])
    assert created.get("success") is False, created
    assert created["rejected_reason"] == "invalid_load_mode"
    assert not _list(world, world.admin, data_source_id=agent), "a refused create left a row behind"

    skill = _create(world, world.admin, kind="skill", description="Use for Y", data_source_ids=[agent])
    assert skill["success"], skill
    edited = world.mcp(world.admin, "edit_instruction",
                       {"instruction_id": skill["instruction_id"], "load_mode": load_mode})
    assert edited.get("success") is False, edited
    assert edited["rejected_reason"] == "invalid_load_mode"
    assert _read(world, world.admin, skill["instruction_id"])["load_mode"] == "intelligent"


def test_create_instruction_without_kind_is_still_an_instruction(world):
    out = _create(world, world.admin, data_source_ids=[world.agent()])
    assert out["success"], out
    detail = _read(world, world.admin, out["instruction_id"])
    assert detail["kind"] == "instruction"


def test_create_instruction_rejects_a_description_longer_than_the_skill_catalog_line(world):
    out = _create(world, world.admin, kind="skill", description="x" * 161, data_source_ids=[world.agent()])
    assert "_error" in out or out.get("success") is False, out


def test_a_description_is_stored_as_one_line(world):
    words = ["Use", "when", "a", "KPI", "moved", uuid.uuid4().hex[:6]]
    one_line = " ".join(words)
    # Padding and line breaks a client adds don't count against the cap.
    messy = "\n  " + "\n".join(words[:3]) + "\t\t" + " ".join(words[3:]) + "  \n" + " " * 200
    created = _create(world, world.admin, kind="skill", description=messy, data_source_ids=[world.agent()])
    assert created["success"], created
    sid = created["instruction_id"]
    assert _read(world, world.admin, sid)["description"] == one_line

    edited = world.mcp(world.admin, "edit_instruction",
                       {"instruction_id": sid, "description": "Second\nline  " + one_line + "\n"})
    assert edited["success"], edited
    stored = _read(world, world.admin, sid)["description"]
    assert "\n" not in stored and "  " not in stored
    assert stored == "Second line " + one_line


def test_list_instructions_says_what_each_item_is_and_filters_by_kind(world):
    agent = world.agent()
    description = f"Use for churn questions {uuid.uuid4().hex[:4]}"
    skill = _create(world, world.admin, kind="skill", description=description, data_source_ids=[agent])
    rule = _create(world, world.admin, data_source_ids=[agent])
    assert skill["success"] and rule["success"], (skill, rule)
    sid, rid = skill["instruction_id"], rule["instruction_id"]

    both = _list(world, world.admin, data_source_id=agent)
    assert {sid, rid} <= set(both)
    assert both[sid]["kind"] == "skill"
    assert both[sid]["description"] == description
    assert both[rid]["kind"] == "instruction"

    skills = _list(world, world.admin, kind="skill")
    assert sid in skills and rid not in skills
    assert all(i["kind"] == "skill" for i in skills.values())

    rules = _list(world, world.admin, kind="instruction")
    assert rid in rules and sid not in rules
    assert all(i["kind"] == "instruction" for i in rules.values())


def test_edit_instruction_edits_a_skill_and_keeps_it_a_skill(world):
    out = _create(world, world.admin, kind="skill", description="Use for weekly metric moves",
                  data_source_ids=[world.agent()])
    assert out["success"], out
    sid = out["instruction_id"]

    new_description = f"Use when a KPI moved week over week {uuid.uuid4().hex[:4]}"
    edited = world.mcp(world.admin, "edit_instruction", {
        "instruction_id": sid, "description": new_description,
        "old_text": "Name the top driver.", "text": "Name the top two drivers.",
    })
    assert edited["success"], edited
    detail = _read(world, world.admin, sid)
    assert detail["kind"] == "skill"
    assert detail["load_mode"] == "intelligent"
    assert detail["description"] == new_description
    assert "Name the top two drivers." in detail["text"]

    # A description-only edit is a change on its own; "" clears it.
    cleared = world.mcp(world.admin, "edit_instruction", {"instruction_id": sid, "description": ""})
    assert cleared["success"], cleared
    assert not _read(world, world.admin, sid).get("description")


def test_member_without_instruction_rights_cannot_create_or_edit_a_skill(world):
    agent = world.agent()
    member = world.user()

    created = _create(world, member, kind="skill", description="Use for anything", data_source_ids=[agent])
    assert created.get("success") is not True, created
    assert created.get("rejected_reason") == "permission_denied" or "_error" in created, created

    skill = _create(world, world.admin, kind="skill", description="Admin skill", data_source_ids=[agent])
    assert skill["success"], skill
    edit = world.mcp(member, "edit_instruction", {"instruction_id": skill["instruction_id"],
                                                  "description": "Hijacked"})
    assert edit.get("success") is not True, edit
    assert world.web_get(world.admin, f"instructions/{skill['instruction_id']}")["description"] == "Admin skill"
