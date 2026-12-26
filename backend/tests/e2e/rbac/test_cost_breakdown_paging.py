"""GET /console/metrics/cost/breakdown: spend per user / group, one page at a time.

Contract:
  * pages walk every row exactly once, highest spend first, and add up to the
    headline total;
  * search narrows rows and the row count, ignoring case, on name or email;
  * another organization's groups never appear and never count spend twice;
  * spend of a user in no group is separate from spend with no user;
  * per-item series need a small page; org admins may read, plain members not.
"""
import asyncio
import uuid
from datetime import datetime

import pytest

from app.dependencies import async_session_maker
from app.models.group import Group
from app.models.group_membership import GroupMembership
from app.models.llm_model import LLMModel
from app.models.llm_provider import LLMProvider
from app.models.llm_usage_record import LLMUsageRecord
from app.models.organization import Organization
from app.models.user import User
from tests.fixtures.http import auth_headers as _headers

USERS = 23
RANGE = {"start_date": "2026-11-01T00:00:00", "end_date": "2026-11-30T00:00:00"}


async def _seed(org_id: str) -> dict:
    # Usage rows have no public write API, and this many users would need as
    # many sign-ups, so both are seeded directly.
    tag = uuid.uuid4().hex[:6]
    async with async_session_maker() as db:
        prov = LLMProvider(organization_id=org_id, name=f"P {tag}", provider_type="anthropic")
        other_org = Organization(name=f"Other {tag}")
        db.add_all([prov, other_org])
        await db.flush()
        model = LLMModel(organization_id=org_id, provider_id=prov.id, name=f"M {tag}", model_id="claude-sonnet-4-5")
        users = [User(name=f"Person {i:02d}", email=f"p{i:02d}-{tag}@Example.com", hashed_password="x",
                      is_active=True, is_superuser=False, is_verified=True) for i in range(USERS)]
        sales = Group(organization_id=org_id, name=f"Sales_{tag}")
        ops = Group(organization_id=org_id, name=f"Ops {tag}")
        foreign = Group(organization_id=other_org.id, name=f"Foreign {tag}")
        db.add_all([model, *users, sales, ops, foreign])
        await db.flush()
        # User 0 is in two of this org's groups, user 1 in one of them and in
        # another org's group, user 2 only in the other org's group.
        for group, user in ((sales, 0), (ops, 0), (sales, 1), (foreign, 1), (foreign, 2)):
            db.add(GroupMembership(group_id=group.id, user_id=users[user].id))

        def usage(user_id, cost, day):
            return LLMUsageRecord(
                scope="planner", organization_id=org_id, user_id=user_id, llm_model_id=model.id,
                model_id=model.model_id, provider_type="anthropic", prompt_tokens=100, completion_tokens=10,
                cache_read_tokens=5, cache_creation_tokens=0, input_cost_usd=cost, output_cost_usd=0,
                total_cost_usd=cost, created_at=datetime(2026, 11, day, 12))
        # Costs tie in pairs, so paging also has to be stable across ties.
        costs = [float(1 + i // 2) for i in range(USERS)]
        for user, cost in zip(users, costs):
            db.add_all([usage(user.id, cost / 2, 3), usage(user.id, cost / 2, 20)])
        db.add(usage(None, 4.5, 7))
        await db.commit()
        return {"tag": tag, "users": [str(u.id) for u in users], "costs": costs, "total": sum(costs) + 4.5,
                "sales": str(sales.id), "ops": str(ops.id), "foreign": str(foreign.id)}


@pytest.fixture
def world(bootstrap_admin, enterprise_license):
    admin = bootstrap_admin("costpages")
    return {**admin, **asyncio.run(_seed(admin["org_id"]))}


@pytest.fixture
def breakdown(world, test_client):
    def _get(status=200, **params):
        resp = test_client.get("/api/console/metrics/cost/breakdown",
                               headers=_headers(world["token"], world["org_id"]), params={**RANGE, **params})
        assert resp.status_code == status, resp.text
        return resp.json()
    return _get


@pytest.mark.e2e
def test_pages_cover_every_user_once_in_cost_order(world, breakdown):
    rows, offset = [], 0
    while True:
        page = breakdown(group_by="user", limit=7, offset=offset)
        assert page["total_items"] == USERS + 1  # plus the unattributed row
        if not page["items"]:
            break
        assert len(page["items"]) <= 7
        rows += page["items"]
        offset += 7
    keys = [r["key"] for r in rows]
    assert sorted(keys) == sorted([*world["users"], "__unattributed__"])
    costs = [r["total_cost_usd"] for r in rows]
    assert costs == sorted(costs, reverse=True)
    assert sum(costs) == pytest.approx(world["total"])


@pytest.mark.e2e
def test_unpaged_breakdown_returns_every_matching_row(world, breakdown):
    assert len(breakdown(group_by="user")["items"]) == USERS + 1
    assert len(breakdown(group_by="user", search="PERSON 1")["items"]) == 10


@pytest.mark.e2e
def test_search_matches_name_or_email_and_counts_all_matches(world, breakdown):
    by_name = breakdown(group_by="user", search="person 1", limit=4)
    assert by_name["total_items"] == 10 and len(by_name["items"]) == 4
    by_email = breakdown(group_by="user", search=f"P07-{world['tag']}", limit=4)
    assert [i["key"] for i in by_email["items"]] == [world["users"][7]]
    # LIKE wildcards are plain characters.
    assert breakdown(group_by="user", search="%", limit=4)["total_items"] == 0
    assert [i["key"] for i in breakdown(group_by="group", search="sales_", limit=4)["items"]] == [world["sales"]]
    assert breakdown(group_by="user", search="nobody", limit=4)["items"] == []


@pytest.mark.e2e
@pytest.mark.parametrize("limit", [None, 50])
def test_groups_are_this_orgs_only_and_split_no_group(world, breakdown, limit):
    page = breakdown(group_by="group", **({"limit": limit} if limit else {}))
    spend = {i["key"]: i["total_cost_usd"] for i in page["items"]}
    c = world["costs"]
    assert world["foreign"] not in spend
    assert spend == pytest.approx({
        world["sales"]: c[0] + c[1],       # full cost in each of a user's groups
        world["ops"]: c[0],
        "__no_group__": sum(c[2:]),        # counted once, foreign membership or not
        "__unattributed__": 4.5,
    })


@pytest.mark.e2e
@pytest.mark.parametrize("group_by", ["user", "group"])
def test_top_rows_carry_reconciling_series(world, breakdown, group_by):
    page = breakdown(group_by=group_by, limit=3, item_series="true")
    assert len(page["items"]) == 3
    for item in page["items"]:
        assert len(item["series"]) == 30
        assert sum(p["cost_usd"] for p in item["series"]) == pytest.approx(item["total_cost_usd"])
        assert sum(p["tokens"] for p in item["series"]) == item["total_tokens"]


@pytest.mark.e2e
def test_series_need_a_small_page(breakdown):
    breakdown(422, item_series="true")
    breakdown(422, item_series="true", limit=200)


@pytest.mark.e2e
def test_auto_granularity_follows_the_range(breakdown):
    assert breakdown(limit=1, granularity="auto")["granularity"] == "day"
    long = breakdown(limit=1, granularity="auto", item_series="true", start_date="2024-01-01T00:00:00")
    assert long["granularity"] == "month"
    # The newest month of a long range is present and holds the spend.
    last = long["items"][0]["series"][-1]
    assert last["date"] == "2026-11" and last["cost_usd"] > 0


@pytest.mark.e2e
def test_totals_can_be_read_without_rows(world, test_client):
    resp = test_client.get("/api/console/metrics/cost", headers=_headers(world["token"], world["org_id"]),
                           params={**RANGE, "include_items": "false"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"] == []
    assert body["total_cost_usd"] == pytest.approx(world["total"])
    assert body["total_calls"] == 2 * USERS + 1
    assert sum(p["cost_usd"] for p in body["timeseries"]) == pytest.approx(world["total"])


@pytest.mark.e2e
def test_plain_member_cannot_read_breakdown(world, test_client, invite_user_to_org):
    member = invite_user_to_org(org_id=world["org_id"], admin_token=world["token"])
    resp = test_client.get("/api/console/metrics/cost/breakdown", params={"group_by": "user", "limit": 5},
                           headers=_headers(member["token"], world["org_id"]))
    assert resp.status_code == 403, resp.text
