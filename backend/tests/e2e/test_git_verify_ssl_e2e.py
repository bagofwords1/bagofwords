"""End-to-end: the Verify SSL switch through the real API, DB and git.

A self-hosted server whose certificate comes from a CA the backend does not
trust (tests/mocks/git_https_server.py; the process trusts another CA):

  * Git repository (instruction sync, /api/git/repositories): test connection
    is refused with the certificate hint while Verify SSL is on (the default)
    and passes with it off; create stores the switch (and indexes over the
    untrusted TLS), GET returns it, PUT changes it, and a member without
    manage_instructions cannot turn it off;
  * code connections (/api/data_sources, github_repo / gitlab_repo /
    bitbucket_repo): connecting is refused while the switch is on and works
    with ``config.verify_ssl = false``, after which the agent reads the code.
"""
from __future__ import annotations

import asyncio
import time
import uuid

import pytest

from tests.e2e.test_git_repo_connector_e2e import PROVIDERS, _tool_calls
from tests.mocks.git_https_server import GitHttpsServer, make_bare_repo, make_cert

pytestmark = pytest.mark.e2e

TOKEN = "glpat-e2e-verify-ssl-77"
FILES = {
    "README.md": "# Billing service\n",
    "src/billing/invoice.py": "def compute_invoice_total(lines):\n    return sum(l.amount for l in lines)\n",
    ".env": "STRIPE_KEY=sk_live_should_never_show\n",
    "instructions/revenue.md": "# Revenue\nExclude test orders.\n",
}


@pytest.fixture
def untrusted_srv(tmp_path, monkeypatch):
    from app.services import git_hardening, repo_cache

    root = tmp_path / "srv"
    root.mkdir()
    make_bare_repo(root, "acme/billing", FILES)
    monkeypatch.setattr(repo_cache, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(repo_cache, "_last_evict", time.time())
    monkeypatch.setattr(git_hardening, "_STATE_DIR", tmp_path / "state")
    for k in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(k, "127.0.0.1,localhost")
    srv = GitHttpsServer(root, cert_dir=tmp_path).start()
    other = tmp_path / "other-ca"
    other.mkdir()
    bundle, _ = make_cert(other)
    for k in ("GIT_SSL_CAINFO", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        monkeypatch.setenv(k, str(bundle))
    yield srv
    srv.stop()


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    return token, whoami(token)["organizations"][0]["id"]


# --- Git repository (instruction sync) ------------------------------------------

def _repo_payload(srv, **kw):
    srv.username, srv.password = "oauth2", TOKEN
    return {
        "provider": "gitlab", "repo_url": srv.url("acme/billing"), "branch": "main",
        "custom_host": srv.host, "access_token": TOKEN, "access_token_username": "oauth2",
        "write_enabled": True, **kw,
    }


def test_git_repository_verify_ssl_round_trip(
    untrusted_srv, test_client, create_user, login_user, whoami,
):
    token, org_id = _admin(create_user, login_user, whoami)
    h = _h(token, org_id)

    r = test_client.post("/api/git/repositories/test", headers=h, json=_repo_payload(untrusted_srv))
    assert r.status_code == 400, r.text
    assert "Verify SSL" in r.json()["detail"] and TOKEN not in r.text

    r = test_client.post("/api/git/repositories", headers=h, json=_repo_payload(untrusted_srv))
    assert r.status_code == 400, "creating with Verify SSL on must fail against an untrusted server"

    off = _repo_payload(untrusted_srv, verify_ssl=False)
    r = test_client.post("/api/git/repositories/test", headers=h, json=off)
    assert r.status_code == 200 and r.json()["success"] is True, r.text

    r = test_client.post("/api/git/repositories", headers=h, json=off)
    assert r.status_code == 200, r.text
    repo = r.json()
    assert repo["verify_ssl"] is False
    # Create clones the repository to index it (a failed clone answers 500).
    assert repo["status"] != "failed"

    got = test_client.get(f"/api/git/repositories/{repo['id']}", headers=h).json()
    assert got["verify_ssl"] is False
    listed = test_client.get("/api/git/repositories", headers=h).json()
    assert [x["verify_ssl"] for x in listed if x["id"] == repo["id"]] == [False]

    # Unrelated settings updates (verify_ssl absent or null) leave the switch alone.
    r = test_client.put(f"/api/git/repositories/{repo['id']}", headers=h,
                        json={"auto_publish": True, "verify_ssl": None})
    assert r.status_code == 200 and r.json()["verify_ssl"] is False, r.text

    r = test_client.put(f"/api/git/repositories/{repo['id']}", headers=h, json={"verify_ssl": True})
    assert r.status_code == 200 and r.json()["verify_ssl"] is True
    assert test_client.get(f"/api/git/repositories/{repo['id']}", headers=h).json()["verify_ssl"] is True


def test_git_repository_defaults_to_verifying(
    untrusted_srv, monkeypatch, test_client, create_user, login_user, whoami,
):
    """Without the field a repository verifies: it works once the CA is trusted."""
    token, org_id = _admin(create_user, login_user, whoami)
    monkeypatch.setenv("GIT_SSL_CAINFO", str(untrusted_srv.cert_path))
    r = test_client.post("/api/git/repositories", headers=_h(token, org_id),
                         json=_repo_payload(untrusted_srv))
    assert r.status_code == 200, r.text
    assert r.json()["verify_ssl"] is True


def test_member_cannot_change_verify_ssl(
    untrusted_srv, test_client, create_user, login_user, whoami,
):
    token, org_id = _admin(create_user, login_user, whoami)
    h = _h(token, org_id)
    repo = test_client.post("/api/git/repositories", headers=h,
                            json=_repo_payload(untrusted_srv, verify_ssl=False)).json()

    member_email = f"member_{uuid.uuid4().hex[:8]}@test.com"
    test_client.post(f"/api/organizations/{org_id}/members", headers=h,
                     json={"organization_id": org_id, "email": member_email, "role": "member"})
    create_user(email=member_email, password="test123")
    member_token = login_user(member_email, "test123")

    r = test_client.put(f"/api/git/repositories/{repo['id']}", headers=_h(member_token, org_id),
                        json={"verify_ssl": True})
    assert r.status_code == 403, r.text
    assert test_client.get(f"/api/git/repositories/{repo['id']}", headers=h).json()["verify_ssl"] is False


# --- code connections -------------------------------------------------------------

def _connect(test_client, token, org_id, srv, provider, **config):
    ds_type, creds, username = PROVIDERS[provider]
    srv.username, srv.password = username, creds["token"]
    return test_client.post("/api/data_sources", headers=_h(token, org_id), json={
        "name": f"{provider} billing {uuid.uuid4().hex[:6]}",
        "type": ds_type,
        "config": {"repo": "acme/billing", "host": srv.host, **config},
        "credentials": creds,
        "auth_policy": "system_only",
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    })


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_code_connection_verify_ssl(
    provider, untrusted_srv, test_client, create_user, login_user, whoami,
):
    token, org_id = _admin(create_user, login_user, whoami)

    refused = _connect(test_client, token, org_id, untrusted_srv, provider)
    assert refused.status_code >= 400
    assert "Verify SSL" in refused.text
    assert PROVIDERS[provider][1]["token"] not in refused.text

    r = _connect(test_client, token, org_id, untrusted_srv, provider, verify_ssl=False)
    assert r.status_code == 200, r.text
    ds = r.json()
    listed, grep, read, secret = asyncio.run(_tool_calls(ds["id"], ds["connections"][0]["id"]))
    assert "invoice.py" in str(listed)
    assert "compute_invoice_total" in str(grep)
    assert "sum(l.amount" in str(read)
    assert "sk_live_should_never_show" not in str(secret)
