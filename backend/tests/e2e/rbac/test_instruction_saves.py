"""Saving an instruction: what a save may contain, and two people saving at once."""
import asyncio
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


@pytest.mark.per_request_loop
def test_of_simultaneous_saves_from_the_same_version_one_wins(org, own_loops):
    opened = org.create()
    iid, base = opened["id"], opened["current_version_id"]
    with ThreadPoolExecutor(5) as pool:
        saved = list(pool.map(
            lambda n: org.call("PUT", f"/{iid}", text=f"Edit {n}.", base_version_id=base), range(5)))
    assert sorted(r.status_code for r in saved) == [200, 409, 409, 409, 409], [r.text[:200] for r in saved]
    winner = next(n for n, r in enumerate(saved) if r.status_code == 200)
    assert org.call("GET", f"/{iid}").json()["text"] == f"Edit {winner}."


@pytest.fixture
def busy_store(monkeypatch):
    """Make the next ``n`` publications fail the way a lock timeout does."""
    from sqlalchemy.exc import OperationalError

    from app.services.build_service import BuildService
    real, left = BuildService._claim_main, {"n": 0}

    async def claim(self, *args, **kwargs):
        if left["n"]:
            left["n"] -= 1
            raise OperationalError("UPDATE instruction_builds", {}, Exception("lock timeout"))
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(BuildService, "_claim_main", claim)
    return lambda n: left.update(n=n)


def test_a_save_that_loses_its_turn_once_is_published_all_the_same(org, busy_store):
    opened = org.create()
    busy_store(1)
    r = org.call("PUT", f"/{opened['id']}", text="Edited.", base_version_id=opened["current_version_id"])
    assert r.status_code == 200, r.text
    assert org.call("GET", "/counts").json()["not_live"] == 0
    assert "Edited." in {i["text"] for i in org.call("GET", "?limit=100").json()["items"]}


@pytest.fixture
def agents(org, sqlite_data_source):
    return [sqlite_data_source(name=f"Agent {n}", user_token=org.admin["token"], org_id=org.admin["org_id"])["id"]
            for n in range(2)]


def _shown(org, iid):
    shown = org.call("GET", f"/{iid}").json()
    shown["data_sources"] = sorted(d["id"] for d in shown["data_sources"])
    shown["labels"] = sorted(label["id"] for label in shown["labels"])
    return {k: v for k, v in shown.items() if k != "updated_at"}


def test_a_save_that_could_not_be_published_can_simply_be_repeated(org, agents, busy_store, test_client):
    labels = [test_client.post(f"{URL}/labels", json={"name": n}, headers=org.headers).json()["id"] for n in "ab"]
    made = org.create(title="Revenue", label_ids=labels[:1], data_source_ids=agents[:1], applicable_modes=["chat"])
    opened = _shown(org, made["id"])
    assert (opened["labels"], opened["data_sources"]) == (labels[:1], agents[:1])
    builds = {b["id"] for b in org.builds()}
    edit = {"text": "Edited.", "title": "Net revenue", "kind": "skill", "category": "dashboard",
            "label_ids": labels[1:], "data_source_ids": agents[1:], "applicable_modes": None,
            "base_version_id": opened["current_version_id"]}
    busy_store(2)
    failed = org.call("PUT", f"/{opened['id']}", **edit)
    assert (failed.status_code, failed.json()["error_code"]) == (503, "instruction.store_busy")
    assert {b["id"] for b in org.builds()} == builds  # nothing half-published is left
    assert _shown(org, opened["id"]) == opened  # readers see what is live, not the refused edit
    # The same save, from the version the editor still shows: no false conflict.
    again = org.call("PUT", f"/{opened['id']}", **edit)
    assert again.status_code == 200, again.text
    assert org.call("GET", "/counts").json()["not_live"] == 0
    now = _shown(org, opened["id"])
    assert now["current_version_id"] != opened["current_version_id"]
    assert (now["text"], now["title"], now["kind"], now["labels"], now["data_sources"]) == (
        "Edited.", "Net revenue", "skill", labels[1:], agents[1:])


@pytest.mark.per_request_loop
@pytest.mark.parametrize("other", [{"text": "Newer."}, {"title": "Newer"}])
def test_a_save_that_could_not_be_published_reaches_nobody(org, own_loops, monkeypatch, other):
    """Not a reader while it is failing, and not a save made meanwhile, which
    may leave the refused field alone."""
    from app.routes.instruction import instruction_service
    opened = org.create(title="Revenue")
    iid, real, loops, seen = opened["id"], instruction_service._auto_finalize_build, [], []

    with ThreadPoolExecutor(1) as pool:
        async def finalize(db, build, *args, **kwargs):
            loop = asyncio.get_running_loop()
            if not loops:  # the first save: a second one starts now
                loops.append(loop)
                seen.append(pool.submit(org.call, "PUT", f"/{iid}", **other))
                await asyncio.sleep(1)
                seen.append((await asyncio.to_thread(org.call, "GET", f"/{iid}")).json()["text"])
            if loop is not loops[0]:
                return await real(db, build, *args, **kwargs)
            await db.rollback()
            return False

        monkeypatch.setattr(instruction_service, "_auto_finalize_build", finalize)
        refused = org.call("PUT", f"/{iid}", text="Refused.")
        saved = seen[0].result()
    assert (refused.status_code, saved.status_code) == (503, 200), (refused.text, saved.text)
    assert "Refused." not in seen
    now = org.call("GET", f"/{iid}").json()
    assert (now["text"], now["title"]) == (other.get("text", opened["text"]), other.get("title", "Revenue"))
    assert org.call("GET", "/counts").json()["not_live"] == 0


def test_turning_an_instruction_into_a_skill_is_a_version_like_any_other_change(org):
    opened = org.create(load_mode="intelligent")
    iid, base = opened["id"], opened["current_version_id"]
    skill = org.call("PUT", f"/{iid}", kind="skill", base_version_id=base)
    assert skill.status_code == 200, skill.text
    assert skill.json()["current_version_id"] != base
    stale = org.call("PUT", f"/{iid}", text="Mine.", kind="instruction", base_version_id=base)
    assert (stale.status_code, stale.json()["error_code"]) == (409, "instruction.changed")
    now = org.call("GET", f"/{iid}").json()
    assert (now["kind"], now["text"]) == ("skill", opened["text"])
    # Saving what is stored adds no version; going back to the first one undoes the change.
    assert org.call("PUT", f"/{iid}", kind="skill").json()["current_version_id"] == now["current_version_id"]
    assert org.call("POST", f"/{iid}/versions/{base}/revert").status_code == 200
    assert org.call("GET", f"/{iid}").json()["kind"] == "instruction"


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


def test_a_row_stored_with_an_old_value_can_still_be_edited(org):
    """The editor sends the whole row back."""
    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.instruction import Instruction
    iid, old = org.create()["id"], {"load_mode": "auto", "status": "suggested"}

    async def store():
        async with async_session_maker() as db:
            await db.execute(update(Instruction).where(Instruction.id == iid).values(**old))
            await db.commit()

    asyncio.run(store())
    saved = org.call("PUT", f"/{iid}", text="New text.", kind="instruction", **old)
    assert saved.status_code == 200, saved.text
    assert (saved.json()["text"], saved.json()["load_mode"]) == ("New text.", "auto")
    assert org.call("PUT", f"/{iid}", text="Newer.", load_mode="banana").status_code == 422
    assert org.call("PUT", f"/{iid}", load_mode="always").json()["load_mode"] == "always"


@pytest.mark.parametrize("field,value", [
    ("status", "draft"), ("status", "published"), ("status", "archived"),
    ("load_mode", "always"), ("load_mode", "intelligent"), ("load_mode", "disabled")])
def test_every_known_value_is_accepted(org, field, value):
    made = org.create(**{field: value})
    assert made[field] == value
    assert org.call("PUT", f"/{org.create()['id']}", **{field: value}).json()[field] == value
