"""Power BI: identities whose access to a model is item-level, not workspace-level.

Under row-level security an end user must NOT hold a workspace role — Admin,
Member and Contributor all BYPASS RLS, so only Viewer-or-less leaves RLS in
force, and the strictest (correct) setup grants Build on the semantic model
directly and no workspace role at all.

That topology breaks two assumptions the connector used to make, both verified
live against a real tenant (docs/feedback-loops/powerbi-obo-rls.md):

1. `GET /groups` returns only workspaces the identity holds a ROLE in, and
   `GET /myorg/datasets` is My-workspace-only — so an item-shared model appears
   in NEITHER listing and silently vanished from the user's catalog.
2. `POST /groups/{ws}/datasets/{ds}/executeQueries` answers 401 for such an
   identity, while the tenant-level `POST /datasets/{ds}/executeQueries`
   answers 200 for the very same user and query.

The fake below stands in for api.powerbi.com only; all client logic runs real.
"""
from __future__ import annotations

import json
import time
from unittest.mock import MagicMock

import pytest

from app.data_sources.clients.powerbi_client import PowerBIClient


def _resp(status: int, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    r.headers = {}
    r.text = json.dumps(payload) if payload else ""
    return r


class _Tenant:
    """Routes by (method, url substring); longest match wins. Records calls."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self._routes: list[tuple[str, str, object]] = []

    def route(self, method, sub, response):
        self._routes.append((method.upper(), sub, response))

    def _dispatch(self, method, url):
        self.calls.append((method.upper(), url))
        matches = [(len(s), r) for m, s, r in self._routes if m == method.upper() and s in url]
        if matches:
            return max(matches, key=lambda x: x[0])[1]
        return _resp(404, {"error": {"code": "PowerBIEntityNotFound"}})

    def request(self, method, url, json=None, headers=None, timeout=None):
        return self._dispatch(method, url)

    def post(self, url, json=None, headers=None, timeout=None):
        return self._dispatch("POST", url)

    def get(self, url, headers=None, timeout=None):
        return self._dispatch("GET", url)

    def attempted(self, method, sub):
        return any(m == method.upper() and sub in u for m, u in self.calls)

    def count(self, method, sub):
        return sum(1 for m, u in self.calls if m == method.upper() and sub in u)


def _jwt(exp):
    """A delegated access token as Entra issues it: a JWT whose payload
    carries `exp`. Unsigned; the client only reads the expiry."""
    import base64

    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


def _client(tenant, token=None):
    import time

    c = PowerBIClient(tenant_id="t", client_id="c", client_secret="s",
                      access_token=token or _jwt(time.time() + 3600))
    c._http = tenant
    return c


ROW_OK = _resp(200, {"results": [{"tables": [{"rows": [{"[t]": 1}]}]}]})

# Catalog the service principal indexed earlier: one model in a workspace the
# end user holds no role in.
PRIOR = {
    "shared_orders/Orders": {
        "columns": [{"name": "id", "dtype": "int64"}, {"name": "Region", "dtype": "string"}],
        "pks": [], "fks": [],
        "metadata_json": {"powerbi": {
            "datasetId": "5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f", "workspaceId": "7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b",
            "workspaceName": "obo-itemshare", "datasetName": "shared_orders",
            "tableName": "Orders",
        }},
    }
}


def _no_listing(tenant):
    """The identity holds no workspace role: /groups is empty."""
    tenant.route("GET", "/groups", _resp(200, {"value": []}))


def test_item_shared_model_is_discovered_by_probe():
    """The model is in neither listing, but the identity CAN query it — it must
    end up in this identity's catalog."""
    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", ROW_OK)

    tables = _client(t).get_schemas(prior_tables=PRIOR)

    assert [x.name for x in tables] == ["shared_orders/Orders"]
    assert [c.name for c in tables[0].columns] == ["id", "Region"]
    # Probed tenant-level: the workspace-scoped URL would 401 for this identity.
    assert t.attempted("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries")


def test_unqueryable_model_is_not_added_to_the_catalog():
    """A model the identity cannot query must stay out of their catalog — the
    probe is the authorization check, so a 404/401 means 'not yours'."""
    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries",
            _resp(404, {"error": {"code": "PowerBIEntityNotFound"}}))

    assert _client(t).get_schemas(prior_tables=PRIOR) == []


def test_rls_model_without_role_membership_is_not_added():
    """Build permission alone is not enough on an RLS model: Power BI answers
    401 RLSNotAuthorizedForModel until the user is in an RLS role. Treated the
    same as no access."""
    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries",
            _resp(401, {"error": {"code": "RLSNotAuthorizedForModel"}}))

    c = _client(t)
    assert c.get_schemas(prior_tables=PRIOR) == []
    # ...and the user is told why. Power BI named the cause, so reporting it is
    # repetition, not diagnosis: "HTTP 401" sends them to an admin for Build
    # permission they already hold, and never mentions the RLS role that is
    # the actual fix.
    [diag] = c.discovery_diagnostics
    assert diag["datasetName"] == "shared_orders"
    assert "row-level security (RLS)" in diag["reason"]
    assert c.index_stats()["unreadable_dataset_count"] == 1


def test_unnamed_refusal_is_reported_as_nothing():
    """A service principal is refused on an RLS model with a bare 401 — no
    error code (docs/feedback-loops/powerbi-obo-rls.md). We cannot tell that
    from a plain lack of Build permission, so we must not name a cause, and
    must not file a diagnostic saying one thing or the other."""
    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", _resp(401, {}))

    c = _client(t)
    assert c.get_schemas(prior_tables=PRIOR) == []
    assert c.discovery_diagnostics == []


def test_rls_refusal_names_rls_in_the_connection_test():
    """The same 401 through test_connection. The body carries only an error
    CODE, so a reader of `message` alone reports a bare HTTP 401."""
    t = _Tenant()
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "ws-1", "name": "sales"}]}))
    t.route("GET", "/groups/ws-1/datasets",
            _resp(200, {"value": [{"id": "ds-rls", "name": "jtlv3"}]}))
    t.route("POST", "/groups/ws-1/datasets/ds-rls/executeQueries",
            _resp(401, {"error": {"code": "RLSNotAuthorizedForModel"}}))

    result = _client(t).test_connection()

    assert result["success"] is False
    assert "jtlv3" in result["message"]
    assert "row-level security (RLS)" in result["message"]
    # A known cause is stated, not advised around. The generic paragraph opens
    # by telling the reader to make the identity a workspace Member — which on
    # an RLS model disables RLS instead of fixing the access.
    assert "Member or Contributor" not in result["message"]
    assert "Build permission" not in result["message"]


def test_a_named_cause_survives_a_later_bare_refusal():
    """Probing a second workspace must not overwrite the one refusal we can
    explain — otherwise the RLS finding disappears behind a generic 401."""
    t = _Tenant()
    t.route("GET", "/groups", _resp(200, {"value": [
        {"id": "ws-rls", "name": "verify-rls"},
        {"id": "ws-2", "name": "sales"},
    ]}))
    t.route("GET", "/groups/ws-rls/datasets",
            _resp(200, {"value": [{"id": "ds-rls", "name": "jtlv3"}]}))
    t.route("GET", "/groups/ws-2/datasets",
            _resp(200, {"value": [{"id": "ds-2", "name": "orders"}]}))
    t.route("POST", "/groups/ws-rls/datasets/ds-rls/executeQueries",
            _resp(401, {"error": {"code": "RLSNotAuthorizedForModel"}}))
    t.route("POST", "/groups/ws-2/datasets/ds-2/executeQueries", _resp(401, {}))

    result = _client(t).test_connection()

    assert result["success"] is False
    assert "jtlv3" in result["message"]
    assert "row-level security (RLS)" in result["message"]


def test_connection_test_keeps_power_bis_own_message_when_it_sends_one():
    """A 401 that DOES carry a message must still show it — naming the cause
    is an addition, never a replacement for what Power BI said."""
    t = _Tenant()
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "ws-1", "name": "sales"}]}))
    t.route("GET", "/groups/ws-1/datasets",
            _resp(200, {"value": [{"id": "ds-1", "name": "orders"}]}))
    t.route("POST", "/groups/ws-1/datasets/ds-1/executeQueries",
            _resp(401, {"error": {"message": "Effective identity is required"}}))

    result = _client(t).test_connection()

    assert result["success"] is False
    assert "Effective identity is required" in result["message"]
    assert "row-level security (RLS)" not in result["message"]
    # Cause unknown → the pre-existing generic guidance still applies.
    assert "Member or Contributor" in result["message"]


def test_listed_datasets_are_not_probed():
    """Datasets the workspace listing already returned must not cost an extra
    probe — executeQueries is rate-limited per user."""
    t = _Tenant()
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b", "name": "obo-itemshare"}]}))
    t.route("GET", "/groups/7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b/datasets",
            _resp(200, {"value": [{"id": "5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f", "name": "shared_orders"}]}))
    t.route("GET", "/groups/7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b/reports", _resp(200, {"value": []}))

    tables = _client(t).get_schemas(prior_tables=PRIOR)

    assert [x.name for x in tables] == ["shared_orders/Orders"]
    assert t.count("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries") == 0


def test_probe_count_is_capped(monkeypatch):
    """A large catalog must not spend the user's whole executeQueries budget."""
    t = _Tenant()
    _no_listing(t)
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", 3)
    prior = {
        f"m{i}/T": {
            "columns": [{"name": "id", "dtype": "int64"}], "pks": [], "fks": [],
            "metadata_json": {"powerbi": {"datasetId": f"ds{i}", "workspaceId": "7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b",
                                          "datasetName": f"m{i}", "tableName": "T"}},
        }
        for i in range(10)
    }
    for i in range(10):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", ROW_OK)

    tables = _client(t).get_schemas(prior_tables=prior)

    assert len(tables) == 3
    assert sum(t.count("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries") for i in range(10)) == 3


def _unlisted_prior(n):
    return {
        f"m{i}/T": {
            "columns": [{"name": "id", "dtype": "int64"}], "pks": [], "fks": [],
            "metadata_json": {"powerbi": {"datasetId": f"ds{i}", "workspaceId": "7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b",
                                          "datasetName": f"m{i}", "tableName": "T"}},
        }
        for i in range(n)
    }


@pytest.mark.parametrize("cap,known", [(3, 10), (5, 6), (1, 40)])
def test_probe_cap_does_not_block_the_catalog_from_publishing(monkeypatch, cap, known):
    """More known-but-unlisted models than the probe cap is the normal state of
    a large tenant for every item-shared user, and it does not go away by
    retrying: each run would hit the same cap. The cap bounds the probes; it
    must not turn the whole run into 'incomplete, previous catalog retained',
    or that user's catalog can never refresh again."""
    from app.data_sources.clients.discovery import require_complete_discovery

    t = _Tenant()
    _no_listing(t)
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", cap)
    for i in range(known):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", ROW_OK)

    c = _client(t)
    published = require_complete_discovery(c, c.get_schemas(prior_tables=_unlisted_prior(known)))

    assert len(published) == cap
    assert sum(t.count("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries") for i in range(known)) == cap


def test_query_falls_back_to_tenant_level_on_401():
    """The workspace-scoped endpoint 401s for an item-level identity; the query
    must still run via the tenant-level endpoint."""
    t = _Tenant()
    t.route("POST", "/groups/7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", _resp(401))
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries",
            _resp(200, {"results": [{"tables": [{"rows": [{"Orders[Region]": "EMEA"}]}]}]}))

    c = _client(t)
    c.attach_table_metadata([{"name": n, "metadata_json": v["metadata_json"]} for n, v in PRIOR.items()])
    df = c.execute_query("EVALUATE Orders", "shared_orders/Orders")

    assert list(df["Region"]) == ["EMEA"]
    assert "7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b" in c._tenant_scoped_workspaces


def test_tenant_level_fallback_is_sticky_per_workspace():
    """After one fallback the workspace-scoped URL is not retried again — the
    401 is a property of the identity, not of the query."""
    t = _Tenant()
    t.route("POST", "/groups/7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", _resp(401))
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries",
            _resp(200, {"results": [{"tables": [{"rows": [{"Orders[Region]": "EMEA"}]}]}]}))

    c = _client(t)
    c.attach_table_metadata([{"name": n, "metadata_json": v["metadata_json"]} for n, v in PRIOR.items()])
    for _ in range(3):
        c.execute_query("EVALUATE Orders", "shared_orders/Orders")

    assert t.count("POST", "/groups/7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries") == 1
    assert t.count("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries") == 3


def test_group_scoped_success_never_falls_back():
    """A workspace member keeps using the workspace-scoped endpoint."""
    t = _Tenant()
    t.route("POST", "/groups/7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries",
            _resp(200, {"results": [{"tables": [{"rows": [{"Orders[Region]": "US"}]}]}]}))

    c = _client(t)
    c.attach_table_metadata([{"name": n, "metadata_json": v["metadata_json"]} for n, v in PRIOR.items()])
    c.execute_query("EVALUATE Orders", "shared_orders/Orders")

    assert c._tenant_scoped_workspaces == set()
    assert t.count("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries") == 0


def test_connect_succeeds_with_no_workspace_role_but_a_queryable_model():
    """The connect gate must not reject a user who holds no workspace role: a
    failed test deletes their credential, so this is the difference between
    'sees fewer tables' and 'cannot connect at all'."""
    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", ROW_OK)

    c = _client(t)
    c.attach_table_metadata([{"name": n, "metadata_json": v["metadata_json"]} for n, v in PRIOR.items()])
    res = c.test_connection()

    assert res["success"] is True
    assert "shared_orders" in res["message"]


def test_connect_fails_cleanly_when_nothing_is_queryable():
    """No workspace role AND no reachable model is a real failure — but it must
    report connectivity so an admin can still save the connection."""
    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", _resp(404))

    c = _client(t)
    c.attach_table_metadata([{"name": n, "metadata_json": v["metadata_json"]} for n, v in PRIOR.items()])
    res = c.test_connection()

    assert res["success"] is False
    assert res["connectivity"] is True
    assert "Build permission" in res["message"]


@pytest.mark.parametrize("code", [401, 403])
def test_forbidden_workspace_still_checks_the_known_catalog(code):
    """A user who can list a workspace but not query it may still hold Build on
    a model elsewhere; that must not be reported as a permission failure."""
    t = _Tenant()
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "ws1", "name": "Sales"}]}))
    t.route("GET", "/groups/ws1/datasets", _resp(200, {"value": [{"id": "d1", "name": "Blocked"}]}))
    t.route("POST", "/groups/ws1/datasets/d1/executeQueries", _resp(code))
    t.route("POST", "/v1.0/myorg/datasets/5d1f2e3a-0b4c-4d6e-8f70-9a1b2c3d4e5f/executeQueries", ROW_OK)

    c = _client(t)
    c.attach_table_metadata([{"name": n, "metadata_json": v["metadata_json"]} for n, v in PRIOR.items()])
    res = c.test_connection()

    assert res["success"] is True


# --- Paced probing in a tracked background run of a user's own catalog -----

class _Run:
    """What the background indexing runner hands the client (a durable-unit
    sink): its presence is what marks a crawl nobody is waiting on. Empty, so
    nothing is reused from an earlier attempt."""

    def staged(self, *a, **k):
        return None

    def put(self, *a, **k):
        pass


class _FakeClock:
    """Pacing waits on this instead of the wall clock; each probe records the
    time it went out."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _paced_tenant(monkeypatch, known, queryable=None, throttled=()):
    t = _Tenant()
    _no_listing(t)
    clock = _FakeClock()
    sent_at = []
    ok = queryable if queryable is not None else range(known)

    def probe_response(i):
        if i in throttled:
            resp = _resp(429, {})
            resp.headers = {"Retry-After": "0"}
            return resp
        return ROW_OK if i in ok else _resp(404, {"error": {"code": "PowerBIEntityNotFound"}})

    original = t._dispatch

    def dispatch(method, url):
        if method.upper() == "POST" and url.endswith("/executeQueries"):
            sent_at.append(clock.now)
        return original(method, url)

    t._dispatch = dispatch
    for i in range(known):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", probe_response(i))
    monkeypatch.setattr(PowerBIClient, "_probe_clock", staticmethod(clock.monotonic))
    monkeypatch.setattr(PowerBIClient, "_probe_sleep", staticmethod(clock.sleep))
    return t, clock, sent_at


@pytest.mark.parametrize("known", [41, 75, 300])
def test_background_run_probes_every_known_model_within_the_rate_limit(monkeypatch, known):
    """More item-shared models than the old cap all reach the user's catalog
    in ONE background run, and no window ever sends more probes than the
    burst plus the paced rate allows (Microsoft: 120/min/user, shared with
    the user's own queries)."""
    from app.data_sources.clients.discovery import require_complete_discovery

    t, clock, sent_at = _paced_tenant(monkeypatch, known)
    # One worker: the fake clock only moves while the pacer waits, so this
    # makes "sent at" exact rather than whenever a thread got scheduled.
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)
    c = _client(t)
    published = require_complete_discovery(
        c, c.get_schemas(prior_tables=_unlisted_prior(known), unit_sink=_Run()))

    assert len(published) == known
    assert len(sent_at) == known
    burst, rate = PowerBIClient.PROBE_BURST, PowerBIClient.PROBE_RATE_PER_S
    for i, at in enumerate(sent_at):
        assert i + 1 <= burst + rate * at + 1e-9
    # The busiest minute stays well under Microsoft's 120.
    busiest = max(sum(1 for b in sent_at if a <= b < a + 60) for a in sent_at)
    assert busiest <= burst + rate * 60 < 120


@pytest.mark.parametrize("known", [1, 25, 40])
def test_background_run_with_few_models_is_not_slowed(monkeypatch, known):
    """Up to the burst, a background run probes exactly as fast as before."""
    t, clock, sent_at = _paced_tenant(monkeypatch, known)
    c = _client(t)
    c.get_schemas(prior_tables=_unlisted_prior(known), unit_sink=_Run())

    assert len(sent_at) == known
    assert clock.sleeps == []


def test_request_someone_waits_on_keeps_the_fast_cap(monkeypatch):
    """Reload, chat warm-up and credential saves run without a tracked run:
    they keep the old fast, capped probe and never wait on pacing."""
    t, clock, sent_at = _paced_tenant(monkeypatch, 100)
    c = _client(t)
    c.get_schemas(prior_tables=_unlisted_prior(100))

    assert len(sent_at) == PowerBIClient.MAX_UNLISTED_PROBES
    assert clock.sleeps == []
    assert len(c.unprobed_dataset_ids()) == 100 - PowerBIClient.MAX_UNLISTED_PROBES


def test_org_identity_background_run_keeps_the_fast_cap(monkeypatch):
    """The organisation's own identity (service principal) is not a user's
    item-level access: its background runs keep today's timing."""
    t, clock, sent_at = _paced_tenant(monkeypatch, 100)
    c = PowerBIClient(tenant_id="t", client_id="c", client_secret="s")
    c._access_token = "tok"   # minted, not delegated
    c._http = t
    c.get_schemas(prior_tables=_unlisted_prior(100), unit_sink=_Run())

    assert len(sent_at) == PowerBIClient.MAX_UNLISTED_PROBES
    assert clock.sleeps == []


def test_stop_request_is_honoured_while_pacing(monkeypatch):
    """A cancel must stop a long paced probe promptly, not after it."""
    from app.data_sources.clients.progress import IndexingCancelled

    t, clock, sent_at = _paced_tenant(monkeypatch, 300)

    def progress(phase, item, done, total):
        if clock.now >= 30:
            raise IndexingCancelled()

    c = _client(t)
    with pytest.raises(IndexingCancelled):
        c.get_schemas(prior_tables=_unlisted_prior(300), unit_sink=_Run(),
                      progress_callback=progress)

    assert len(sent_at) < 300
    assert clock.now < 40


def test_background_run_reads_listed_models_before_the_long_probe(monkeypatch):
    """The paced probe can take most of the token's life, so in a background
    run the listed models are read first, with a token as fresh as before.
    The reached models are then read live too (a forced refresh); one whose
    live read fails keeps its catalog definition instead of being dropped."""
    from app.data_sources.clients.discovery import require_complete_discovery

    t = _Tenant()
    clock = _FakeClock()
    monkeypatch.setattr(PowerBIClient, "_probe_clock", staticmethod(clock.monotonic))
    monkeypatch.setattr(PowerBIClient, "_probe_sleep", staticmethod(clock.sleep))
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "ws-l", "name": "listed"}]}))
    t.route("GET", "/groups/ws-l/datasets", _resp(200, {"value": [{"id": "ds-l", "name": "L"}]}))
    t.route("GET", "/groups/ws-l/reports", _resp(200, {"value": []}))
    known = 50
    for i in range(known):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", ROW_OK)

    c = _client(t)
    published = require_complete_discovery(c, c.get_schemas(
        prior_tables=_unlisted_prior(known), unit_sink=_Run(), force_refresh=True))

    first_probe = next(n for n, (m, u) in enumerate(t.calls) if "/v1.0/myorg/datasets/ds" in u)
    listed_read = [n for n, (m, u) in enumerate(t.calls) if "/datasets/ds-l/" in u and m == "POST"]
    assert listed_read and max(listed_read) < first_probe
    # Every reached model was read live after its probe; the reads all failed
    # here (404), and every model is still published from the catalog.
    for i in range(known):
        assert t.count("POST", f"/datasets/ds{i}/executeQueries") > 1
    assert {x.name for x in published} >= {f"m{i}/T" for i in range(known)}


def _live_columns(*names):
    return [{"name": "T", "columns": [{"name": n, "dataType": "Int64"} for n in names], "measures": []}]


@pytest.mark.parametrize("known", [3, 45, 120])
def test_background_refresh_shows_a_column_added_to_a_shared_model(monkeypatch, known):
    """Someone adds a column to item-shared models in Power BI; the user's
    Reindex (a background, forced refresh) must show it, as it does today."""
    t, clock, sent_at = _paced_tenant(monkeypatch, known)
    monkeypatch.setattr(PowerBIClient, "get_dataset_tables_with_reason",
                        lambda self, ws_id, ds_id: (_live_columns("id", "discount"), [], None))
    c = _client(t)
    published = c.get_schemas(prior_tables=_unlisted_prior(known), unit_sink=_Run(),
                               force_refresh=True)

    assert len(published) == known
    assert all([col.name for col in x.columns] == ["id", "discount"] for x in published)


def test_reached_models_not_read_before_the_token_expires_keep_their_definition(monkeypatch):
    """When the token is about to expire, no live read starts; those models
    keep their catalog definition (not dropped), until the next refresh."""
    t, clock, sent_at = _paced_tenant(monkeypatch, 5)
    base = 1_700_000_000.0
    now = {"t": base}
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: now["t"]))
    reads = []

    def read(self, ws_id, ds_id):
        reads.append(ds_id)
        return _live_columns("id", "discount"), [], None

    monkeypatch.setattr(PowerBIClient, "get_dataset_tables_with_reason", read)
    dispatch = t._dispatch

    def last_probe_then_time_passes(method, url):
        resp = dispatch(method, url)
        if len(sent_at) == 5:   # the probe phase is over: the token is nearly gone
            now["t"] = base + 3600 - PowerBIClient.PROBE_TOKEN_MARGIN_S
        return resp

    t._dispatch = last_probe_then_time_passes
    c = _client(t, token=_jwt(base + 3600))
    published = c.get_schemas(prior_tables=_unlisted_prior(5), unit_sink=_Run(), force_refresh=True)

    assert reads == []
    assert len(published) == 5
    assert all([col.name for col in x.columns] == ["id"] for x in published)


def test_throttled_probe_is_kept_not_failed(monkeypatch):
    """A probe Power BI still throttles after retries says nothing about
    access: the model is reported unprobed and the run publishes."""
    from app.data_sources.clients.discovery import require_complete_discovery

    t = _Tenant()
    _no_listing(t)
    throttled = _resp(429, {})
    throttled.headers = {"Retry-After": "0.001"}
    t.route("POST", "/v1.0/myorg/datasets/ds0/executeQueries", ROW_OK)
    t.route("POST", "/v1.0/myorg/datasets/ds1/executeQueries", throttled)

    c = _client(t)
    published = require_complete_discovery(c, c.get_schemas(prior_tables=_unlisted_prior(2)))

    assert [x.name for x in published] == ["m0/T"]
    assert published.unprobed_dataset_ids == frozenset({"ds1"})


def test_paced_probing_stops_before_the_token_expires(monkeypatch):
    """A delegated token is not refreshed mid-run, and a probe sent with an
    expired one is refused exactly like a model the user does not hold. The
    paced probe must stop with a margin, leaving the rest unprobed (kept),
    never send a probe past that point, and still publish."""
    from app.data_sources.clients.discovery import require_complete_discovery

    known = 1000
    t, clock, sent_at = _paced_tenant(monkeypatch, known)
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)
    base = 1_700_000_000.0
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: base + clock.now))
    lifetime = 600
    c = _client(t, token=_jwt(base + lifetime))
    published = require_complete_discovery(
        c, c.get_schemas(prior_tables=_unlisted_prior(known), unit_sink=_Run()))

    deadline = lifetime - PowerBIClient.PROBE_TOKEN_MARGIN_S
    assert sent_at and max(sent_at) < deadline
    assert len(published) == len(sent_at)
    assert len(published.unprobed_dataset_ids) == known - len(sent_at)


def test_token_near_expiry_still_probes_what_the_fast_cap_did(monkeypatch):
    """A run that starts with a token already inside the safety margin (the
    OAuth refresh only renews under 5 minutes) must not probe fewer models
    than before the change: the first MAX_UNLISTED_PROBES still go out, only
    the extra paced ones are left unprobed."""
    from app.data_sources.clients.discovery import require_complete_discovery

    known = 100
    t, clock, sent_at = _paced_tenant(monkeypatch, known)
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)
    base = 1_700_000_000.0
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: base + clock.now))
    c = _client(t, token=_jwt(base + PowerBIClient.PROBE_TOKEN_MARGIN_S - 10))
    published = require_complete_discovery(
        c, c.get_schemas(prior_tables=_unlisted_prior(known), unit_sink=_Run()))

    assert len(sent_at) == PowerBIClient.MAX_UNLISTED_PROBES
    assert len(published) == PowerBIClient.MAX_UNLISTED_PROBES
    assert len(published.unprobed_dataset_ids) == known - PowerBIClient.MAX_UNLISTED_PROBES


def test_token_without_readable_expiry_keeps_the_fast_cap(monkeypatch):
    """If we cannot tell when the token expires we do not start a long probe:
    the cap holds. It is still a background run, so it is still paced."""
    t, clock, sent_at = _paced_tenant(monkeypatch, 100)
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)
    c = _client(t, token="opaque-token")
    c.get_schemas(prior_tables=_unlisted_prior(100), unit_sink=_Run())

    assert len(sent_at) == PowerBIClient.MAX_UNLISTED_PROBES
    _assert_within_rate(sent_at)


def test_network_failure_on_a_probe_is_kept_not_failed():
    """A probe the network failed (timeout, reset) says nothing about access:
    reported unprobed, and the rest of the run publishes."""
    import requests

    from app.data_sources.clients.discovery import require_complete_discovery

    t = _Tenant()
    _no_listing(t)
    t.route("POST", "/v1.0/myorg/datasets/ds0/executeQueries", ROW_OK)
    original = t._dispatch

    def dispatch(method, url):
        if "/datasets/ds1/" in url:
            raise requests.ConnectionError("connection reset")
        return original(method, url)

    t._dispatch = dispatch
    c = _client(t)
    published = require_complete_discovery(c, c.get_schemas(prior_tables=_unlisted_prior(2)))

    assert [x.name for x in published] == ["m0/T"]
    assert published.unprobed_dataset_ids == frozenset({"ds1"})


def test_deferred_probe_sends_nothing_once_the_token_deadline_has_passed(monkeypatch):
    """The paced probe runs after the listed models are read. If reading them
    takes the token past its deadline, no probe may go out (an expired token
    is refused like a model the user does not hold, which would revoke it):
    the unlisted models are kept as unprobed instead."""
    from app.data_sources.clients.discovery import require_complete_discovery

    known = 100
    t = _Tenant()
    clock = _FakeClock()
    monkeypatch.setattr(PowerBIClient, "_probe_clock", staticmethod(clock.monotonic))
    monkeypatch.setattr(PowerBIClient, "_probe_sleep", staticmethod(clock.sleep))
    base = 1_700_000_000.0
    now = {"t": base}
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: now["t"]))
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "ws-l", "name": "listed"}]}))
    t.route("GET", "/groups/ws-l/datasets", _resp(200, {"value": [{"id": "ds-l", "name": "L"}]}))
    t.route("GET", "/groups/ws-l/reports", _resp(200, {"value": []}))
    for i in range(known):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", ROW_OK)

    def slow_listed_read(self, ws_id, ds_id):
        # Reading the listed model outlasts what the token had left.
        now["t"] = base + 3600
        return _live_columns("id"), [], None

    monkeypatch.setattr(PowerBIClient, "get_dataset_tables_with_reason", slow_listed_read)
    c = _client(t, token=_jwt(base + PowerBIClient.PROBE_TOKEN_MARGIN_S + 60))
    published = require_complete_discovery(c, c.get_schemas(
        prior_tables=_unlisted_prior(known), unit_sink=_Run(), force_refresh=True))

    assert not any("/v1.0/myorg/datasets/ds" in u for _, u in t.calls)
    assert len(published.unprobed_dataset_ids) == known


def _assert_within_rate(sent_at):
    burst, rate = PowerBIClient.PROBE_BURST, PowerBIClient.PROBE_RATE_PER_S
    for n, at in enumerate(sorted(sent_at), start=1):
        assert n <= burst + rate * at + 1e-9, (n, at)


@pytest.mark.parametrize("known", [45, 70, 150])
def test_every_executequeries_attempt_shares_the_rate_limit(monkeypatch, known):
    """Probes, the live reads that follow them, and the retries Power BI's
    429s trigger all draw on the user's one executeQueries budget: counted
    per HTTP attempt, they must stay within the paced rate."""
    # Every other probe is throttled, and so is every live read.
    t, clock, sent_at = _paced_tenant(monkeypatch, known, throttled=range(0, known, 2))
    throttled = _resp(429, {})
    throttled.headers = {"Retry-After": "0"}
    t.route("POST", "/executeQueries", throttled)

    def read(self, ws_id, ds_id):
        for _ in range(3):   # DAX INFO, COLUMNSTATISTICS, relationships
            self._request("POST", f"{self.BASE_URL}/groups/{ws_id}/datasets/{ds_id}/executeQueries")
        return [], [], None

    monkeypatch.setattr(PowerBIClient, "get_dataset_tables_with_reason", read)
    c = _client(t)
    published = c.get_schemas(prior_tables=_unlisted_prior(known), unit_sink=_Run(),
                              force_refresh=True)

    reached = known // 2
    # Every throttled request was retried (3 attempts), and every one counted.
    assert len(sent_at) == 3 * (known - reached) + reached + reached * 3 * 3
    _assert_within_rate(sent_at)
    assert len(published) == reached
    assert len(c.unprobed_dataset_ids()) == known - reached


def test_capped_probe_never_reports_access_lost_when_the_token_runs_out(monkeypatch):
    """A refresh someone waits on probes up to MAX_UNLISTED_PROBES with no
    pacing. If the token expires part-way, a probe must not be sent past it,
    and one Power BI refuses because the token has expired is not "no
    access": those models are kept as unprobed, none is revoked."""
    known = PowerBIClient.MAX_UNLISTED_PROBES
    t = _Tenant()
    _no_listing(t)
    clock = _FakeClock()
    base = 1_700_000_000.0
    expires = base + PowerBIClient.EXPIRY_SKEW_S + 5
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: base + clock.now))
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)
    original = t._dispatch
    sent = []

    def slow_probe(method, url):
        if url.endswith("/executeQueries"):
            sent.append(base + clock.now)
            clock.now += 1.0                         # each probe takes a second
            if base + clock.now >= expires:
                return _resp(401, {"error": {"code": "TokenExpired"}})
            return ROW_OK
        return original(method, url)

    t._dispatch = slow_probe
    c = _client(t, token=_jwt(expires))
    published = c.get_schemas(prior_tables=_unlisted_prior(known))

    assert sent and max(sent) < expires - PowerBIClient.EXPIRY_SKEW_S
    assert len(published) + len(c.unprobed_dataset_ids()) == known
    assert c.discovery_diagnostics == []


def test_capped_probe_checks_every_known_model_over_repeated_refreshes(monkeypatch):
    """A refresh someone waits on probes at most MAX_UNLISTED_PROBES. It must
    not always pick the same ones, or a model past the cap is kept unchecked
    forever, even after the user loses access to it."""
    t = _Tenant()
    _no_listing(t)
    known, cap = 20, 5
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", cap)
    import random
    monkeypatch.setattr(PowerBIClient, "_probe_rng", random.Random(7))
    for i in range(known):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", ROW_OK)

    for _ in range(30):
        _client(t).get_schemas(prior_tables=_unlisted_prior(known))

    probed = {i for i in range(known) if t.attempted("POST", f"/v1.0/myorg/datasets/ds{i}/")}
    assert probed == set(range(known))


def _mixed_tenant(monkeypatch, listed):
    """Models in the user's own workspace (listed, read live: 2 requests
    each) plus item-shared ones (probed). Records each executeQueries time."""
    t = _Tenant()
    clock = _FakeClock()
    monkeypatch.setattr(PowerBIClient, "_probe_clock", staticmethod(clock.monotonic))
    monkeypatch.setattr(PowerBIClient, "_probe_sleep", staticmethod(clock.sleep))
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)
    t.route("GET", "/groups", _resp(200, {"value": [{"id": "ws-l", "name": "listed"}]}))
    t.route("GET", "/groups/ws-l/datasets",
            _resp(200, {"value": [{"id": f"l{i}", "name": f"L{i}"} for i in range(listed)]}))
    t.route("GET", "/groups/ws-l/reports", _resp(200, {"value": []}))
    t.route("POST", "/executeQueries", ROW_OK)
    sent_at = []
    original = t._dispatch

    def dispatch(method, url):
        if url.endswith("/executeQueries"):
            sent_at.append(clock.now)
        return original(method, url)

    t._dispatch = dispatch

    def read(self, ws_id, ds_id):
        for _ in range(2):   # DAX INFO + relationships
            self._request("POST", f"{self.BASE_URL}/groups/{ws_id}/datasets/{ds_id}/executeQueries")
        return _live_columns("id"), [], None

    monkeypatch.setattr(PowerBIClient, "get_dataset_tables_with_reason", read)
    return t, clock, sent_at


@pytest.mark.parametrize("listed", [40, 130, 250])
def test_background_run_stays_within_the_rate_limit_however_many_models_are_listed(
    monkeypatch, listed,
):
    """A background run's listed-model reads and its paced probe draw on the
    one per-user budget (Microsoft: 120/min/user): in no minute of the run,
    whatever the catalog's shape, do they exceed it."""
    shared = 70
    t, clock, sent_at = _mixed_tenant(monkeypatch, listed)
    c = _client(t, token=_jwt(time.time() + 6 * 3600))
    published = c.get_schemas(prior_tables=_unlisted_prior(shared), unit_sink=_Run())

    assert len(published) == listed + shared
    assert len(sent_at) == 2 * listed + shared
    _assert_within_rate(sent_at)
    busiest = max(sum(1 for b in sent_at if a <= b < a + 60) for a in sent_at)
    assert busiest <= 120


def test_pacing_never_waits_past_the_token_deadline(monkeypatch):
    """With little token left, a paced run must not sit waiting for turns it
    can no longer use: no request waits past its deadline, nothing is sent
    after it, and the shared models it never reached are kept as unprobed."""
    listed, shared = 250, 70
    t, clock, sent_at = _mixed_tenant(monkeypatch, listed)
    base = 1_700_000_000.0
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: base + clock.now))
    expires = base + PowerBIClient.PROBE_TOKEN_MARGIN_S + 10
    c = _client(t, token=_jwt(expires))
    c.get_schemas(prior_tables=_unlisted_prior(shared), unit_sink=_Run())

    last_useful = expires - PowerBIClient.EXPIRY_SKEW_S - base
    assert sent_at and max(sent_at) < last_useful
    assert clock.now <= last_useful
    assert len(c.unprobed_dataset_ids()) == shared


def test_forced_refresh_keeps_a_confirmed_model_whose_live_read_fails(monkeypatch):
    """A refresh someone waits on, forced: both item-shared models pass their
    probe, then the token runs out while the second is read live. A model
    whose access was just confirmed is not dropped (a personal catalog would
    revoke it): it keeps its last indexed definition, and the failed read is
    reported."""
    t = _Tenant()
    _no_listing(t)
    for i in range(2):
        t.route("POST", f"/v1.0/myorg/datasets/ds{i}/executeQueries", ROW_OK)
    base = 1_700_000_000.0
    expires = base + 3600
    now = {"t": base}
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: now["t"]))

    def read(self, ws_id, ds_id):
        if ds_id == "ds1":
            now["t"] = expires                # the token runs out during this read
            self._request("POST", f"{self.BASE_URL}/groups/{ws_id}/datasets/{ds_id}/executeQueries")
        return _live_columns("id", "discount"), [], None

    monkeypatch.setattr(PowerBIClient, "get_dataset_tables_with_reason", read)
    c = _client(t, token=_jwt(expires))
    published = c.get_schemas(prior_tables=_unlisted_prior(2), force_refresh=True)

    by_name = {x.name: [col.name for col in x.columns] for x in published}
    assert by_name == {"m0/T": ["id", "discount"], "m1/T": ["id"]}
    assert [d["datasetId"] for d in c.discovery_diagnostics] == ["ds1"]


def test_near_expiry_background_run_is_still_paced(monkeypatch):
    """A background run whose token is too close to expiry for the long probe
    (here: 310s at the start, and listing the workspaces takes 20s) falls
    back to the capped probe; its requests must still be paced like any
    other background run's, not sent as fast as possible."""
    listed, shared = 125, 70
    t, clock, sent_at = _mixed_tenant(monkeypatch, listed)
    base = 1_700_000_000.0
    monkeypatch.setattr(PowerBIClient, "_probe_wallclock", staticmethod(lambda: base + clock.now))
    dispatch = t._dispatch

    def slow_listing(method, url):
        if method.upper() == "GET" and url.rstrip("/").endswith("/groups"):
            clock.now += 20
        return dispatch(method, url)

    t._dispatch = slow_listing
    c = _client(t, token=_jwt(base + 310))
    c.get_schemas(prior_tables=_unlisted_prior(shared), unit_sink=_Run())

    assert sent_at
    _assert_within_rate([at - 20 for at in sent_at])
    busiest = max(sum(1 for b in sent_at if a <= b < a + 60) for a in sent_at)
    assert busiest <= 120
