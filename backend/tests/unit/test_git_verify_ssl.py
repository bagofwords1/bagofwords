"""Verify SSL switch for every git path, against a real HTTPS git server whose
certificate the backend does NOT trust (an internal CA, as on a self-hosted
GitHub Enterprise / GitLab / Bitbucket Server).

Contract:
  * Verify SSL on (the default, also when the setting is absent): every path
    refuses the untrusted server, and the error says how to fix it (the
    certificate hint) without echoing the token;
  * Verify SSL off: the same server works for
      - code connections (github_repo / gitlab_repo / bitbucket_repo):
        test connection, clone, file reads;
      - the instruction-sync Git repository: test connection, clone, push,
        and pull/merge-request creation through the provider's REST API;
  * a clone fetched without certificate checks is never served to a
    connection that verifies;
  * form values ("false") count as off, like every other Verify SSL switch.

Server: tests/mocks/git_https_server.py (git http-backend over HTTPS).
"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import unquote

import pytest
from fastapi import HTTPException

from tests.mocks.git_https_server import GitHttpsServer, git, make_bare_repo, make_cert

TOKEN = "glpat-verify-ssl-secret-42"


@pytest.fixture
def srv(tmp_path, monkeypatch):
    """HTTPS git server with a self-signed cert; the process trusts a DIFFERENT CA."""
    from app.services import git_hardening, repo_cache

    root = tmp_path / "srv"
    root.mkdir()
    work = make_bare_repo(root, "acme/models", {
        "models/orders.sql": "select 1\n",
        "instructions/revenue.md": "# Revenue\nExclude test orders.\n",
    })
    git("config", "http.receivepack", "true", cwd=root / "acme" / "models.git")
    monkeypatch.setattr(repo_cache, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(repo_cache, "_last_evict", time.time())
    monkeypatch.setattr(git_hardening, "_STATE_DIR", tmp_path / "state")
    for k in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(k, "127.0.0.1,localhost")
    s = GitHttpsServer(root, username="oauth2", password=TOKEN, cert_dir=tmp_path).start()
    other_ca = tmp_path / "other-ca"
    other_ca.mkdir()
    untrusted_bundle, _ = make_cert(other_ca)  # a valid CA, just not the server's
    for k in ("GIT_SSL_CAINFO", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        monkeypatch.setenv(k, str(untrusted_bundle))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    s.work = work
    yield s
    s.stop()


def _assert_cert_hint(message: str):
    assert "Verify SSL" in message, message
    assert TOKEN not in message


# --- code connections (repo_cache / GitRepoClient) ------------------------------

def _code_client(srv, **kw):
    from app.data_sources.clients.git_repo_client import GitLabRepoClient
    return GitLabRepoClient(repo="acme/models", host=srv.host, token=TOKEN, **kw)


@pytest.mark.parametrize("setting", [{}, {"verify_ssl": True}, {"verify_ssl": "true"}])
def test_code_connection_refuses_an_untrusted_server_by_default(srv, setting):
    result = _code_client(srv, **setting).test_connection()
    assert result["success"] is False
    _assert_cert_hint(result["message"])
    with pytest.raises(ValueError) as exc:
        _code_client(srv, **setting).list_files()
    _assert_cert_hint(str(exc.value))


@pytest.mark.parametrize("off", [False, "false", 0])
def test_code_connection_with_verify_ssl_off_reads_the_repository(srv, off):
    client = _code_client(srv, verify_ssl=off)
    assert client.test_connection()["success"] is True
    names = {f["name"] for f in client.list_files()}
    assert {"orders.sql", "revenue.md"} <= names
    content = client.read_file("models/orders.sql")
    assert "select 1" in str(content)


def test_unverified_clone_is_never_served_to_a_verifying_connection(srv):
    unverified = _code_client(srv, verify_ssl=False)
    unverified.list_files()
    assert unverified.last_checkout.status == "cloned"
    with pytest.raises(ValueError) as exc:
        _code_client(srv, verify_ssl=True).list_files()
    _assert_cert_hint(str(exc.value))


def test_code_connection_config_exposes_the_switch_defaulting_on():
    from app.schemas.data_sources.configs import GitRepoConfig
    field = GitRepoConfig.model_fields["verify_ssl"]
    assert field.default is True
    assert GitRepoConfig(repo="a/b").verify_ssl is True
    assert GitRepoConfig(repo="a/b", verify_ssl=False).verify_ssl is False


# --- instruction-sync Git repository (GitService) --------------------------------

def _repository(srv, **kw):
    """An unsaved GitRepository row pointing at the server (self-hosted GitLab)."""
    from app.models.git_repository import GitRepository
    repo = GitRepository(
        provider="gitlab", repo_url=srv.url("acme/models"), branch="main",
        custom_host=srv.host, write_enabled=True, access_token_username="oauth2", **kw,
    )
    repo.encrypt_access_token(TOKEN)
    return repo


async def _test_connection(srv, **kw):
    from app.schemas.git_repository_schema import GitRepositoryCreate
    from app.services.git_service import GitService
    payload = GitRepositoryCreate(
        provider="gitlab", repo_url=srv.url("acme/models"), branch="main",
        custom_host=srv.host, access_token=TOKEN, access_token_username="oauth2", **kw,
    )
    return await GitService().test_connection(db=None, git_repo=payload, organization=None)


@pytest.mark.parametrize("setting", [{}, {"verify_ssl": True}])
def test_git_repository_test_connection_refuses_untrusted_server_by_default(srv, setting):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_test_connection(srv, **setting))
    assert exc.value.status_code == 400
    _assert_cert_hint(exc.value.detail)


def test_git_repository_test_connection_with_verify_ssl_off(srv):
    result = asyncio.run(_test_connection(srv, verify_ssl=False))
    assert result["success"] is True


def test_git_repository_clone_follows_the_switch(srv, tmp_path):
    from app.services.git_service import GitService

    with pytest.raises(HTTPException) as exc:
        asyncio.run(GitService().clone_repository(_repository(srv), str(tmp_path / "on")))
    _assert_cert_hint(exc.value.detail)

    dest = tmp_path / "off"
    asyncio.run(GitService().clone_repository(_repository(srv, verify_ssl=False), str(dest)))
    assert (dest / "instructions" / "revenue.md").exists()
    # The switch is per command: nothing about it is written into the clone.
    assert "sslverify" not in (dest / ".git" / "config").read_text().lower()


def test_git_repository_push_with_verify_ssl_off(srv, tmp_path):
    """Write-back (BOW → Git) clones for push and pushes a branch over the same TLS."""
    from app.services.git_service import GitService

    service = GitService()
    repository = _repository(srv, verify_ssl=False)
    dest = tmp_path / "push"
    repo = asyncio.run(service._clone_for_push(repository, str(dest)))
    (dest / "instructions" / "new.md").write_text("# New\n")
    repo.git.checkout("-b", "BOW-1")
    repo.git.add("-A")
    repo.git.commit("-m", "bow build 1", env={
        "GIT_AUTHOR_NAME": "bow", "GIT_AUTHOR_EMAIL": "bow@example.com",
        "GIT_COMMITTER_NAME": "bow", "GIT_COMMITTER_EMAIL": "bow@example.com",
    })
    asyncio.run(service._push_branch(repository, repo, "BOW-1"))
    heads = git("ls-remote", "--heads", str(srv.project_root / "acme" / "models.git"))
    assert "refs/heads/BOW-1" in heads


@pytest.mark.parametrize("provider, api_path, web_key", [
    ("gitlab", "/api/v4/projects/acme%2Fmodels/merge_requests", "web_url"),
    ("github", "/api/v3/repos/acme/models/pulls", "html_url"),
])
def test_pull_request_api_follows_the_switch(srv, provider, api_path, web_key):
    from app.services.git_service import GitService

    calls = []

    def api(method, path, headers, body):
        if method == "POST" and path.startswith("/api/"):
            calls.append(path)
            return 201, {web_key: f"https://{srv.host}/acme/models/-/merge_requests/1"}
        return None

    srv.api = api
    service = GitService()

    on = _repository(srv)
    on.provider = provider
    assert asyncio.run(service.create_pr(on, "BOW-1", "main", "Build 1")) is None
    assert calls == [], "no request may reach a server whose certificate failed"

    off = _repository(srv, verify_ssl=False)
    off.provider = provider
    url = asyncio.run(service.create_pr(off, "BOW-1", "main", "Build 1"))
    assert url and url.endswith("/merge_requests/1")
    assert [unquote(p) for p in calls] == [unquote(api_path)]


@pytest.mark.parametrize("stderr", [
    # OpenSSL builds of libcurl
    "fatal: unable to access 'https://h/r.git/': SSL certificate problem: self-signed certificate",
    "fatal: unable to access 'https://h/r.git/': SSL certificate problem: unable to get local issuer certificate",
    # GnuTLS builds
    "fatal: unable to access 'https://h/r.git/': server certificate verification failed. CAfile: /x CRLfile: none",
    # newer libcurl (seen on GitHub-hosted Ubuntu runners)
    "fatal: unable to access 'https://h/r.git/': SSL certificate verification failed: certificate error, "
    "no details available. (CAfile: /x CRLfile: none)",
])
def test_every_libcurl_certificate_wording_gets_the_hint(stderr):
    from app.services.git_hardening import is_git_certificate_error
    assert is_git_certificate_error(stderr)


@pytest.mark.parametrize("stderr", [
    "fatal: Authentication failed for 'https://h/r.git/'",
    "fatal: repository 'https://h/r.git/' not found",
    "fatal: unable to access 'https://h/r.git/': Could not resolve host: h",
])
def test_other_git_failures_are_not_reported_as_certificate_errors(stderr):
    from app.services.git_hardening import is_git_certificate_error
    assert not is_git_certificate_error(stderr)
