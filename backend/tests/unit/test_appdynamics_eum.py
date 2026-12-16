"""End User Monitoring (Browser + Mobile) discovery for the AppDynamics client.

`/rest/applications` lists APM applications only, so a workspace could reach
Browser and Mobile apps only if someone handed the agent their numeric IDs.
`eum_applications` finds them through the Controller, with the connection's
own credentials. These tests hold the contract:

- every visible Browser app and every Mobile child is one row, whatever order
  the controller returns them in and whatever their IDs are;
- a Mobile child is reached through its PARENT's controller ID (the child ID
  never appears in a request);
- a discovery route that is denied, missing, malformed or down is reported as
  that, never as "no apps", and never takes APM or known-ID queries with it;
- nothing is shared between principals and failures are not cached.

Everything is synthetic: see `appdynamics_synthetic.py`.
"""
from __future__ import annotations

import pandas as pd
import pytest
import requests

from app.data_sources.clients.appdynamics_client import AppDynamicsClient
from tests.unit.appdynamics_synthetic import (  # noqa: F401  (fixtures)
    BrowserApp, Estate,
    ALL_TYPES_URL, APPS_URL, BROWSER_FALLBACK_URL, CONTROLLER, ESTATES, HOUR_END_MS,
    HOUR_START_MS, MOBILE_URL, PAGE_PATH, TOKEN_URL, Queue, Response, all_types_payload,
    channel_totals, clock, greenhouse, install_controller, mobile_payload, transport,
)

RESTUI = f"{CONTROLLER}/controller/restui/"


def _client(**kw):
    defaults = dict(controller_url=CONTROLLER, account_name="greenhouse",
                    username="reader", password="controller-pw")
    defaults.update(kw)
    return AppDynamicsClient(**defaults)


def _oauth_client(**kw):
    return _client(username=None, password=None, client_name="bow_api",
                   client_secret="controller-oauth-secret", **kw)


def _status(client) -> dict:
    df = client.execute_query({"table": "eum_discovery_status"})
    return dict(zip(df["capability"], df["status"]))


# ── discovery ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("estate_name", sorted(ESTATES))
@pytest.mark.parametrize("reverse", [False, True])
def test_every_browser_app_and_mobile_child_is_one_row(transport, clock, estate_name, reverse):
    estate = ESTATES[estate_name]()
    install_controller(transport, estate, reverse=reverse)
    df = _client().execute_query({"table": "eum_applications"})

    browser = df[df["kind"] == "browser"]
    mobile = df[df["kind"] == "mobile"]
    assert set(browser["controller_application_id"]) == {b.id for b in estate.browser}
    assert dict(zip(browser["controller_application_id"], browser["display_name"])) == {
        b.id: b.name for b in estate.browser}
    # An app with no traffic is still inventory.
    assert len(browser) == len(estate.browser)

    assert set(mobile["controller_application_id"]) == {m.id for m in estate.mobile}
    assert set(mobile["mobile_app_id"]) == estate.child_ids
    assert len(mobile) == len(estate.child_ids)
    for container in estate.mobile:
        rows = mobile[mobile["controller_application_id"] == container.id]
        assert set(rows["container_name"]) == {container.name}
        assert {(r.platform, r.package_name) for r in rows.itertuples()} == {
            (c.platform, c.package) for c in container.children}
    assert set(df["discovery_status"]) == {"ok"}


def test_row_order_does_not_depend_on_controller_order(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    forward = _client().execute_query({"table": "eum_applications"})
    transport.get(ALL_TYPES_URL, all_types_payload(estate, reverse=True))
    transport.get(MOBILE_URL, mobile_payload(estate, reverse=True))
    backward = _client().execute_query({"table": "eum_applications"})
    pd.testing.assert_frame_equal(forward, backward)


def test_two_platforms_sharing_a_package_stay_two_rows(transport, clock):
    install_controller(transport, greenhouse())
    df = _client().execute_query({"table": "eum_applications"})
    sprout = df[df["package_name"] == "org.example.sprout"]
    assert sorted(sprout["platform"]) == ["Android", "iOS"]
    assert sprout["mobile_app_id"].nunique() == 2
    assert sprout["controller_application_id"].nunique() == 1


@pytest.mark.parametrize("make", [_client, _oauth_client])
def test_discovery_uses_the_connections_own_credentials(transport, clock, make):
    install_controller(transport, greenhouse())
    transport.post(TOKEN_URL, {"access_token": "tok-1", "expires_in": 300})
    make().execute_query({"table": "eum_applications"})
    restui = transport.to(RESTUI)
    assert {c.url for c in restui} == {ALL_TYPES_URL, MOBILE_URL}
    assert all(c.method == "GET" for c in restui)
    if make is _client:
        assert all(c.auth == ("reader@greenhouse", "controller-pw") for c in restui)
        assert not transport.to(TOKEN_URL)
    else:
        assert all(c.headers.get("Authorization") == "Bearer tok-1" and c.auth is None for c in restui)
    # No UI login: the only POST the client may make is the OAuth token fetch.
    assert {c.url for c in transport.calls if c.method == "POST"} <= {TOKEN_URL}


# ── APM and known-ID controls ────────────────────────────────────────────────

def test_apm_inventory_and_wildcards_never_touch_eum(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    c = _client()
    apps = c.execute_query({"table": "applications"})
    assert set(apps["id"]) == {a["id"] for a in estate.apm}
    for application in (None, "*", "all"):
        spec = {"table": "tiers"} if application is None else {"table": "tiers", "application": application}
        tiers = c.execute_query(spec)
        assert set(tiers["application_id"]) == {a["id"] for a in estate.apm}
    assert not transport.to(RESTUI)
    for eum_id in estate.controller_ids | estate.child_ids:
        assert not transport.to(f"{APPS_URL}/{eum_id}/")


@pytest.mark.parametrize("application", [8201, "8201", 9301])
def test_known_ids_work_while_discovery_is_unavailable(transport, clock, application):
    install_controller(transport, greenhouse(), discovery=False)
    transport.get(ALL_TYPES_URL, Response({"e": 1}, status=503))
    transport.get(MOBILE_URL, Response({"e": 1}, status=503))
    c = _client()
    browse = c.execute_query({"table": "metric_browse", "application": application})
    assert len(browse) == 1
    c.execute_query({"table": "metric_data", "application": application, "metric_path": PAGE_PATH,
                     "start_time": HOUR_START_MS, "end_time": HOUR_END_MS, "rollup": True})
    urls = [call.url for call in transport.calls if "/metric" in call.url]
    assert urls == [f"{APPS_URL}/{int(application)}/metrics", f"{APPS_URL}/{int(application)}/metric-data"]
    assert not transport.to(RESTUI), "a known ID must not wait on discovery"


def test_discovery_can_be_turned_off(transport, clock):
    install_controller(transport, greenhouse(), discovery=False)
    c = _client(eum_discovery=False)
    with pytest.raises(ValueError) as exc:
        c.execute_query({"table": "eum_applications"})
    assert "numeric" in str(exc.value)
    assert _status(c) == {"browser_applications": "disabled", "mobile_containers": "disabled",
                          "mobile_children": "disabled"}
    assert "eum_applications" in {t.name for t in c.get_schemas()}
    df = c.execute_query({"table": "metric_data", "application": 8201, "metric_path": PAGE_PATH,
                          "start_time": HOUR_START_MS, "end_time": HOUR_END_MS, "rollup": True})
    assert list(df["sum"]) == [600]
    assert not transport.to(RESTUI)


# ── metric routing ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("estate_name", sorted(ESTATES))
def test_channel_totals_come_from_leaves_under_the_parent_id(transport, clock, estate_name):
    estate = ESTATES[estate_name]()
    install_controller(transport, estate)
    result = channel_totals(_client())

    assert result["total"] == estate.leaf_total
    assert result["totals"]["browser"] == sum((b.page_sum or 0) + (b.ajax_sum or 0) for b in estate.browser)
    # "No data" is a different answer from zero requests.
    assert result["no_data"] == sorted(b.id for b in estate.browser if b.page_sum is None)

    metric_calls = [c for c in transport.calls if "/metric" in c.url]
    requested_ids = {int(c.url.split("/rest/applications/")[1].split("/")[0]) for c in metric_calls}
    assert requested_ids == estate.controller_ids
    assert not (requested_ids & (estate.child_ids - estate.controller_ids)), \
        "a Mobile child ID must never be used as an application ID"


def test_parent_aggregate_is_distinguishable_from_the_leaves(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    c = _client()
    window = {"start_time": HOUR_START_MS, "end_time": HOUR_END_MS, "rollup": True}
    parent = c.execute_query({"table": "metric_data", "application": 9301,
                              "metric_path": "Mobile|Requests per Minute", **window})
    ios = c.execute_query({"table": "metric_data", "application": 9301,
                           "metric_path": "Mobile|Apps|iOS|org.example.sprout|Requests per Minute", **window})
    # `sum` and `value` are both passed through; neither is derived from the other.
    assert (int(parent["sum"].iloc[0]), int(ios["sum"].iloc[0]), int(ios["value"].iloc[0])) == (420, 180, 3)
    assert parent["metricPath"].iloc[0] != ios["metricPath"].iloc[0]
    assert channel_totals(c)["total"] == 1440 != 1440 + 420


# ── ambiguity ────────────────────────────────────────────────────────────────

def test_duplicate_display_names_return_every_candidate(transport, clock):
    estate = greenhouse()
    estate.browser.append(type(estate.browser[0])(8299, "Canopy Viewer"))
    install_controller(transport, estate)
    df = _client().execute_query({"table": "eum_applications"})
    twins = df[df["display_name"] == "Canopy Viewer"]
    assert sorted(twins["controller_application_id"]) == [8201, 8299]


def test_eum_names_are_not_guessed_into_application_ids(transport, clock):
    install_controller(transport, greenhouse())
    c = _client()
    c.execute_query({"table": "eum_applications"})
    with pytest.raises(ValueError) as exc:
        c.execute_query({"table": "metric_data", "application": "Canopy Viewer", "metric_path": PAGE_PATH})
    assert "eum_applications" in str(exc.value)
    assert not [call for call in transport.calls if "/metric-data" in call.url]


def test_children_without_a_listed_parent_are_flagged_not_dropped(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    orphan = {"applicationId": 9777, "children": [
        {"mobileAppId": 9499, "platform": "iOS", "name": "org.example.orphan"}]}
    transport.get(MOBILE_URL, mobile_payload(estate) + [orphan])
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    row = df[df["mobile_app_id"] == 9499].iloc[0]
    assert row["controller_application_id"] == 9777
    assert row["discovery_status"] != "ok"
    assert row["container_name"] is None or row["container_name"] != row["container_name"]  # None/NaN
    assert len(df[df["discovery_status"] == "ok"]) == 5


def test_a_container_with_no_reported_children_stays_visible(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    transport.get(MOBILE_URL, [e for e in mobile_payload(estate) if e["applicationId"] != 9302])
    df = _client().execute_query({"table": "eum_applications"})
    vent = df[df["controller_application_id"] == 9302]
    assert len(vent) == 1
    assert vent["discovery_status"].iloc[0] != "ok"
    assert vent["display_name"].iloc[0] == "Vent Monitor"


def test_a_child_listed_twice_is_one_row(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    payload = mobile_payload(estate)
    payload[0]["children"].append(dict(payload[0]["children"][0]))
    payload.append({"applicationId": 9302, "children": list(payload[1]["children"])})
    transport.get(MOBILE_URL, payload)
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    mobile = df[df["kind"] == "mobile"]
    assert sorted(mobile["mobile_app_id"]) == [9401, 9402, 9403]
    assert channel_totals(c)["total"] == 1440


# ── partial visibility ───────────────────────────────────────────────────────

FAILURES = {
    "denied": Response({"error": "forbidden"}, status=403),
    "unauthenticated": Response({"error": "login"}, status=401),
    "unsupported": Response("not found", status=404, text="not found"),
    "malformed": Response(None, text="<html><body>Sign in</body></html>"),
    "unavailable": requests.exceptions.Timeout("timed out"),
    "server_error": Response({"e": 1}, status=502),
}
EXPECTED = {"denied": "denied", "unauthenticated": "denied", "unsupported": "unsupported",
            "malformed": "malformed", "unavailable": "unavailable", "server_error": "unavailable"}


@pytest.mark.parametrize("failure", sorted(FAILURES))
def test_mobile_children_failure_keeps_browser_and_says_why(transport, clock, failure):
    estate = greenhouse()
    install_controller(transport, estate)
    transport.get(MOBILE_URL, FAILURES[failure])
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    assert set(df[df["kind"] == "browser"]["controller_application_id"]) == {8201, 8202}
    # Containers stay visible with their parent IDs; children are unknown, not zero.
    mobile = df[df["kind"] == "mobile"]
    assert sorted(mobile["controller_application_id"]) == [9301, 9302]
    assert all(s != "ok" for s in mobile["discovery_status"])
    status = _status(c)
    assert status["browser_applications"] == "ok"
    assert status["mobile_containers"] == "ok"
    assert status["mobile_children"] == EXPECTED[failure]
    # APM is untouched by an EUM failure.
    assert len(c.execute_query({"table": "applications"})) == 2


def test_empty_valid_lists_are_empty_not_failed(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(ALL_TYPES_URL, {"apmApplications": [], "eumWebApplications": [], "mobileAppContainers": []})
    transport.get(MOBILE_URL, [])
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    assert len(df) == 0
    assert {"kind", "controller_application_id", "mobile_app_id"} <= set(df.columns)
    assert set(_status(c).values()) == {"empty"}


@pytest.mark.parametrize("failure", sorted(FAILURES))
def test_inventory_failure_falls_back_to_browser_only_and_is_partial(transport, clock, failure):
    estate = greenhouse()
    install_controller(transport, estate)
    transport.get(ALL_TYPES_URL, FAILURES[failure])
    transport.get(BROWSER_FALLBACK_URL, [{"id": 8201, "name": "Canopy Viewer"}])
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    assert list(df[df["kind"] == "browser"]["controller_application_id"]) == [8201]
    status = _status(c)
    # The fallback filters by activity, so it is never reported as the full list.
    assert status["browser_applications"] == "partial"
    assert status["mobile_containers"] == EXPECTED[failure]
    # Children still carry their parent's ID, so they remain usable — flagged.
    mobile = df[df["kind"] == "mobile"]
    assert set(mobile["mobile_app_id"]) == {9401, 9402, 9403}
    assert all(s != "ok" for s in mobile["discovery_status"])


@pytest.mark.parametrize("failure", sorted(FAILURES))
def test_total_failure_raises_its_category_instead_of_returning_nothing(transport, clock, failure):
    install_controller(transport, greenhouse())
    for url in (ALL_TYPES_URL, MOBILE_URL, BROWSER_FALLBACK_URL):
        transport.get(url, FAILURES[failure])
    c = _client()
    with pytest.raises(RuntimeError) as exc:
        c.execute_query({"table": "eum_applications"})
    assert EXPECTED[failure] in str(exc.value)
    assert "Sign in" not in str(exc.value) and "controller-pw" not in str(exc.value)
    assert len(c.execute_query({"table": "tiers"})) == 2


def test_wrong_shape_is_malformed(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(ALL_TYPES_URL, ["not", "an", "object"])
    transport.get(MOBILE_URL, {"not": "a list"})
    transport.get(BROWSER_FALLBACK_URL, {"also": "wrong"})
    c = _client()
    with pytest.raises(RuntimeError, match="malformed"):
        c.execute_query({"table": "eum_applications"})


# ── coverage: an incomplete inventory never looks complete ────────────────────

def _gaps(df) -> dict:
    gaps = df[df["kind"] == "coverage_gap"]
    assert gaps["controller_application_id"].isna().all(), "a gap row is not an app and has no ID"
    return dict(zip(gaps["display_name"], gaps["discovery_status"]))


def test_a_missing_collection_is_not_an_empty_one(transport, clock):
    install_controller(transport, greenhouse())
    # The Browser collection is absent (not empty), and no Mobile app exists.
    transport.get(ALL_TYPES_URL, {"mobileAppContainers": []})
    transport.get(MOBILE_URL, [])
    transport.get(BROWSER_FALLBACK_URL, Response({"e": 1}, status=404))
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    status = _status(c)
    assert status["browser_applications"] == "malformed"
    assert status["mobile_containers"] == "empty" and status["mobile_children"] == "empty"
    # No app rows at all, and the answer still says it is not the whole picture.
    assert len(df[df["kind"] != "coverage_gap"]) == 0
    assert _gaps(df) == {"browser_applications": "malformed"}
    assert set(df["coverage"]) == {"partial"}
    assert "incomplete" in c.test_connection()["message"]


def test_entries_without_ids_do_not_read_as_no_apps(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(ALL_TYPES_URL, {
        "eumWebApplications": [{"name": "Canopy Viewer"}, {"id": "n/a", "name": "Seed Catalog"}],
        "mobileAppContainers": [{"id": 9301, "name": "Sprout"}, {"name": "Vent"}],
    })
    transport.get(BROWSER_FALLBACK_URL, Response({"e": 1}, status=404))
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    status = _status(c)
    # Browser: entries existed and none could be read. Mobile: one could.
    assert status["browser_applications"] == "malformed"
    assert status["mobile_containers"] == "partial"
    assert len(df[df["kind"] == "browser"]) == 0
    assert set(df[df["kind"] == "mobile"]["controller_application_id"]) >= {9301}
    assert _gaps(df).keys() >= {"browser_applications", "mobile_containers"}
    assert set(df["coverage"]) == {"partial"}


def test_browser_rows_from_the_fallback_do_not_hide_a_denied_mobile_inventory(transport, clock):
    install_controller(transport, greenhouse())
    denied = Response({"e": "no"}, status=403)
    transport.get(ALL_TYPES_URL, denied)
    transport.get(MOBILE_URL, denied)
    transport.get(BROWSER_FALLBACK_URL, [{"id": 8201, "name": "Canopy Viewer"}])
    c = _client()
    df = c.execute_query({"table": "eum_applications"})
    assert list(df[df["kind"] == "browser"]["controller_application_id"]) == [8201]
    assert len(df[df["kind"] == "mobile"]) == 0
    # The only app row is a perfectly good one; coverage is what says "partial".
    assert set(df["coverage"]) == {"partial"}
    assert _gaps(df) == {"browser_applications": "partial", "mobile_containers": "denied",
                         "mobile_children": "denied"}
    # Gap rows come first, so a row limit cannot cut them off.
    limited = c.execute_query({"table": "eum_applications", "limit": 3})
    assert set(limited["kind"]) == {"coverage_gap"}


def test_a_fully_read_inventory_is_complete_with_no_gap_rows(transport, clock):
    install_controller(transport, greenhouse())
    df = _client().execute_query({"table": "eum_applications"})
    assert set(df["coverage"]) == {"complete"}
    assert "coverage_gap" not in set(df["kind"])



def _browser_only(count: int) -> Estate:
    return Estate(apm=[], mobile=[],
                  browser=[BrowserApp(20_000 + i, f"Site {i:04d}") for i in range(count)])


@pytest.mark.parametrize("apps, spec_limit, rows", [(501, None, 500), (3, 2, 2)])
def test_apps_left_out_by_the_row_limit_are_reported_not_hidden(transport, clock, apps, spec_limit, rows):
    install_controller(transport, _browser_only(apps))
    spec = {"table": "eum_applications"}
    if spec_limit:
        spec["limit"] = spec_limit
    df = _client().execute_query(spec)

    assert len(df) == rows
    assert set(df["coverage"]) == {"partial"}
    assert set(df["total_apps"]) == {apps}
    first = df.iloc[0]
    assert (first["kind"], first["display_name"], first["discovery_status"]) == (
        "coverage_gap", "row_limit", "truncated")
    # The row says what limit would fit them all, and that limit does.
    assert f"limit {apps}" in first["package_name"]
    assert len(df[df["kind"] == "browser"]) == rows - 1

    retry = _client().execute_query({**spec, "limit": apps})
    assert len(retry) == apps
    assert set(retry["coverage"]) == {"complete"}
    assert set(retry["kind"]) == {"browser"}


def test_an_inventory_that_exactly_fits_the_limit_is_complete(transport, clock):
    install_controller(transport, _browser_only(500))
    df = _client().execute_query({"table": "eum_applications"})
    assert len(df) == 500
    assert set(df["coverage"]) == {"complete"}
    assert set(df["kind"]) == {"browser"}
    assert set(df["total_apps"]) == {500}


# ── cache ────────────────────────────────────────────────────────────────────

def test_inventory_is_reused_within_the_ttl_and_refetched_after(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    c = _client()
    for _ in range(4):
        c.execute_query({"table": "eum_applications"})
    assert transport.count(ALL_TYPES_URL) == 1 and transport.count(MOBILE_URL) == 1
    clock.advance(3600)
    c.execute_query({"table": "eum_applications"})
    assert transport.count(ALL_TYPES_URL) == 2 and transport.count(MOBILE_URL) == 2


def test_refresh_shows_a_new_app_immediately(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    c = _client()
    before = c.execute_query({"table": "eum_applications"})
    estate.browser.append(type(estate.browser[0])(8203, "Seedling Shop"))
    cached = c.execute_query({"table": "eum_applications"})
    assert 8203 not in set(cached["controller_application_id"]) and len(cached) == len(before)
    fresh = c.execute_query({"table": "eum_applications", "refresh": True})
    assert 8203 in set(fresh["controller_application_id"])


def test_principals_do_not_share_inventory(transport, clock):
    wide, narrow = greenhouse(), greenhouse()
    narrow.browser = narrow.browser[:1]
    narrow.mobile = []
    install_controller(transport, wide)

    def by_principal(payload):
        def handler(call):
            return payload(narrow if call.auth[0].startswith("intern") else wide)
        return handler

    transport.get(ALL_TYPES_URL, by_principal(all_types_payload))
    transport.get(MOBILE_URL, by_principal(mobile_payload))
    first = _client().execute_query({"table": "eum_applications"})
    second = _client(username="intern", password="other-pw").execute_query({"table": "eum_applications"})
    assert len(first) == 5
    assert set(second["controller_application_id"]) == {8201}


def test_failures_are_not_cached(transport, clock):
    estate = greenhouse()
    install_controller(transport, estate)
    transport.get(MOBILE_URL, Queue(Response({"e": 1}, status=503), mobile_payload(estate)))
    c = _client()
    first = c.execute_query({"table": "eum_applications"})
    assert "ok" not in set(first[first["kind"] == "mobile"]["discovery_status"])
    second = c.execute_query({"table": "eum_applications"})
    assert set(second["discovery_status"]) == {"ok"} and len(second) == 5


# ── catalog and connection test ──────────────────────────────────────────────

def test_catalog_lists_the_inventory_with_ids(transport, clock):
    install_controller(transport, greenhouse())
    tables = {t.name: t for t in _client().get_schemas()}
    eum = tables["eum_applications"]
    assert {"kind", "display_name", "controller_application_id", "container_name",
            "mobile_app_id", "platform", "package_name"} <= {c.name for c in eum.columns}
    for name, app_id in (("Archive Viewer", 8202), ("Field Kit", 9301)):
        assert name in eum.description and str(app_id) in eum.description


def test_catalog_survives_discovery_failure(transport, clock):
    install_controller(transport, greenhouse())
    for url in (ALL_TYPES_URL, MOBILE_URL, BROWSER_FALLBACK_URL):
        transport.get(url, Response({"e": 1}, status=500))
    names = {t.name for t in _client().get_schemas()}
    assert {"applications", "tiers", "eum_applications"} <= names


def test_connection_test_reports_each_capability(transport, clock):
    install_controller(transport, greenhouse())
    result = _client().test_connection()
    assert result["success"] is True
    caps = result["capabilities"]
    assert caps["controller"] == {"status": "ok", "applications": 2}
    assert caps["browser_applications"] == {"status": "ok", "count": 2}
    assert caps["mobile_containers"] == {"status": "ok", "count": 2}
    assert caps["mobile_children"] == {"status": "ok", "count": 3}
    assert caps["analytics"]["status"] == "disabled"
    # The service replaces `message` on success and keeps `notes`.
    assert any("Browser" in n for n in result["notes"])


def test_connection_test_does_not_call_partial_discovery_complete(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(MOBILE_URL, Response({"e": 1}, status=403))
    result = _client().test_connection()
    assert result["success"] is True, "an optional capability must not fail the Controller test"
    assert result["capabilities"]["mobile_children"]["status"] == "denied"
    assert result["capabilities"]["browser_applications"]["status"] == "ok"
    assert any("denied" in n for n in result["notes"])


# ── two agents, same connection ──────────────────────────────────────────────

@pytest.mark.parametrize("estate_name", sorted(ESTATES))
def test_an_agent_with_a_stale_list_and_one_with_none_agree(transport, clock, estate_name):
    estate = ESTATES[estate_name]()
    install_controller(transport, estate)
    stale_hint = [{"id": estate.browser[0].id, "name": "renamed long ago"}, {"id": 424242, "name": "deleted"}]
    with_hint = channel_totals(_client(), hint=stale_hint)
    without = channel_totals(_client())
    for key in ("targets", "totals", "no_data", "total"):
        assert with_hint[key] == without[key]
    assert with_hint["targets"] == sorted(estate.controller_ids)
    assert 424242 not in with_hint["targets"]
