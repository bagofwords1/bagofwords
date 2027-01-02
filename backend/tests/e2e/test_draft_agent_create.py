"""Creating an agent as a draft, end to end.

Contract:
  * `POST /data_sources` accepts `publish_status`. "draft" creates the agent
    in the draft state in that one call; omitting it keeps the default,
    "published". Any other value is rejected before anything is created.
  * A draft is the builder's working copy: its creator manages it like any
    other agent (it can be renamed, published and deleted), and nobody who
    does not manage it can see it, even when it is marked public.
  * Publishing is an ordinary update: `PUT publish_status="published"`.

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_draft_agent_create.py -v
"""
from __future__ import annotations

import uuid

import pytest

from tests.e2e.test_smart_instructions_planner_prompt import env, llm  # noqa: F401 (shared fixtures)

pytestmark = pytest.mark.e2e


def _uniq(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex[:6]}"


def _member(client, create_user, login_user, env):
    org = env["org_id"]
    email = f"m_{uuid.uuid4().hex[:8]}@example.com"
    r = client.post(f"/api/organizations/{org}/members", headers=env["headers"],
                    json={"organization_id": org, "email": email, "role": "member"})
    assert r.status_code == 200, r.text
    user = create_user(email=email)
    token = login_user(user["email"], user["password"])
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org)}


def _create(client, headers, **extra):
    return client.post("/api/data_sources", json={"name": _uniq("Builder"), **extra}, headers=headers)


def _listed_ids(client, headers):
    r = client.get("/api/data_sources", headers=headers)
    assert r.status_code == 200, r.text
    return {d["id"] for d in r.json()}


@pytest.mark.parametrize("sent, stored", [(None, "published"), ("published", "published"), ("draft", "draft")])
def test_create_stores_the_requested_publish_status(test_client, env, sent, stored):
    extra = {} if sent is None else {"publish_status": sent}
    r = _create(test_client, env["headers"], **extra)
    assert r.status_code == 200, r.text
    assert r.json()["publish_status"] == stored
    detail = test_client.get(f"/api/data_sources/{r.json()['id']}", headers=env["headers"])
    assert detail.json()["publish_status"] == stored


@pytest.mark.parametrize("bad", ["disabled", "archived", "", 5])
def test_create_rejects_any_other_publish_status(test_client, env, bad):
    before = _listed_ids(test_client, env["headers"])
    r = _create(test_client, env["headers"], publish_status=bad)
    assert r.status_code == 422, r.text
    assert _listed_ids(test_client, env["headers"]) == before


def test_a_draft_is_hidden_from_non_managers_until_published(test_client, env, create_user, login_user):
    member = _member(test_client, create_user, login_user, env)
    ds = _create(test_client, env["headers"], publish_status="draft", is_public=True).json()

    assert ds["id"] in _listed_ids(test_client, env["headers"])
    assert ds["id"] not in _listed_ids(test_client, member)

    r = test_client.put(f"/api/data_sources/{ds['id']}", json={"publish_status": "published"}, headers=env["headers"])
    assert r.status_code == 200, r.text
    assert r.json()["publish_status"] == "published"
    assert ds["id"] in _listed_ids(test_client, member)


def test_a_draft_can_be_renamed_and_discarded_by_its_creator(test_client, env):
    ds = _create(test_client, env["headers"], publish_status="draft").json()
    new_name = _uniq("Renamed")
    r = test_client.put(f"/api/data_sources/{ds['id']}", json={"name": new_name}, headers=env["headers"])
    assert r.status_code == 200, r.text
    assert r.json()["name"] == new_name
    assert r.json()["publish_status"] == "draft"

    r = test_client.delete(f"/api/data_sources/{ds['id']}", headers=env["headers"])
    assert r.status_code == 200, r.text
    assert ds["id"] not in _listed_ids(test_client, env["headers"])


def test_the_list_says_who_owns_each_agent(test_client, env):
    """A client tells a person's own agents apart by `owner_user_id` (the
    builder uses it to know when someone has created their first agent)."""
    ds = _create(test_client, env["headers"]).json()
    r = test_client.get("/api/data_sources", headers=env["headers"])
    assert r.status_code == 200, r.text
    mine = next(d for d in r.json() if d["id"] == ds["id"])
    assert mine["owner_user_id"] == ds["owner_user_id"]
    assert mine["owner_user_id"]
