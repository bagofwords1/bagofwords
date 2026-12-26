"""
RBAC end-to-end coverage for custom decisions (a yes/no check on an agent
run and what a yes does).

Permission model under test:
    the organization's decisions  — `manage_settings` (organization admins)
    a harness's own decisions     — whoever may edit that harness
    a harness's change to an organization decision — the harness's editors,
        and only while the organization has not locked the decision

World (same roles as the harness tests):
    admin    — full_admin (org owner)
    manager  — custom role with manage_harnesses (not manage_settings)
    creator  — custom role with create_harnesses
    plain    — member, no harness permission
"""
import asyncio
import os
import uuid

import pytest


def _hdr(who, org_id):
    return {"Authorization": f"Bearer {who['token']}", "X-Organization-Id": str(org_id)}


def _name(prefix="harness"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Api:
    def __init__(self, client, org_id):
        self.client, self.org_id = client, org_id

    def harness(self, who, **body):
        body.setdefault("name", _name())
        r = self.client.post("/api/harnesses", json=body, headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return r.json()

    def delete_harness(self, who, harness_id):
        return self.client.delete(f"/api/harnesses/{harness_id}", headers=_hdr(who, self.org_id))

    def list(self, who, where="default"):
        return self.client.get(f"/api/harnesses/{where}/decisions", headers=_hdr(who, self.org_id))

    def listed(self, who, where="default"):
        r = self.list(who, where)
        assert r.status_code == 200, r.text
        return r.json()

    def create(self, who, where="default", **body):
        body.setdefault("question", f"Is this about {_name('topic')}?")
        return self.client.post(f"/api/harnesses/{where}/decisions", json=body, headers=_hdr(who, self.org_id))

    def created(self, who, where="default", **body):
        r = self.create(who, where, **body)
        assert r.status_code == 200, r.text
        return r.json()

    def update(self, who, decision_id, **body):
        return self.client.put(f"/api/harnesses/decisions/{decision_id}", json=body, headers=_hdr(who, self.org_id))

    def delete(self, who, decision_id):
        return self.client.delete(f"/api/harnesses/decisions/{decision_id}", headers=_hdr(who, self.org_id))

    def override(self, who, harness_id, decision_id, action):
        return self.client.put(f"/api/harnesses/{harness_id}/decisions/{decision_id}/override",
                               json={"action": action}, headers=_hdr(who, self.org_id))


@pytest.fixture
def world(test_client, enterprise_license, bootstrap_admin, invite_user_to_org, create_role, assign_role):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]

    def _member(permission=None):
        m = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
        if permission:
            role = create_role(name=_name(permission), permissions=[permission],
                               user_token=admin["token"], org_id=org_id)
            assert role.status_code == 200, role.json()
            r = assign_role(role_id=role.json()["id"], principal_type="user", principal_id=m["user_id"],
                            user_token=admin["token"], org_id=org_id)
            assert r.status_code in (200, 201), r.json()
        return m

    return {
        "org_id": org_id, "api": Api(test_client, org_id), "admin": admin,
        "manager": _member("manage_harnesses"), "creator": _member("create_harnesses"), "plain": _member(),
    }


def _for_run(org_id, harness_id=None):
    """What a run with this harness would ask, read the way the agent does:
    through the service, in a fresh engine bound to the test database."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models.organization import Organization
    from app.services.harness_decision_service import harness_decision_service

    url = (os.environ["TEST_DATABASE_URL"]
           .replace("sqlite://", "sqlite+aiosqlite://", 1)
           .replace("postgresql://", "postgresql+asyncpg://", 1))

    async def go():
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                org = await db.get(Organization, str(org_id))
                return await harness_decision_service.for_run(db, org, harness_id)
        finally:
            await engine.dispose()
    return asyncio.run(go())


# ── the organization's decisions ─────────────────────────────────────────

@pytest.mark.e2e
def test_only_an_organization_admin_changes_the_organizations_decisions(world):
    api = world["api"]
    made = api.created(world["admin"], action="block", note="Not here.")
    for who in ("manager", "creator", "plain"):
        assert api.create(world[who]).status_code == 403, who
        assert api.update(world[who], made["id"], action="record").status_code == 403, who
        assert api.delete(world[who], made["id"]).status_code == 403, who
    assert [d["id"] for d in api.listed(world["admin"])["own"]] == [made["id"]]
    assert api.listed(world["admin"])["own"][0]["action"] == "block"


@pytest.mark.e2e
def test_every_member_can_read_the_organizations_decisions_but_only_admins_may_edit(world):
    api = world["api"]
    api.created(world["admin"])
    assert api.listed(world["admin"])["can_edit"] is True
    for who in ("manager", "creator", "plain"):
        got = api.listed(world[who])
        assert len(got["own"]) == 1 and got["can_edit"] is False, who


@pytest.mark.e2e
def test_a_decision_round_trips_what_was_set(world):
    api = world["api"]
    body = dict(question="Is this anomaly a fraud signal?", yes_when="A refund over $500 within a day.",
                when="step", sensitivity="high", action="tell", note="List the evidence.",
                reads_result=True, reads_instructions=True, is_locked=True)
    made = api.created(world["admin"], **body)
    assert {k: made[k] for k in body} == body
    assert made["source"] == "organization"
    changed = api.update(world["admin"], made["id"], action="block", note="", is_locked=False)
    assert changed.status_code == 200, changed.text
    assert changed.json()["action"] == "block" and changed.json()["note"] is None
    assert changed.json()["is_locked"] is False and changed.json()["question"] == body["question"]


@pytest.mark.e2e
def test_reading_the_latest_result_needs_a_per_step_decision(world):
    api = world["api"]
    made = api.created(world["admin"], when="turn", reads_result=True)
    assert made["reads_result"] is False
    stepped = api.created(world["admin"], when="step", reads_result=True)
    back = api.update(world["admin"], stepped["id"], when="turn")
    assert back.json()["reads_result"] is False


@pytest.mark.e2e
@pytest.mark.parametrize("body", [
    {"question": ""}, {"question": "ab"}, {"question": "x" * 301},
    {"action": "allow"}, {"when": "sometimes"}, {"sensitivity": "extreme"},
    {"note": "n" * 501}, {"yes_when": "y" * 1001},
])
def test_an_invalid_decision_is_refused(world, body):
    assert world["api"].create(world["admin"], **body).status_code == 422


@pytest.mark.e2e
def test_there_is_a_limit_to_how_many_decisions_ride_in_a_call(world):
    api = world["api"]
    limit = api.listed(world["admin"])["limit"]
    for _ in range(limit):
        api.created(world["admin"])
    over = api.create(world["admin"])
    assert over.status_code == 422 and over.json()["error_code"] == "harness.decision_limit"
    # A harness has its own allowance.
    harness = api.harness(world["admin"])
    assert api.create(world["admin"], harness["id"]).status_code == 200


# ── a harness's own decisions ────────────────────────────────────────────

@pytest.mark.e2e
def test_whoever_may_edit_a_harness_edits_its_decisions(world):
    api = world["api"]
    mine = api.harness(world["creator"])
    made = api.created(world["creator"], mine["id"], action="block")
    assert made["source"] == "harness"
    # manage_harnesses edits any harness; a plain member none.
    assert api.update(world["manager"], made["id"], action="record").status_code == 200
    assert api.create(world["plain"], mine["id"]).status_code == 403
    assert api.update(world["plain"], made["id"], action="tell").status_code == 403
    assert api.delete(world["plain"], made["id"]).status_code == 403
    assert api.delete(world["creator"], made["id"]).status_code == 200
    assert api.listed(world["creator"], mine["id"])["own"] == []


@pytest.mark.e2e
def test_a_harness_decision_cannot_be_locked(world):
    api = world["api"]
    harness = api.harness(world["admin"])
    made = api.created(world["admin"], harness["id"], is_locked=True)
    assert made["is_locked"] is False


@pytest.mark.e2e
def test_someone_who_cannot_use_a_private_harness_cannot_read_its_decisions(world):
    api = world["api"]
    private = api.harness(world["creator"])
    api.created(world["creator"], private["id"])
    assert api.list(world["plain"], private["id"]).status_code == 403
    public = api.harness(world["admin"], is_public=True)
    got = api.listed(world["plain"], public["id"])
    assert got["can_edit"] is False


@pytest.mark.e2e
def test_a_harness_lists_its_own_and_the_organizations(world):
    api = world["api"]
    org = api.created(world["admin"], action="block")
    harness = api.harness(world["creator"])
    own = api.created(world["creator"], harness["id"], action="tell")
    got = api.listed(world["creator"], harness["id"])
    assert [d["id"] for d in got["own"]] == [own["id"]]
    assert [(d["id"], d["effective_action"], d["override"]) for d in got["inherited"]] == [(org["id"], "block", None)]


@pytest.mark.e2e
def test_deleting_a_harness_takes_its_decisions_with_it(world):
    api = world["api"]
    harness = api.harness(world["admin"])
    made = api.created(world["admin"], harness["id"])
    assert api.delete_harness(world["admin"], harness["id"]).status_code == 200
    assert api.update(world["admin"], made["id"], action="block").status_code == 404


# ── a harness changing an organization decision ──────────────────────────

@pytest.mark.e2e
def test_a_harness_changes_an_unlocked_organization_decision_for_itself_only(world):
    api = world["api"]
    org = api.created(world["admin"], action="block")
    a = api.harness(world["creator"])
    b = api.harness(world["creator"])
    r = api.override(world["creator"], a["id"], org["id"], "off")
    assert r.status_code == 200 and r.json()["effective_action"] == "off"
    assert api.listed(world["creator"], a["id"])["inherited"][0]["override"] == "off"
    assert api.listed(world["creator"], b["id"])["inherited"][0]["effective_action"] == "block"
    assert api.listed(world["admin"])["own"][0]["action"] == "block"
    # Back to what the organization set.
    assert api.override(world["creator"], a["id"], org["id"], None).json()["override"] is None


@pytest.mark.e2e
@pytest.mark.parametrize("action", ["off", "record", "tell"])
def test_a_locked_organization_decision_cannot_be_changed_by_any_harness(world, action):
    api = world["api"]
    org = api.created(world["admin"], action="block", is_locked=True)
    harness = api.harness(world["admin"])
    r = api.override(world["admin"], harness["id"], org["id"], action)
    assert r.status_code == 403 and r.json()["error_code"] == "harness.decision_locked"


@pytest.mark.e2e
def test_locking_later_cancels_a_change_a_harness_already_made(world):
    api = world["api"]
    org = api.created(world["admin"], action="block")
    harness = api.harness(world["creator"])
    assert api.override(world["creator"], harness["id"], org["id"], "off").status_code == 200
    assert [d.id for d in _for_run(world["org_id"], harness["id"])] == []
    assert api.update(world["admin"], org["id"], is_locked=True).status_code == 200
    assert [(d.id, d.action) for d in _for_run(world["org_id"], harness["id"])] == [(org["id"], "block")]
    assert api.listed(world["creator"], harness["id"])["inherited"][0]["effective_action"] == "block"


@pytest.mark.e2e
def test_only_the_harness_editors_change_what_it_does_with_an_organization_decision(world):
    api = world["api"]
    org = api.created(world["admin"])
    harness = api.harness(world["creator"])
    assert api.override(world["plain"], harness["id"], org["id"], "off").status_code == 403
    assert api.override(world["manager"], harness["id"], org["id"], "off").status_code == 200


@pytest.mark.e2e
def test_an_override_names_an_organization_decision_of_this_organization(world):
    api = world["api"]
    harness = api.harness(world["admin"])
    own = api.created(world["admin"], harness["id"])
    assert api.override(world["admin"], harness["id"], own["id"], "off").status_code == 404
    assert api.override(world["admin"], harness["id"], str(uuid.uuid4()), "off").status_code == 404
    assert api.override(world["admin"], harness["id"], api.created(world["admin"])["id"], "delete").status_code == 422


# ── what a run asks ──────────────────────────────────────────────────────

@pytest.mark.e2e
def test_a_run_asks_the_organizations_decisions_and_its_harnesss(world):
    api = world["api"]
    org_block = api.created(world["admin"], action="block")
    org_off = api.created(world["admin"], action="record")
    harness = api.harness(world["admin"])
    own = api.created(world["admin"], harness["id"], action="tell", note="n")
    api.override(world["admin"], harness["id"], org_off["id"], "off")
    assert [d.id for d in _for_run(world["org_id"])] == [org_block["id"], org_off["id"]]
    got = _for_run(world["org_id"], harness["id"])
    assert [(d.id, d.action, d.source) for d in got] == [
        (org_block["id"], "block", "organization"), (own["id"], "tell", "harness")]


@pytest.mark.e2e
def test_a_deleted_decision_is_no_longer_asked(world):
    api = world["api"]
    made = api.created(world["admin"])
    assert api.delete(world["admin"], made["id"]).status_code == 200
    assert _for_run(world["org_id"]) == []
    assert api.delete(world["admin"], made["id"]).status_code == 404


# ── tenant isolation and sign-in ─────────────────────────────────────────

@pytest.mark.e2e
def test_another_organizations_decisions_do_not_exist(world, bootstrap_admin):
    api = world["api"]
    made = api.created(world["admin"])
    other = bootstrap_admin("other")
    theirs = Api(api.client, other["org_id"])
    assert theirs.listed(other)["own"] == []
    assert theirs.update(other, made["id"], action="block").status_code == 404
    assert theirs.delete(other, made["id"]).status_code == 404
    harness = theirs.harness(other)
    assert theirs.override(other, harness["id"], made["id"], "off").status_code == 404
    assert api.listed(world["admin"])["own"][0]["action"] == made["action"]


@pytest.mark.e2e
def test_decision_routes_need_a_signed_in_member(world, test_client):
    for method, url in [("get", "/api/harnesses/default/decisions"), ("post", "/api/harnesses/default/decisions"),
                        ("put", f"/api/harnesses/decisions/{uuid.uuid4()}"),
                        ("delete", f"/api/harnesses/decisions/{uuid.uuid4()}")]:
        r = getattr(test_client, method)(url, **({"json": {}} if method in ("post", "put") else {}))
        assert r.status_code in (401, 403), (method, url, r.status_code)


# ── actions that name a model or an agent, and who answers ───────────────

@pytest.fixture
def models(world):
    """A chat model and a decision model in the organization (never called)."""
    api, admin = world["api"], world["admin"]
    r = api.client.post("/api/llm/providers", headers=_hdr(admin, api.org_id), json={
        "name": _name("provider"), "provider_type": "openai",
        "credentials": {"api_key": "sk-not-a-real-key", "base_url": "http://127.0.0.1:9/v1"},
        "models": [
            {"model_id": _name("chat"), "name": "Chat model", "is_custom": True},
            {"model_id": _name("dec"), "name": "Decision model", "is_custom": True,
             "model_kind": "decision", "config": {"decision_format": "openai"}},
        ],
    })
    assert r.status_code == 200, r.text
    by_name = {}
    for kind in ("chat", "decision"):
        listed = api.client.get("/api/llm/models", params={"kind": kind}, headers=_hdr(admin, api.org_id)).json()
        by_name.update({m["name"]: m["id"] for m in listed})
    return {"chat": by_name["Chat model"], "decision": by_name["Decision model"]}


@pytest.mark.e2e
def test_use_model_names_a_chat_model_of_this_organization(world, models):
    api = world["api"]
    made = api.created(world["admin"], action="use_model", target_id=models["chat"])
    assert (made["target_id"], made["target_name"]) == (models["chat"], "Chat model")
    for bad in (None, str(uuid.uuid4()), models["decision"]):
        r = api.create(world["admin"], action="use_model", target_id=bad)
        assert r.status_code == 422 and r.json()["error_code"] == "harness.decision_target_invalid", bad


@pytest.mark.e2e
def test_add_agent_names_an_agent_of_this_organization(world, sqlite_data_source, bootstrap_admin):
    api, admin = world["api"], world["admin"]
    agent = sqlite_data_source(name=_name("agent"), user_token=admin["token"], org_id=world["org_id"], is_public=True)
    made = api.created(admin, action="add_agent", target_id=agent["id"])
    assert made["target_id"] == agent["id"] and made["target_name"]
    assert api.create(admin, action="add_agent").status_code == 422
    other = bootstrap_admin("other")
    theirs = Api(api.client, other["org_id"])
    assert theirs.create(other, action="add_agent", target_id=agent["id"]).status_code == 422


@pytest.mark.e2e
def test_an_action_that_names_nothing_stores_no_target(world, models):
    api = world["api"]
    made = api.created(world["admin"], action="use_model", target_id=models["chat"])
    changed = api.update(world["admin"], made["id"], action="tell")
    assert changed.status_code == 200 and changed.json()["target_id"] is None
    fresh = api.created(world["admin"], action="start_fresh", target_id=models["chat"])
    assert fresh["target_id"] is None


@pytest.mark.e2e
def test_a_decision_may_name_the_model_that_answers_it(world, models):
    api = world["api"]
    for kind in ("decision", "chat"):
        made = api.created(world["admin"], answered_by=models[kind])
        assert made["answered_by"] == models[kind] and made["answered_by_name"]
    assert api.create(world["admin"], answered_by=str(uuid.uuid4())).status_code == 422
    cleared = api.update(world["admin"], made["id"], answered_by=None)
    assert cleared.status_code == 200 and cleared.json()["answered_by"] is None


@pytest.mark.e2e
@pytest.mark.parametrize("action,shown", [("block", False), ("record", False), ("tell", True), ("start_fresh", True)])
def test_what_shows_in_the_conversation_follows_the_action_unless_set(world, action, shown):
    api = world["api"]
    made = api.created(world["admin"], action=action)
    assert made["show_in_conversation"] is shown
    flipped = api.update(world["admin"], made["id"], show_in_conversation=not shown)
    assert flipped.json()["show_in_conversation"] is (not shown)


@pytest.mark.e2e
def test_a_harness_cannot_switch_an_organization_decision_to_an_action_with_a_target(world):
    api = world["api"]
    org = api.created(world["admin"], action="record")
    harness = api.harness(world["admin"])
    for action in ("use_model", "add_agent", "start_fresh"):
        assert api.override(world["admin"], harness["id"], org["id"], action).status_code == 422, action


@pytest.mark.e2e
def test_a_harness_may_name_its_decision_model(world, models):
    api = world["api"]
    catalog = api.client.get("/api/harnesses/catalog", headers=_hdr(world["admin"], api.org_id)).json()
    setting = next(s for s in catalog["settings"] if s["key"] == "default_decision_model_id")
    assert setting["picker"] == "decision_model" and setting["group"] == "decisions"
    made = api.harness(world["admin"], config={"default_decision_model_id": models["decision"]})
    assert made["config"] == {"default_decision_model_id": models["decision"]}


@pytest.mark.e2e
def test_a_cleaning_rule_keeps_the_kinds_it_covers(world):
    api, admin = world["api"], world["admin"]
    made = api.created(admin, action="clean_context", when="step", clean_kinds=["files", "tables"])
    assert made["clean_kinds"] == ["tables", "files"] and made["show_in_conversation"] is False
    [listed] = [d for d in api.listed(admin)["own"] if d["id"] == made["id"]]
    assert listed["clean_kinds"] == ["tables", "files"]
    # Something else edited: the kinds stay. All four: everything. Another action: none.
    assert api.update(admin, made["id"], sensitivity="high").json()["clean_kinds"] == ["tables", "files"]
    every = ["tables", "files", "searches", "instructions"]
    assert api.update(admin, made["id"], clean_kinds=every).json()["clean_kinds"] is None
    api.update(admin, made["id"], clean_kinds=["files"])
    assert api.update(admin, made["id"], action="tell").json()["clean_kinds"] is None
    assert api.create(admin, action="clean_context", clean_kinds=["emails"]).status_code == 422
