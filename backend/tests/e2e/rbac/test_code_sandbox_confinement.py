"""Per-organization code sandbox confinement: who sets it, what it accepts,
and what GET /organization/code_sandbox reports.

- An org admin (manage_settings) sets `code_sandbox_confinement` to host,
  required or best_effort through PUT /organization/settings; a member cannot.
- Unknown values are refused with 400 and change nothing.
- best_effort is refused while the operator locked confinement on with an
  explicit BOW_SANDBOX_REQUIRE_LANDLOCK=1; required and host stay allowed.
- GET /organization/code_sandbox reports the host's capability and rule, the
  organization's choice, and the rule its runs get (effective_required /
  can_run), for any member.
"""
import pytest

from app.ai.code_execution.sandbox import landlock, seccomp

KEY = "code_sandbox_confinement"


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def org(test_client, bootstrap_admin, invite_user_to_org):
    admin = bootstrap_admin("sbxconf")
    t, org_id = admin["token"], admin["org_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=t)

    def call(who, method, path, **kw):
        token = t if who == "admin" else member["token"]
        return test_client.request(method, f"/api/{path}", headers=_h(token, org_id), **kw)

    def choice():
        return call("admin", "GET", "organization/settings").json()["config"][KEY]["value"]

    def put(who, value):
        return call(who, "PUT", "organization/settings", json={"config": {KEY: {"value": value}}})

    return type("Org", (), dict(call=staticmethod(call), choice=staticmethod(choice), put=staticmethod(put)))


@pytest.fixture
def host(monkeypatch):
    """Set the host: environment, the operator's env var, and the kernel."""
    def _set(environment="production", require_env=None, abi=6):
        monkeypatch.setenv("ENVIRONMENT", environment)
        monkeypatch.setenv("BOW_CODE_SANDBOX", "subprocess")
        if require_env is None:
            monkeypatch.delenv("BOW_SANDBOX_REQUIRE_LANDLOCK", raising=False)
        else:
            monkeypatch.setenv("BOW_SANDBOX_REQUIRE_LANDLOCK", require_env)
        # The kernel probes are the boundary the status reads.
        monkeypatch.setattr(landlock, "abi_version", lambda: abi)
        monkeypatch.setattr(seccomp, "unsupported_reason", lambda: "")
    return _set


@pytest.mark.e2e
def test_admin_sets_the_confinement_choice(org, host):
    host()
    assert org.choice() == "host"
    for value in ("required", "best_effort", "host", " Best_Effort "):
        assert org.put("admin", value).status_code == 200
        assert org.choice() == value.strip().lower()


@pytest.mark.e2e
@pytest.mark.parametrize("bad", ["off", "", 1, None, ["required"]])
def test_an_unknown_choice_is_refused(org, host, bad):
    host()
    assert org.put("admin", "required").status_code == 200
    assert org.put("admin", bad).status_code in (400, 422)
    assert org.choice() == "required"


@pytest.mark.e2e
@pytest.mark.parametrize("value", ["required", "best_effort", "host"])
def test_a_member_cannot_change_confinement(org, host, value):
    host()
    before = org.choice()
    assert org.put("member", value).status_code == 403
    assert org.choice() == before


@pytest.mark.e2e
def test_an_explicit_operator_floor_cannot_be_lowered(org, host):
    host(require_env="1")
    assert org.put("admin", "best_effort").status_code == 400
    assert org.choice() == "host"
    for value in ("required", "host"):
        assert org.put("admin", value).status_code == 200


@pytest.mark.e2e
@pytest.mark.parametrize("environment,require_env,abi,choice,required,can_run", [
    # Kernel with Landlock ABI 4+: every choice runs.
    ("production", None, 6, "host", True, True),
    ("production", None, 6, "best_effort", False, True),
    # Kernel without it: the choice decides.
    ("production", None, 0, "host", True, False),
    ("production", None, 3, "best_effort", False, True),
    ("development", None, 0, "host", False, True),
    ("development", None, 0, "required", True, False),
])
def test_status_reports_what_the_organizations_runs_get(org, host, environment, require_env, abi,
                                                         choice, required, can_run):
    host(environment, require_env, abi)
    assert org.put("admin", choice).status_code == 200
    for who in ("admin", "member"):
        r = org.call(who, "GET", "organization/code_sandbox")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["choice"] == choice
        assert body["landlock_abi"] == abi
        assert body["available"] is (abi >= 4)
        assert body["effective_required"] is required
        assert body["can_run"] is can_run
        assert body["host_locked"] is False
