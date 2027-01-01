"""A folder conversation stays usable after its first question.

A folder rule is loaded into a run when the user can reach at least one of the
tables it references. Continuing the conversation follows the same rule: what
the first question was allowed to load never blocks the second one. When every
referenced table is out of reach afterwards, it still fails closed.

An agent the user was added to with "Can query" (a membership with no listed
permissions) counts as reachable for both questions too.

Only the per-user table answer is stubbed; routes and checks run real.
"""

import pytest

from app.ai.context.builders.instruction_context_builder import InstructionContextBuilder
from tests.e2e.rbac.test_mcp_folder_scope import World

pytestmark = pytest.mark.e2e


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key):
    return World(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key)


@pytest.fixture
def chat(world, refresh_schema, monkeypatch):
    """A Viewer's folder conversation, and the set of table ids hidden from them."""
    folder = world.folder("Finance")
    agent = world.agent("ledger", folder)
    refresh_schema(data_source_id=agent, user_token=world.admin["token"], org_id=world.org)
    tables = world.api(world.admin, "GET", f"data_sources/{agent}/full_schema?page=1&page_size=50").json()["tables"][:2]
    assert len(tables) == 2
    viewer = world.user()
    world.share(folder, viewer, "Viewer")
    rule = world.api(world.admin, "POST", "instructions", {
        "text": "Join both tables.", "status": "published", "folder_ids": [folder], "data_source_ids": [],
        "references": [{"object_type": "datasource_table", "object_id": t["id"], "display_text": t["name"],
                        "relation_type": "scope"} for t in tables],
    }).json()["id"]
    hidden = set()

    async def refused(self, ids):
        mine = self.current_user and str(self.current_user.id) == str(viewer["user_id"])
        return set(ids) & hidden if mine else set()

    monkeypatch.setattr(InstructionContextBuilder, "_get_user_inaccessible_table_ids", refused)

    def start():
        rid = world.mcp(viewer, "create_report", {"title": "chat", "agent_folder_ids": [folder]})["report_id"]
        return rid, rule

    return world, viewer, folder, [str(t["id"]) for t in tables], hidden, start


def _continue(world, viewer, folder, rid):
    change = world.api(viewer, "PUT", f"reports/{rid}", {"data_sources": [], "agent_folder_ids": [folder]}, ok=False)
    ask = world.api(viewer, "POST", f"reports/{rid}/completions", {"prompt": {"content": "and last month?"}}, ok=False)
    return change, ask


@pytest.mark.parametrize("n_hidden", [0, 1])
def test_a_rule_the_run_loaded_does_not_block_the_next_question(chat, n_hidden):
    world, viewer, folder, tables, hidden, start = chat
    hidden.update(tables[:n_hidden])
    rid, rule = start()

    context = world.mcp(viewer, "get_context", {"report_id": rid})
    assert "_error" not in context, context
    assert rule in {i["id"] for i in context["instructions"]}
    change, ask = _continue(world, viewer, folder, rid)
    assert change.status_code == 200, change.text
    # No model is configured here, so the question stops after the access check.
    assert ask.status_code != 404, ask.text


def test_losing_every_table_of_a_used_rule_still_closes_the_chat(chat):
    world, viewer, folder, tables, hidden, start = chat
    rid, _ = start()
    hidden.update(tables)

    for response in _continue(world, viewer, folder, rid):
        assert response.status_code == 404, response.text
        assert response.json()["error_code"] == "report.not_found"
        assert "access" in response.json()["detail"]
    assert world.api(viewer, "GET", f"reports/{rid}", ok=False).status_code == 200


def test_an_agent_shared_with_can_query_does_not_block_the_next_question(world):
    """The agent's own share dialog, next to a folder: everything is granted,
    and only the second question used to be refused."""
    folder = world.folder("Finance")
    world.agent("ledger", folder)
    extra = world.agent("orders")
    viewer = world.user()
    world.share(folder, viewer, "Viewer")
    path = f"data_sources/{extra}/members"
    world.api(world.admin, "POST", path, {"principal_type": "user", "principal_id": viewer["user_id"]})
    rid = world.mcp(viewer, "create_report", {
        "title": "chat", "agent_folder_ids": [folder], "data_source_ids": [extra]})["report_id"]

    def go_on():
        change = world.api(viewer, "PUT", f"reports/{rid}",
                           {"data_sources": [extra], "agent_folder_ids": [folder]}, ok=False)
        ask = world.api(viewer, "POST", f"reports/{rid}/completions", {"prompt": {"content": "and now?"}}, ok=False)
        return change, ask

    change, ask = go_on()
    assert change.status_code == 200, change.text
    assert ask.status_code != 404, ask.text

    # Taking the agent away still closes the chat for changes.
    world.api(world.admin, "DELETE", f"{path}/{viewer['user_id']}")
    assert [r.status_code for r in go_on()] == [404, 404]
