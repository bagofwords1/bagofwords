"""Cost console: monthly granularity and per-item series on /console/metrics/cost.

Contract (see docs/feedback-loops/2026-12-05-cost-metrics-monthly.md):
  * ``granularity=month`` buckets the timeseries into dense "YYYY-MM" periods
    covering the whole requested range, empty months included.
  * ``item_series=true`` adds a dense ``series`` to every breakdown item over
    the same periods.
  * Every series reconciles: per-period sums across items equal the overall
    timeseries, an item's series sums to the item's totals, and the timeseries
    sums to the headline KPIs. That holds for tokens too, where cache tokens are
    counted once whatever the provider.
  * The default (``granularity=day``, no ``item_series``) is unchanged.
"""
import uuid
from datetime import datetime

import pytest

from app.dependencies import async_session_maker
from app.models.llm_model import LLMModel
from app.models.llm_provider import LLMProvider
from app.models.llm_usage_record import LLMUsageRecord


def _headers(token: str, org_id: str) -> dict:
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


async def _seed_usage(org_id: str, records: list[dict]) -> dict:
    # No public API writes LLM usage without calling a real LLM, so usage rows
    # (and the provider/model they point at) are the one thing seeded directly.
    async with async_session_maker() as db:
        suffix = uuid.uuid4().hex[:6]
        prov_a = LLMProvider(organization_id=org_id, name=f"Anthropic {suffix}", provider_type="anthropic")
        prov_o = LLMProvider(organization_id=org_id, name=f"OpenAI {suffix}", provider_type="openai")
        db.add_all([prov_a, prov_o])
        await db.flush()
        models = {
            "claude": LLMModel(organization_id=org_id, provider_id=prov_a.id,
                               name=f"Claude {suffix}", model_id="claude-sonnet-4-5"),
            "gpt": LLMModel(organization_id=org_id, provider_id=prov_o.id,
                            name=f"GPT {suffix}", model_id="gpt-5"),
        }
        db.add_all(models.values())
        await db.flush()
        provider_of = {"claude": "anthropic", "gpt": "openai"}
        for r in records:
            m = models[r["model"]]
            db.add(LLMUsageRecord(
                scope="planner", scope_ref_id=None, organization_id=org_id,
                llm_model_id=m.id, model_id=m.model_id, provider_type=provider_of[r["model"]],
                prompt_tokens=r["prompt"], completion_tokens=r["completion"],
                cache_read_tokens=r.get("cache_read", 0), cache_creation_tokens=r.get("cache_write", 0),
                input_cost_usd=r["cost"] / 2, output_cost_usd=r["cost"] / 2, total_cost_usd=r["cost"],
                created_at=r["at"],
            ))
        await db.commit()
        return {k: str(v.id) for k, v in models.items()}


# Spread across Sep and Nov 2026, nothing in Oct, and records right at the
# month edges so a boundary bug moves spend into the wrong bucket.
RECORDS = [
    {"model": "claude", "at": datetime(2026, 9, 2, 10), "prompt": 1200, "completion": 300,
     "cache_read": 4000, "cache_write": 500, "cost": 0.042},
    {"model": "gpt", "at": datetime(2026, 9, 30, 23, 59, 30), "prompt": 5000, "completion": 700,
     "cache_read": 3000, "cost": 0.031},
    {"model": "claude", "at": datetime(2026, 11, 1, 0, 0, 5), "prompt": 800, "completion": 900, "cost": 0.017},
    {"model": "gpt", "at": datetime(2026, 11, 18, 14), "prompt": 2500, "completion": 100, "cost": 0.0093},
    {"model": "gpt", "at": datetime(2026, 11, 30, 23, 0), "prompt": 100, "completion": 50, "cost": 0.0011},
    # Outside the queried range: must not appear anywhere.
    {"model": "claude", "at": datetime(2026, 12, 1, 0, 0, 1), "prompt": 99999, "completion": 1, "cost": 9.0},
]


@pytest.fixture
def cost_world(bootstrap_admin, enterprise_license):
    import asyncio
    admin = bootstrap_admin("costadmin")
    model_ids = asyncio.run(_seed_usage(admin["org_id"], RECORDS))
    return {**admin, "models": model_ids}


def _get(test_client, w, **params):
    return test_client.get("/api/console/metrics/cost",
                           headers=_headers(w["token"], w["org_id"]), params=params)


def _approx(a, b):
    return abs(a - b) < 1e-6


@pytest.mark.e2e
@pytest.mark.parametrize("group_by", ["model", "provider", "scope"])
def test_monthly_series_are_dense_and_reconcile(cost_world, test_client, group_by):
    resp = _get(test_client, cost_world, group_by=group_by, granularity="month", item_series="true",
                start_date="2026-09-01T00:00:00", end_date="2026-11-30T00:00:00")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["granularity"] == "month"
    periods = [p["date"] for p in body["timeseries"]]
    assert periods == ["2026-09", "2026-10", "2026-11"]

    by_period = {p["date"]: p for p in body["timeseries"]}
    assert _approx(by_period["2026-09"]["cost_usd"], 0.042 + 0.031)
    assert by_period["2026-10"]["cost_usd"] == 0 and by_period["2026-10"]["calls"] == 0
    assert _approx(by_period["2026-11"]["cost_usd"], 0.017 + 0.0093 + 0.0011)
    assert [by_period[p]["calls"] for p in periods] == [2, 0, 3]

    # Timeseries reconciles with the headline KPIs.
    assert _approx(sum(p["cost_usd"] for p in body["timeseries"]), body["total_cost_usd"])
    assert sum(p["tokens"] for p in body["timeseries"]) == body["total_tokens"]
    assert sum(p["calls"] for p in body["timeseries"]) == body["total_calls"] == 5

    assert body["items"], body
    for item in body["items"]:
        series = item["series"]
        assert [p["date"] for p in series] == periods, item
        assert _approx(sum(p["cost_usd"] for p in series), item["total_cost_usd"])
        assert sum(p["tokens"] for p in series) == item["total_tokens"]
        assert sum(p["calls"] for p in series) == item["total_calls"]

    # Per period, the items add up to the overall timeseries.
    for i, period in enumerate(periods):
        assert _approx(sum(it["series"][i]["cost_usd"] for it in body["items"]), by_period[period]["cost_usd"])
        assert sum(it["series"][i]["tokens"] for it in body["items"]) == by_period[period]["tokens"]


@pytest.mark.e2e
def test_monthly_per_model_matches_seeded_spend(cost_world, test_client):
    resp = _get(test_client, cost_world, group_by="model", granularity="month", item_series="true",
                start_date="2026-09-01T00:00:00", end_date="2026-11-30T00:00:00")
    assert resp.status_code == 200, resp.text
    items = {it["key"]: it for it in resp.json()["items"]}
    claude = {p["date"]: p for p in items[cost_world["models"]["claude"]]["series"]}
    gpt = {p["date"]: p for p in items[cost_world["models"]["gpt"]]["series"]}

    assert _approx(claude["2026-09"]["cost_usd"], 0.042) and _approx(claude["2026-11"]["cost_usd"], 0.017)
    assert _approx(gpt["2026-09"]["cost_usd"], 0.031) and _approx(gpt["2026-11"]["cost_usd"], 0.0104)
    # Anthropic reports cache tokens beside prompt_tokens (counted once, added);
    # OpenAI folds cache reads inside prompt_tokens (not added again).
    assert claude["2026-09"]["tokens"] == 1200 + 300 + 4000 + 500
    assert gpt["2026-09"]["tokens"] == 5000 + 700


@pytest.mark.e2e
def test_partial_month_range_only_counts_days_in_range(cost_world, test_client):
    resp = _get(test_client, cost_world, granularity="month",
                start_date="2026-09-15T00:00:00", end_date="2026-11-10T00:00:00")
    assert resp.status_code == 200, resp.text
    by_period = {p["date"]: p for p in resp.json()["timeseries"]}
    assert list(by_period) == ["2026-09", "2026-10", "2026-11"]
    assert _approx(by_period["2026-09"]["cost_usd"], 0.031)   # the Sep 2 record is out of range
    assert _approx(by_period["2026-11"]["cost_usd"], 0.017)   # only Nov 1 is in range


@pytest.mark.e2e
def test_default_request_stays_daily_without_item_series(cost_world, test_client):
    resp = _get(test_client, cost_world, start_date="2026-11-01T00:00:00", end_date="2026-11-30T00:00:00")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["granularity"] == "day"
    assert len(body["timeseries"]) == 30
    assert body["timeseries"][0]["date"] == "2026-11-01"
    assert all(it.get("series") is None for it in body["items"])


@pytest.mark.e2e
def test_daily_item_series_reconcile(cost_world, test_client):
    resp = _get(test_client, cost_world, group_by="model", item_series="true",
                start_date="2026-11-01T00:00:00", end_date="2026-11-30T00:00:00")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    for item in body["items"]:
        assert [p["date"] for p in item["series"]] == [p["date"] for p in body["timeseries"]]
        assert _approx(sum(p["cost_usd"] for p in item["series"]), item["total_cost_usd"])


@pytest.mark.e2e
def test_unknown_granularity_is_rejected(cost_world, test_client):
    resp = _get(test_client, cost_world, granularity="week")
    assert resp.status_code == 422, resp.text


@pytest.mark.e2e
def test_plain_member_cannot_read_monthly_cost(cost_world, test_client, invite_user_to_org):
    member = invite_user_to_org(org_id=cost_world["org_id"], admin_token=cost_world["token"])
    resp = test_client.get("/api/console/metrics/cost", params={"granularity": "month", "item_series": "true"},
                           headers=_headers(member["token"], cost_world["org_id"]))
    assert resp.status_code == 403, resp.text
