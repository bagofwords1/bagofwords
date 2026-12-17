"""Per-organization Landlock setting (`landlock`: default / yes / no).

- An org admin (manage_settings) sets it through PUT /organization/settings;
  a member cannot.
- Unknown values are refused with 400 and change nothing.
- "no" is refused while the operator requires Landlock with an explicit
  BOW_SANDBOX_REQUIRE_LANDLOCK=1; "yes" and "default" stay allowed.
"""
import pytest

KEY = "landlock"


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def org(test_client, bootstrap_admin, invite_user_to_org):
    admin = bootstrap_admin("landlock")
    t, org_id = admin["token"], admin["org_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=t)

    def put(who, value):
        token = t if who == "admin" else member["token"]
        return test_client.put("/api/organization/settings", headers=_h(token, org_id),
                               json={"config": {KEY: {"value": value}}})

    def value():
        return test_client.get("/api/organization/settings", headers=_h(t, org_id)).json()["config"][KEY]["value"]

    return type("Org", (), dict(put=staticmethod(put), value=staticmethod(value)))


@pytest.fixture(autouse=True)
def _host(monkeypatch):
    monkeypatch.delenv("BOW_SANDBOX_REQUIRE_LANDLOCK", raising=False)


@pytest.mark.e2e
def test_admin_sets_landlock(org):
    assert org.value() == "default"
    for value in ("yes", "no", "default", " No "):
        assert org.put("admin", value).status_code == 200
        assert org.value() == value.strip().lower()


@pytest.mark.e2e
@pytest.mark.parametrize("bad", ["off", "", 1, None, True, ["yes"]])
def test_an_unknown_value_is_refused(org, bad):
    assert org.put("admin", "yes").status_code == 200
    assert org.put("admin", bad).status_code in (400, 422)
    assert org.value() == "yes"


@pytest.mark.e2e
@pytest.mark.parametrize("value", ["yes", "no", "default"])
def test_a_member_cannot_change_landlock(org, value):
    before = org.value()
    assert org.put("member", value).status_code == 403
    assert org.value() == before


@pytest.mark.e2e
def test_an_explicit_operator_requirement_cannot_be_turned_off(org, monkeypatch):
    monkeypatch.setenv("BOW_SANDBOX_REQUIRE_LANDLOCK", "1")
    assert org.put("admin", "no").status_code == 400
    assert org.value() == "default"
    for value in ("yes", "default"):
        assert org.put("admin", value).status_code == 200
