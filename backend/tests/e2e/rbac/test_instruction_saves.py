"""Saving an instruction: what a save may contain, and two people saving at once."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.fixtures.http import auth_headers

URL = "/api/instructions"


@pytest.fixture
def org(test_client, bootstrap_admin, invite_user_to_org):
    admin = bootstrap_admin("saves")
    headers = auth_headers(admin["token"], admin["org_id"])

    class Org:
        def call(self, method, path="", actor=headers, **body):
            return test_client.request(method, URL + path, json=body or None, headers=actor)

        def create(self, text="Revenue is net of refunds.", **fields):
            r = self.call("POST", "/global", text=text, **fields)
            assert r.status_code == 200, r.text
            return r.json()

        def builds(self):
            r = test_client.get("/api/builds", params={"limit": 100}, headers=headers)
            assert r.status_code == 200, r.text
            return r.json()["items"]

        def versions(self, iid):
            return sorted(v["version_number"] for v in self.call("GET", f"/{iid}/versions").json()["items"])

    out = Org()
    out.admin, out.headers = admin, headers
    return out


@pytest.fixture
def own_loops(monkeypatch):
    """Requests here run on a loop each. The server has one loop, and one CPU
    limit for it: an asyncio lock cannot wake a waiter on another loop."""
    from contextlib import nullcontext
    monkeypatch.setattr("app.services.instruction_service._HUNK_CPU", nullcontext())


@pytest.mark.per_request_loop
def test_simultaneous_edits_get_different_version_numbers(org, own_loops):
    others = {org.create(f"Rule {n}.")["id"] for n in range(3)}
    iid = org.create()["id"]
    with ThreadPoolExecutor(6) as pool:
        saved = list(pool.map(lambda n: org.call("PUT", f"/{iid}", text=f"Revenue rule, edit {n}."), range(6)))
    assert {r.status_code for r in saved} == {200}, [r.text[:200] for r in saved]
    numbers = org.versions(iid)
    assert numbers == list(range(1, len(numbers) + 1)) and len(numbers) > 2
    # None of the saves took another instruction out of the live set.
    assert org.call("GET", "/counts").json()["not_live"] == 0
    assert others <= {i["id"] for i in org.call("GET", "?limit=100").json()["items"]}
    # The next one continues from there.
    assert org.call("PUT", f"/{iid}", text="Settled.").status_code == 200
    assert org.versions(iid) == numbers + [len(numbers) + 1]


@pytest.mark.per_request_loop
def test_simultaneous_saves_of_different_instructions_all_go_live(org, own_loops):
    """Each save publishes a snapshot of every instruction. One that started
    before another finished must not put the older texts back."""
    ids = [org.create(f"Rule {n}.")["id"] for n in range(6)]

    def save(n):
        return org.call("POST", "/global", text=f"New {n}.") if n % 2 else org.call("PUT", f"/{ids[n // 2]}", text=f"Edited {n}.")

    with ThreadPoolExecutor(6) as pool:
        saved = list(pool.map(save, range(12)))
    assert {r.status_code for r in saved} == {200}, [r.text[:200] for r in saved]
    live = {i["text"] for i in org.call("GET", "?limit=100").json()["items"]}
    assert live >= {f"Edited {n}." for n in range(0, 12, 2)} | {f"New {n}." for n in range(1, 12, 2)}
    assert org.call("GET", "/counts").json()["not_live"] == 0
    builds = [b["build_number"] for b in org.builds()]
    assert len(builds) == len(set(builds)), builds


def test_a_save_over_someone_elses_newer_version_is_refused(org):
    opened = org.create()
    iid, base = opened["id"], opened["current_version_id"]
    first = org.call("PUT", f"/{iid}", text="Theirs.", base_version_id=base)
    assert first.status_code == 200, first.text

    stale = org.call("PUT", f"/{iid}", text="Mine.", base_version_id=base)
    assert (stale.status_code, stale.json()["error_code"]) == (409, "instruction.changed")
    now = org.call("GET", f"/{iid}").json()
    assert (now["text"], len(org.versions(iid))) == ("Theirs.", 2)

    # Saving again from the version now shown works, and so does not naming one.
    assert now["current_version_id"] == first.json()["current_version_id"]
    assert org.call("PUT", f"/{iid}", text="Mine.", base_version_id=now["current_version_id"]).status_code == 200
    assert org.call("PUT", f"/{iid}", text="Mine, again.").status_code == 200


BAD = [("text", ""), ("text", "  \n "), ("status", "banana"), ("load_mode", "banana"), ("kind", "banana")]


@pytest.mark.parametrize("field,value", BAD)
def test_an_invalid_field_is_refused_by_name(org, field, value):
    iid = org.create()["id"]
    before = org.call("GET", f"/{iid}").json()
    for method, path, body in (("POST", "/global", {"text": "Ok."}), ("POST", "", {"text": "Ok."}), ("PUT", f"/{iid}", {})):
        r = org.call(method, path, **{**body, field: value})
        assert r.status_code == 422, (method, path, r.text)
        assert field in r.text
    after = org.call("GET", f"/{iid}").json()
    assert (after["text"], after[field]) == (before["text"], before[field])
    if field in ("status", "load_mode"):
        assert org.call("PUT", "/bulk", ids=[iid], **{field: value}).status_code == 422


@pytest.mark.parametrize("field,value", [
    ("status", "draft"), ("status", "published"), ("status", "archived"),
    ("load_mode", "always"), ("load_mode", "intelligent"), ("load_mode", "disabled")])
def test_every_known_value_is_accepted(org, field, value):
    made = org.create(**{field: value})
    assert made[field] == value
    assert org.call("PUT", f"/{org.create()['id']}", **{field: value}).json()[field] == value
