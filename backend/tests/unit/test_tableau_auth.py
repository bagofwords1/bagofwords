"""Tableau connector sign-in and session handling: personal access tokens,
connected apps with Direct Trust (a service user or each member's own Tableau
user), sessions that expire or are ended by another sign-in, the connection
test, and TLS to a server with an internal certificate.

Boundary replaced: the Tableau server (`fake_tableau.FakeTableau`, a real HTTP
server on loopback that verifies the JWT for real). The client, the registry
and the credential rules run for real.
"""
from __future__ import annotations

import ssl
import threading
import time

import pytest
from pydantic import ValidationError

from app.data_sources.clients import tableau_client as tc
from app.data_sources.clients.tableau_client import TableauClient
from app.schemas.data_source_registry import (
    REGISTRY,
    credentials_for_auth_method,
    credentials_schema_for,
    member_bindable_fields,
    supports_user_auth,
)
from app.services.access_errors import is_access_denied
from app.services.connection_service import default_user_auth_modes
from tests.unit.fake_tableau import FakeTableau
from tests.unit.test_confluence_dc_client import _clear_proxy_env, _self_signed_cert

CLIENT_ID = "app-client-7f3a"
SECRET_ID = "secret-id-91c2"
SECRET = "s3cr3t-value-" + "x" * 40


@pytest.fixture(autouse=True)
def _fresh_sessions(monkeypatch):
    """Signed-in sessions are shared per process; no test inherits another's."""
    tc.reset_caches()
    _clear_proxy_env(monkeypatch)
    yield
    tc.reset_caches()


@pytest.fixture
def site():
    fake = FakeTableau()
    fake.add_app(CLIENT_ID, SECRET_ID, SECRET)
    fake.add_pat("bow-token", "pat-secret", "svc")
    for user in ("svc", "ana", "ben"):
        fake.add_user(user)
    fake.everyone = fake.add_datasource("Superstore", "Sales", rows=[{"Region": "East", "Sales": 12}])
    fake.restricted = fake.add_datasource("Payroll", "Finance", viewers={"svc", "ana"},
                                          rows=[{"Department": "R&D", "Salary": 7}])
    fake.url = fake.start()
    yield fake
    fake.stop()


def app_client(site, run_as="svc", **kw):
    params = {"server_url": site.url, "auth_type": "connected_app", "client_id": CLIENT_ID,
              "secret_id": SECRET_ID, "secret_value": SECRET, "run_as_user": run_as}
    params.update(kw)
    return TableauClient(**params)


def pat_client(site, **kw):
    params = {"server_url": site.url, "auth_type": "pat", "pat_name": "bow-token", "pat_token": "pat-secret"}
    params.update(kw)
    return TableauClient(**params)


def names(client):
    return sorted(d["name"] for d in client.list_published_datasources())


# ── the auth options offered ────────────────────────────────────────────────


def test_the_form_offers_a_token_and_a_connected_app():
    by_auth = REGISTRY["tableau"].credentials_auth.by_auth
    # A member may bring their own token; a secret that can sign in as any
    # user of the site is the admin's to set.
    assert {"system", "user"} <= set(by_auth["pat"].scopes)
    assert set(by_auth["connected_app"].scopes) == {"system"}
    assert supports_user_auth("tableau")


def test_per_user_auth_on_a_connected_app_maps_the_run_as_user_to_a_member_attribute():
    assert member_bindable_fields("tableau", "connected_app") == ["run_as_user"]
    assert default_user_auth_modes("tableau", {"auth_type": "connected_app"}, {}) == ["member_mapped"]
    # A token connection leaves members to bring their own token.
    assert member_bindable_fields("tableau", "pat") == []
    assert default_user_auth_modes("tableau", {"auth_type": "pat"}, {}) is None


def test_a_connected_app_needs_its_id_and_secret():
    schema = credentials_schema_for("tableau", "connected_app")
    full = {"client_id": "c", "secret_id": "k", "secret_value": "v"}
    assert schema(**full).run_as_user is None  # bound per member, so optional on the form
    for missing in full:
        with pytest.raises(ValidationError):
            schema(**{k: v for k, v in full.items() if k != missing})


def test_switching_method_leaves_only_that_methods_fields():
    saved = {"pat_name": "n", "pat_token": "t", "client_id": "c", "secret_id": "k",
             "secret_value": "v", "run_as_user": "svc"}
    as_app = credentials_for_auth_method("tableau", "connected_app", saved)
    as_pat = credentials_for_auth_method("tableau", "pat", saved)
    assert not {"pat_name", "pat_token"} & set(as_app) and as_app["client_id"] == "c"
    assert not {"client_id", "secret_id", "secret_value", "run_as_user"} & set(as_pat) and as_pat["pat_name"] == "n"


def test_the_saved_method_decides_which_credentials_sign_in(site):
    # Both sets of fields present (an edit in flight): the method wins.
    both = {"pat_name": "bow-token", "pat_token": "pat-secret", "client_id": CLIENT_ID,
            "secret_id": SECRET_ID, "secret_value": SECRET, "run_as_user": "ana"}
    TableauClient(server_url=site.url, auth_type="pat", **both).connect()
    TableauClient(server_url=site.url, auth_type="connected_app", **both).connect()
    assert [(s["kind"], s["user"]) for s in site.accepted_signins()] == [("pat", "svc"), ("jwt", "ana")]


# ── connected app: the token Tableau is handed ──────────────────────────────


def test_a_connected_app_signs_in_as_the_named_user(site):
    assert names(app_client(site, run_as="svc")) == ["Payroll", "Superstore"]
    assert site.accepted_signins()[-1]["user"] == "svc"


def test_each_run_as_user_gets_their_own_tableau_permissions(site):
    # ben may not see Payroll; Tableau decides, per session.
    assert names(app_client(site, run_as="ana")) == ["Payroll", "Superstore"]
    assert names(app_client(site, run_as="ben")) == ["Superstore"]
    rows = app_client(site, run_as="ana").execute_query(site.restricted, [{"fieldCaption": "Salary"}])
    assert rows.to_dict("records") == [{"Department": "R&D", "Salary": 7}]
    with pytest.raises(RuntimeError) as refused:
        app_client(site, run_as="ben").execute_query(site.restricted, [{"fieldCaption": "Salary"}])
    # A member refused one data source is shown "no access", not a broken connection.
    assert is_access_denied(refused.value)


def test_the_token_is_short_lived_single_use_and_read_only(site):
    before = time.time()
    app_client(site, run_as="ana").connect()
    app_client(site, run_as="ben").connect()
    first, second = site.jwt_claims
    assert first["header"]["kid"] == SECRET_ID and first["header"]["iss"] == CLIENT_ID
    assert first["iss"] == CLIENT_ID and first["aud"] == "tableau"
    # Tableau refuses a token valid for more than 10 minutes.
    assert before < first["exp"] <= time.time() + 600
    assert first["jti"] != second["jti"]
    assert isinstance(first["scp"], list)
    assert all(scope.endswith(":read") for scope in first["scp"])
    assert "tableau:viz_data_service:read" in first["scp"] and "tableau:content:read" in first["scp"]


@pytest.mark.parametrize("given", ["tableau:content:read  custom:scope", "tableau:content:read,custom:scope",
                                   ["tableau:content:read", "custom:scope"]])
def test_scopes_set_on_the_connection_replace_the_default(site, given):
    app_client(site, scopes=given).connect()
    assert site.jwt_claims[-1]["scp"] == ["tableau:content:read", "custom:scope"]


def test_blank_scopes_mean_the_default(site):
    app_client(site, scopes="  ").connect()
    assert site.jwt_claims[-1]["scp"] == list(tc.DEFAULT_CONNECTED_APP_SCOPES)


# ── connected app: refusals ─────────────────────────────────────────────────


def test_a_user_tableau_does_not_know_is_refused_as_no_access(site):
    with pytest.raises(RuntimeError) as refused:
        app_client(site, run_as="nobody").list_published_datasources()
    assert "nobody" in str(refused.value)
    assert is_access_denied(refused.value)
    assert site.accepted_signins() == []


@pytest.mark.parametrize("change, names_the", [
    ({"secret_value": "not-the-secret-" + "y" * 40}, None),
    ({"secret_id": "other-secret-id"}, "Secret ID"),
    ({"client_id": "other-client"}, "Client ID"),
])
def test_wrong_app_details_fail_the_connection_test(site, change, names_the):
    result = app_client(site, **change).test_connection()
    assert result["success"] is False
    if names_the:
        assert names_the in result["message"]
    assert site.accepted_signins() == []


def test_a_disabled_app_says_so(site):
    site.add_app(CLIENT_ID, SECRET_ID, SECRET, enabled=False)
    result = app_client(site).test_connection()
    assert result["success"] is False and "disabled" in result["message"]


@pytest.mark.parametrize("missing", ["run_as_user", "secret_value", "secret_id", "client_id"])
def test_an_incomplete_connected_app_never_reaches_the_server(site, missing):
    result = app_client(site, **{missing: None}).test_connection()
    assert result["success"] is False
    assert site.signins == []


def test_a_connected_app_never_falls_back_to_a_saved_token(site):
    # No run-as user (a member whose attribute is missing must not act as the
    # token's owner).
    client = TableauClient(server_url=site.url, auth_type="connected_app", client_id=CLIENT_ID,
                           secret_id=SECRET_ID, secret_value=SECRET, pat_name="bow-token", pat_token="pat-secret")
    with pytest.raises(RuntimeError):
        client.connect()
    assert site.signins == []


# ── sessions ────────────────────────────────────────────────────────────────


def test_clients_of_one_identity_share_a_session(site):
    # Tableau keeps one session per token: a second sign-in would end the
    # first client's session under it.
    first, second = pat_client(site), pat_client(site)
    assert names(first) == names(second) == ["Payroll", "Superstore"]
    assert names(first) == ["Payroll", "Superstore"]
    assert len(site.accepted_signins()) == 1


def test_concurrent_queries_on_one_token_all_succeed(site):
    results, errors = [], []

    def run():
        try:
            results.append(names(pat_client(site)))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(results) == 12
    assert len(site.accepted_signins()) == 1


def test_sessions_are_not_shared_across_identities(site):
    names(app_client(site, run_as="ana"))
    assert names(app_client(site, run_as="ben")) == ["Superstore"]
    assert [s["user"] for s in site.accepted_signins()] == ["ana", "ben"]


def test_a_rotated_secret_does_not_reuse_the_old_session(site):
    names(app_client(site))
    site.add_app(CLIENT_ID, SECRET_ID, "rotated-" + "z" * 40)
    result = app_client(site).test_connection()   # still the old secret, same identity otherwise
    assert result["success"] is True              # ... so its session is reused
    rotated = app_client(site, secret_value="rotated-" + "z" * 40)
    names(rotated)
    assert len(site.accepted_signins()) == 2


@pytest.mark.parametrize("make", [pat_client, app_client], ids=["token", "connected-app"])
def test_an_ended_session_is_replaced_once_and_the_call_succeeds(site, make):
    client = make(site)
    assert names(client) == ["Payroll", "Superstore"]
    site.revoke_sessions()
    assert names(client) == ["Payroll", "Superstore"]
    rows = make(site).execute_query(site.everyone, [{"fieldCaption": "Sales"}])   # a new client, stale shared session gone
    assert len(rows) == 1
    assert len(site.accepted_signins()) == 2


def test_a_session_ended_mid_discovery_does_not_lose_tables(site):
    client = pat_client(site)
    client.connect()
    site.revoke_sessions()
    tables = client.get_schemas()
    assert sorted(t.name for t in tables) == ["Finance/Payroll", "Sales/Superstore"]
    assert all(t.columns for t in tables)


def test_a_sign_in_that_keeps_failing_is_reported_not_retried_forever(site):
    client = pat_client(site)
    client.connect()
    site.revoke_sessions()
    site.pats.clear()   # the token was revoked on the server
    with pytest.raises(RuntimeError):
        client.list_published_datasources()
    assert len([s for s in site.signins if not s["ok"]]) == 1


# ── the connection test ─────────────────────────────────────────────────────


@pytest.mark.parametrize("make", [pat_client, app_client], ids=["token", "connected-app"])
def test_a_working_connection_passes_and_names_the_server(site, make):
    result = make(site).test_connection()
    assert result["success"] is True
    assert result["server_version"] == site.product_version


def test_metadata_request_errors_surface_the_rejected_field(site):
    site.vds = "invalid_field"
    result = pat_client(site).test_connection()
    assert result["success"] is False
    assert "returnFormat" in result["message"]


def test_schema_discovery_omits_query_only_options(site):
    pat_client(site).get_schema("Sales/Superstore")
    reads = [r["body"] for r in site.requests if r["path"] == "/vds/read-metadata"]
    assert reads and all("returnFormat" not in body.get("options", {}) for body in reads)


@pytest.mark.parametrize("state", ["missing", "disabled"])
def test_a_server_without_vizql_data_service_fails_the_test(site, state):
    # Nothing can be queried through such a connection.
    site.vds = state
    result = pat_client(site).test_connection()
    assert result["success"] is False
    assert "VizQL Data Service" in result["message"] and "2025.1" in result["message"]


@pytest.mark.parametrize("state", ["missing", "disabled"])
def test_without_vizql_data_service_the_check_fails_even_with_nothing_published(site, state):
    site.vds = state
    site.datasources.clear()
    assert pat_client(site).test_connection()["success"] is False


def test_a_user_who_sees_nothing_is_told_so(site):
    site.datasources.clear()
    result = app_client(site, run_as="ben").test_connection()
    assert result["success"] is True
    assert "ben" in result["message"]


def test_a_data_source_without_api_access_is_a_warning_not_a_failure(site):
    # Sign-in and the service work; one data source refusing is a permission
    # to grant, and others may still be queryable.
    for ds in site.datasources:
        site.no_api_access.add(("svc", ds["id"]))
    result = pat_client(site).test_connection()
    assert result["success"] is True
    assert "API Access" in result["message"]


def test_a_server_too_old_for_the_api_version_points_at_the_setting(site):
    result = pat_client(site, api_version="9.9").test_connection()
    assert result["success"] is False
    assert "API Version" in result["message"]


def test_a_query_without_vizql_data_service_is_not_reported_as_no_access(site):
    client = pat_client(site)
    client.connect()
    site.vds = "disabled"
    with pytest.raises(RuntimeError) as failed:
        client.execute_query(site.everyone, [{"fieldCaption": "Sales"}])
    assert "VizQL Data Service" in str(failed.value)
    assert not is_access_denied(failed.value)


def test_discovery_still_lists_fields_when_vizql_data_service_is_off(site):
    site.vds = "disabled"
    tables = pat_client(site).get_schemas()
    assert {c.name for t in tables for c in t.columns} >= {"Region", "Sales"}


# ── the Metadata API query ──────────────────────────────────────────────────


def test_the_data_source_id_is_sent_as_a_variable_not_spliced_into_the_query(site):
    client = pat_client(site)
    hostile = 'x" }) { name } injected: publishedDatasources(filter: { luid: "'
    client._metadata_fields_for_datasource(hostile)
    sent = next(r["body"] for r in site.requests if r["path"] == "/api/metadata/graphql")
    assert "injected" not in sent["query"]
    assert sent["variables"] == {"luid": hostile}


def test_field_descriptions_come_from_the_metadata_api(site):
    table = pat_client(site).get_schema("Sales/Superstore")
    assert table.description == "About Superstore"
    assert [c.name for c in table.columns] == ["Region", "Sales"]


# ── TLS to a server with an internal certificate ────────────────────────────


@pytest.fixture
def tls_site(tmp_path):
    fake = FakeTableau()
    fake.add_pat("bow-token", "pat-secret", "svc")
    fake.add_datasource("Superstore", "Sales")
    cert_path, key_path = _self_signed_cert(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    fake.url = fake.start(ssl_context=ctx)
    fake.ca_pem = cert_path.read_text()
    yield fake
    fake.stop()


def test_an_untrusted_certificate_is_refused_and_names_both_fixes(tls_site):
    result = pat_client(tls_site).test_connection()
    assert result["success"] is False
    assert "Trusted CA certificate" in result["message"] and "Verify SSL" in result["message"]
    assert tls_site.signins == []


def test_a_pasted_ca_certificate_is_trusted(tls_site):
    result = pat_client(tls_site, ca_certificate=tls_site.ca_pem).test_connection()
    assert result["success"] is True, result


def test_a_pasted_ca_certificate_trusts_only_that_ca(tls_site, tmp_path):
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other_ca, _ = _self_signed_cert(other_dir)
    result = pat_client(tls_site, ca_certificate=other_ca.read_text()).test_connection()
    assert result["success"] is False


def test_text_that_is_not_a_certificate_is_rejected():
    with pytest.raises(ValueError):
        TableauClient(server_url="https://tableau.example.com", pat_name="n", pat_token="t",
                      ca_certificate="/etc/ssl/certs/internal-ca.pem")


@pytest.mark.parametrize("ca_bundle", [False, True], ids=["no-bundle", "with-REQUESTS_CA_BUNDLE"])
def test_verify_ssl_off_accepts_an_untrusted_certificate(tls_site, monkeypatch, ca_bundle):
    # A deployment CA bundle in the environment must not silently re-enable verification.
    import certifi
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        if ca_bundle:
            monkeypatch.setenv(name, certifi.where())
        else:
            monkeypatch.delenv(name, raising=False)
    with pytest.warns(Warning):
        result = pat_client(tls_site, verify_ssl=False).test_connection()
    assert result["success"] is True, result


@pytest.mark.parametrize("raw", [False, "false", "0"])
def test_verify_ssl_reads_form_values(raw):
    assert TableauClient(server_url="https://t.example.com", pat_name="n", pat_token="t",
                         verify_ssl=raw).verify_ssl is False


def test_verify_ssl_is_on_unless_switched_off_in_the_form():
    cfg = REGISTRY["tableau"].config_schema
    assert cfg(server_url="https://t.example.com").verify_ssl is True
    assert cfg(server_url="https://t.example.com").ca_certificate is None
    assert TableauClient(server_url="https://t.example.com", pat_name="n", pat_token="t").verify_ssl is True



# ── limiting a connection to projects ───────────────────────────────────────


@pytest.fixture
def tree():
    """Finance ─ Payroll ─ Bonuses, Sales ─ Reports, Marketing ─ Reports: two
    projects called Reports, under different parents."""
    fake = FakeTableau()
    fake.add_pat("bow-token", "pat-secret", "svc")
    ids = {}
    ids["finance"] = fake.add_project("Finance")
    ids["payroll"] = fake.add_project("Payroll", ids["finance"])
    ids["bonuses"] = fake.add_project("Bonuses", ids["payroll"])
    ids["sales"] = fake.add_project("Sales")
    ids["sales_reports"] = fake.add_project("Reports", ids["sales"])
    ids["marketing"] = fake.add_project("Marketing")
    ids["marketing_reports"] = fake.add_project("Reports", ids["marketing"])
    fake.ds = {
        "ledger": fake.add_datasource("Ledger", project_id=ids["finance"]),
        "salaries": fake.add_datasource("Salaries", project_id=ids["payroll"]),
        "bonus": fake.add_datasource("Bonus plan", project_id=ids["bonuses"]),
        "orders": fake.add_datasource("Orders", project_id=ids["sales"]),
        "pipeline": fake.add_datasource("Pipeline", project_id=ids["sales_reports"]),
        "campaigns": fake.add_datasource("Campaigns", project_id=ids["marketing_reports"]),
    }
    fake.ids = ids
    fake.url = fake.start()
    yield fake
    fake.stop()


ALL = ["Bonus plan", "Campaigns", "Ledger", "Orders", "Pipeline", "Salaries"]


def test_no_project_limit_discovers_everything(tree):
    assert names(pat_client(tree)) == ALL
    assert not any(r["path"].endswith("/projects") for r in tree.requests)   # and costs nothing extra


@pytest.mark.parametrize("projects, expected", [
    ("Finance", ["Bonus plan", "Ledger", "Salaries"]),               # sub-projects come along
    ("finance ", ["Bonus plan", "Ledger", "Salaries"]),              # names compare without case
    ("Sales, Marketing", ["Campaigns", "Orders", "Pipeline"]),       # several projects
    ("Finance/Payroll", ["Bonus plan", "Salaries"]),                 # a path
    ("Finance / Payroll / Bonuses", ["Bonus plan"]),
    ("Sales/Reports", ["Pipeline"]),                                 # the path tells two "Reports" apart
    ("Marketing/Reports", ["Campaigns"]),
    ("Reports", ["Campaigns", "Pipeline"]),                          # a bare nested name: every match
    ("Payroll", ["Bonus plan", "Salaries"]),
])
def test_a_project_limit_keeps_only_those_projects(tree, projects, expected):
    assert names(pat_client(tree, projects=projects)) == expected


def test_a_project_can_be_named_by_its_id(tree):
    assert names(pat_client(tree, projects=tree.ids["marketing_reports"])) == ["Campaigns"]


def test_a_top_level_name_wins_over_a_nested_project_of_the_same_name(tree):
    nested = tree.add_project("Sales", tree.ids["marketing"])
    tree.add_datasource("Shadow", project_id=nested)
    assert names(pat_client(tree, projects="Sales")) == ["Orders", "Pipeline"]
    assert names(pat_client(tree, projects="Marketing/Sales")) == ["Shadow"]


@pytest.mark.parametrize("off", [False, "false", "0"])
def test_sub_projects_can_be_left_out(tree, off):
    assert names(pat_client(tree, projects="Finance", include_sub_projects=off)) == ["Ledger"]


def test_the_older_single_project_setting_keeps_meaning_exactly_that_project(tree):
    # Existing connections must not widen: no sub-projects, as before.
    older = pat_client(tree, default_project_id=tree.ids["finance"])
    assert names(older) == ["Ledger"]
    assert not any(r["path"].endswith("/projects") for r in tree.requests)
    with pytest.raises(RuntimeError):
        older.execute_query(tree.ds["salaries"], [{"fieldCaption": "Sales"}])   # and it bounds queries too
    both = pat_client(tree, projects="Marketing", default_project_id=tree.ids["finance"])
    assert names(both) == ["Campaigns", "Ledger"]


def test_discovery_and_single_lookups_follow_the_limit(tree):
    client = pat_client(tree, projects="Finance/Payroll")
    assert sorted(t.name for t in client.get_schemas()) == ["Bonuses/Bonus plan", "Payroll/Salaries"]
    assert client.get_schema("Payroll/Salaries").columns
    with pytest.raises(RuntimeError):
        client.get_schema("Sales/Orders")
    with pytest.raises(RuntimeError):
        client.get_schema(tree.ds["orders"])     # nor by its id


def test_a_query_outside_the_limit_is_refused_even_with_the_id(tree):
    client = pat_client(tree, projects="Finance")
    assert len(client.execute_query(tree.ds["salaries"], [{"fieldCaption": "Sales"}])) == 1
    with pytest.raises(RuntimeError) as refused:
        client.execute_query(tree.ds["orders"], [{"fieldCaption": "Sales"}])
    assert "outside" in str(refused.value)
    # Tableau was never asked for the data.
    asked = [r["body"]["datasource"]["datasourceLuid"] for r in tree.requests if r["path"] == "/vds/query-datasource"]
    assert asked == [tree.ds["salaries"]]


def test_a_query_for_an_id_tableau_does_not_know_is_refused_under_a_limit(tree):
    with pytest.raises(RuntimeError):
        pat_client(tree, projects="Finance").execute_query("no-such-datasource", [{"fieldCaption": "Sales"}])
    assert not any(r["path"] == "/vds/query-datasource" for r in tree.requests)


def test_a_project_name_that_matches_nothing_fails_the_connection_test(tree):
    result = pat_client(tree, projects="Finance, Finanse").test_connection()
    assert result["success"] is False
    assert "Finanse" in result["message"] and "'Finance'" not in result["message"]


def test_a_limit_that_matches_nothing_is_an_error_not_an_empty_catalog(tree):
    client = pat_client(tree, projects="Gone")
    with pytest.raises(RuntimeError) as failed:
        client.get_schemas()
    assert "Gone" in str(failed.value)
    with pytest.raises(RuntimeError):
        client.execute_query(tree.ds["orders"], [{"fieldCaption": "Sales"}])


def test_a_renamed_project_marks_discovery_incomplete_instead_of_dropping_its_tables(tree):
    client = pat_client(tree, projects="Finance, Sales")
    tree.projects[tree.ids["sales"]]["name"] = "Revenue"
    tables = client.get_schemas()
    assert {t.name.split("/")[1] for t in tables} == {"Ledger", "Salaries", "Bonus plan"}
    assert any("Sales" in failure for failure in client._discovery_failures)


def test_the_connection_test_probes_a_data_source_inside_the_limit(tree):
    for luid in tree.ds.values():
        if luid != tree.ds["campaigns"]:
            tree.no_api_access.add(("svc", luid))
    result = pat_client(tree, projects="Marketing").test_connection()
    assert result["success"] is True and "API Access" not in result["message"]


def test_an_empty_limit_passes_the_test_and_says_where_it_looked(tree):
    empty = tree.add_project("Empty")
    result = pat_client(tree, projects=empty).test_connection()
    assert result["success"] is True
    assert "projects this connection is limited to" in result["message"]


def test_the_form_offers_the_project_limit_with_sub_projects_on():
    cfg = REGISTRY["tableau"].config_schema(server_url="https://t.example.com")
    assert cfg.projects is None and cfg.include_sub_projects is True
