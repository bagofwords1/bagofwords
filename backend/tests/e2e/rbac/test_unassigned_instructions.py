"""A targeted instruction with no agent and no folder applies to nobody, and no
agent or folder view lists it. Removing a rule's last folder must not create
one; the ones older versions already left behind stay reachable for org
instruction managers (list, by id, the All-instructions total) so they can be
cleaned up, and stay hidden from everyone else."""
import asyncio
import os

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def _run_async(fn):
    url = (os.environ["TEST_DATABASE_URL"]
           .replace("sqlite://", "sqlite+aiosqlite://", 1)
           .replace("postgresql://", "postgresql+asyncpg://", 1))

    async def _go():
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                return await fn(db)
        finally:
            await engine.dispose()
    return asyncio.run(_go())


def test_last_folder_detach_refused_and_unassigned_reachable_by_managers(
    test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source
):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    member = invite_user_to_org(org_id=org, admin_token=admin["token"])

    def request(actor, method, path, params=None, **data):
        return test_client.request(
            method, "/api/" + path, params=params, json=data or None,
            headers={"Authorization": "Bearer " + actor["token"], "X-Organization-Id": org},
        )

    def listed(actor):
        page = request(actor, "GET", "instructions",
                       params={"include_own": True, "include_drafts": True, "include_archived": True, "limit": 200})
        assert page.is_success, page.text
        body = page.json()
        return {r["id"] for r in (body["items"] if isinstance(body, dict) else body)}

    folder = request(admin, "POST", "folders", name="Q4 Pilot").json()["id"]
    created = request(admin, "POST", f"folders/{folder}/knowledge/instructions",
                      title="Pilot churn rule", text="Churned after 60 days without a purchase.")
    assert created.is_success, created.text
    rule = created.json()["id"]

    # Its only folder, no agent, never global: removing it is refused, nothing changes.
    refused = request(admin, "DELETE", f"folders/{folder}/knowledge/instructions/{rule}")
    assert refused.status_code == 409, refused.text
    assert refused.json()["error_code"] == "instruction.would_have_no_target"
    in_folder = request(admin, "GET", f"folders/{folder}/knowledge/instructions").json()
    assert rule in {r["id"] for r in in_folder}

    # A rule that keeps an agent may still leave the folder.
    agent = sqlite_data_source(name="Sales", user_token=admin["token"], org_id=org)["id"]
    kept = request(admin, "POST", "instructions", title="Sales rule", text="Revenue in USD.",
                   status="published", load_mode="always", category="general",
                   folder_ids=[folder], data_source_ids=[agent])
    assert kept.is_success, kept.text
    assert request(admin, "DELETE", f"folders/{folder}/knowledge/instructions/{kept.json()['id']}").is_success

    total_before = request(admin, "GET", "instructions/counts").json()["total"]

    # Rows older versions left unassigned: same rule, its folder link gone.
    async def drop_link(db):
        from app.models.folder import folder_instructions
        await db.execute(delete(folder_instructions).where(folder_instructions.c.instruction_id == rule))
        await db.commit()
    _run_async(drop_link)

    assert rule in listed(admin)

    # Only the list route opts in: agent tools, MCP and the world graph call the
    # service without the flag and must never get a rule that applies to nobody.
    async def service_ids(db, **flags):
        from app.models.organization import Organization
        from app.models.user import User
        from app.services.instruction_service import InstructionService
        user = await db.get(User, admin["user_id"])
        result = await InstructionService().get_instructions(
            db, await db.get(Organization, org), user, limit=200, **flags)
        return {str(getattr(i, "id", None) or i["id"]) for i in result["items"]}
    assert rule not in _run_async(service_ids)
    assert rule in _run_async(lambda db: service_ids(db, include_unassigned=True))

    shown = request(admin, "GET", f"instructions/{rule}")
    assert shown.is_success, shown.text
    assert (shown.json()["scope_mode"], shown.json()["data_sources"], shown.json()["folders"]) == ("targeted", [], [])
    assert request(admin, "GET", "instructions/counts").json()["total"] == total_before

    # Everyone else still cannot see it.
    assert rule not in listed(member)
    assert request(member, "GET", f"instructions/{rule}").status_code == 404

    # The manager can clean it up.
    assert request(admin, "DELETE", f"instructions/{rule}").is_success
    assert rule not in listed(admin)


def test_bulk_agent_removal_never_leaves_folder_rule_unassigned(
    test_client, bootstrap_admin, sqlite_data_source
):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]

    def request(method, path, **data):
        return test_client.request(method, "/api/" + path, json=data or None,
                                   headers={"Authorization": "Bearer " + admin["token"], "X-Organization-Id": org})

    folder = request("POST", "folders", name="Q4 Pilot").json()["id"]
    rule = request("POST", f"folders/{folder}/knowledge/instructions",
                   title="Pilot churn rule", text="Churned after 60 days.").json()["id"]
    agent = sqlite_data_source(name="Sales", user_token=admin["token"], org_id=org)["id"]
    assert request("PUT", "instructions/bulk", ids=[rule], add_data_source_ids=[agent]).json()["failed_ids"] == []
    # With an agent it may leave its folder...
    assert request("DELETE", f"folders/{folder}/knowledge/instructions/{rule}").is_success
    # ...but then losing that agent would leave it applying to nobody: refused, unchanged.
    removed = request("PUT", "instructions/bulk", ids=[rule], remove_data_source_ids=[agent])
    assert removed.is_success, removed.text
    assert removed.json()["failed_ids"] == [rule]
    shown = request("GET", f"instructions/{rule}").json()
    assert [d["id"] for d in shown["data_sources"]] == [agent]
    assert shown["scope_mode"] == "targeted"


def test_deleting_last_agent_of_folder_rule_outside_folders_deletes_it(
    test_client, bootstrap_admin, sqlite_data_source
):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]

    def request(method, path, **data):
        return test_client.request(method, "/api/" + path, json=data or None,
                                   headers={"Authorization": "Bearer " + admin["token"], "X-Organization-Id": org})

    folder = request("POST", "folders", name="Q4 Pilot").json()["id"]
    rule = request("POST", f"folders/{folder}/knowledge/instructions",
                   title="Pilot churn rule", text="Churned after 60 days.").json()["id"]
    agent = sqlite_data_source(name="Sales", user_token=admin["token"], org_id=org)["id"]
    assert request("PUT", "instructions/bulk", ids=[rule], add_data_source_ids=[agent]).json()["failed_ids"] == []
    assert request("DELETE", f"folders/{folder}/knowledge/instructions/{rule}").is_success

    # Its agent was all that targeted it: it goes with the agent, like an agent-only rule.
    assert request("DELETE", f"data_sources/{agent}").is_success
    assert request("GET", f"instructions/{rule}").status_code == 404


def test_the_total_counts_the_folder_rules_the_list_shows(
    test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source
):
    """The badge on "All instructions" and the list behind it agree, for the
    admin and for a member who sees one folder's rules and not the other's."""
    admin = bootstrap_admin("counts")
    org = admin["org_id"]
    member = invite_user_to_org(org_id=org, admin_token=admin["token"])

    def request(actor, method, path, params=None, **data):
        r = test_client.request(method, "/api/" + path, params=params, json=data or None,
                                headers={"Authorization": "Bearer " + actor["token"], "X-Organization-Id": org})
        assert r.is_success, r.text
        return r.json()

    def numbers(actor):
        listed = request(actor, "GET", "instructions", params={
            "include_own": True, "include_drafts": True, "include_archived": True, "limit": 200})["items"]
        return request(actor, "GET", "instructions/counts")["total"], len({i["id"] for i in listed})

    start = {"admin": numbers(admin), "member": numbers(member)}
    for name in ("Shared", "Closed"):
        folder = request(admin, "POST", "folders", name=name)["id"]
        agent = sqlite_data_source(name=f"{name} agent", user_token=admin["token"], org_id=org)["id"]
        request(admin, "PUT", f"folders/items/agent/{agent}/placement", parent_id=folder)
        request(admin, "POST", f"folders/{folder}/knowledge/instructions", title=f"{name} rule", text=f"{name} only.")
        request(admin, "POST", "instructions", text=f"{name}: both.", status="published",
                folder_ids=[folder], data_source_ids=[agent])
        if name == "Shared":
            role = request(admin, "POST", f"organizations/{org}/roles", name="Shared reader", resource_grants=[
                {"resource_type": "folder", "resource_id": folder, "permissions": ["view"]}])["id"]
            request(admin, "POST", f"organizations/{org}/role-assignments", role_id=role,
                    principal_type="user", principal_id=member["user_id"])
            # Neither the member's number nor their list has someone else's draft.
            request(admin, "POST", "instructions", text="Not ready.", status="draft", folder_ids=[folder])
    for who, actor, added in (("admin", admin, 5), ("member", member, 2)):
        total, listed = numbers(actor)
        assert total == listed == start[who][0] + added, who
