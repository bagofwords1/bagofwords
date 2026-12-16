"""`llm_preview_max_cell_chars`: an organization setting, managed like the others.

- Every organization starts at 10,000 characters per cell.
- An org admin (manage_settings) changes it through PUT /organization/settings,
  and the saved value is what the agent's tools resolve.
- A stored value outside 100-48,000 is kept as typed but resolved to the
  nearest bound, so it can neither hide the data nor exceed the observation
  budget.
- A member cannot change it.
"""
import uuid

import pytest

from app.ai.data_preview import resolve_preview_cell_chars
from app.models.organization_settings import OrganizationSettings

KEY = "llm_preview_max_cell_chars"


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def org(test_client, create_user, login_user, whoami):
    admin = create_user()
    t = login_user(admin["email"], admin["password"])
    org_id = whoami(t)["organizations"][0]["id"]

    # A plain member of the same organization (no manage_settings).
    email = f"mem_{uuid.uuid4().hex[:8]}@test.com"
    r = test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": email, "role": "member"},
        headers=_h(t, org_id),
    )
    assert r.status_code == 200, r.text
    create_user(email=email, password="test123")
    member_token = login_user(email, "test123")

    def put(who, value):
        token = t if who == "admin" else member_token
        return test_client.put(
            "/api/organization/settings",
            json={"config": {KEY: {"value": value}}},
            headers=_h(token, org_id),
        )

    def put_bare(value):
        # The bare form: the key's value is sent without a {"value": ...} wrapper.
        return test_client.put("/api/organization/settings", json={"config": {KEY: value}},
                               headers=_h(t, org_id))

    def config():
        r = test_client.get("/api/organization/settings", headers=_h(t, org_id))
        assert r.status_code == 200, r.text
        return r.json()["config"]

    return type("Org", (), dict(put=staticmethod(put), put_bare=staticmethod(put_bare), config=staticmethod(config)))


def _resolved(config) -> int:
    return resolve_preview_cell_chars(OrganizationSettings(config=config))


@pytest.mark.e2e
def test_a_new_organization_starts_at_ten_thousand(org):
    config = org.config()
    assert config[KEY]["value"] == 10_000
    assert config[KEY]["editable"] is True
    assert _resolved(config) == 10_000


@pytest.mark.e2e
@pytest.mark.parametrize("value", [100, 2_500, 20_000, 48_000])
def test_admin_changes_it_and_the_tools_read_the_saved_value(org, value):
    assert org.put("admin", value).status_code == 200
    config = org.config()
    assert config[KEY]["value"] == value
    assert _resolved(config) == value


@pytest.mark.e2e
@pytest.mark.parametrize("value", [99, 0, 48_001, 1_000_000, "abc", 2_500.5, True])
def test_invalid_value_is_refused_and_the_saved_one_stays(org, value):
    assert org.put("admin", 20_000).status_code == 200
    assert org.put("admin", value).status_code == 400
    config = org.config()
    assert config[KEY]["value"] == 20_000
    assert _resolved(config) == 20_000


@pytest.mark.e2e
def test_a_member_cannot_change_it(org):
    assert org.put("admin", 20_000).status_code == 200
    assert org.put("member", 1_000).status_code == 403
    assert org.config()[KEY]["value"] == 20_000


@pytest.mark.e2e
@pytest.mark.parametrize("value", [5, 1_000_000, "abc"])
def test_bare_invalid_value_is_refused_too(org, value):
    assert org.put("admin", 20_000).status_code == 200
    assert org.put_bare(value).status_code == 400
    assert org.config()[KEY]["value"] == 20_000
