"""Workspace loss, snapshot corruption and authorization gaps found in review.
Each test is one finding: the scenario the reviewer described, and what must
happen instead."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta

import pytest

from app.models.sandbox import Sandbox, SandboxCompute
from app.services.sandbox import computes as compute_service
from app.services.sandbox import errors, jobs, snapshots
from app.services.sandbox.drivers.base import SandboxHandle
from app.services.sandbox.errors import SandboxError
from app.services.sandbox.runtime_client import SandboxRuntimeClient
from app.services.sandbox.service import RunRequest
from app.services.sandbox.testing.sandboxd_stub import get_stub_host

from .conftest import run

pytestmark = pytest.mark.e2e

BASE = "/api/sandbox/sandboxes"
COMPUTES = "/api/sandbox/computes"


def code(source, env=None):
    return RunRequest(language="bash", code=source, environment=env)


@pytest.fixture
def world(sandbox_world, enterprise_license, tmp_path, monkeypatch):
    monkeypatch.setattr(snapshots, "_root", lambda: str(tmp_path / "sandbox_snapshots"))
    sandbox_world.configure(max_running_per_user=20)
    sandbox_world.add_compute("one")
    sandbox_world.add_environment("Default", is_default=True)
    return sandbox_world


@pytest.fixture
def admin(world):
    return world.cast["admin"]["headers"]


@pytest.fixture
def report(world, create_report):
    def _new():
        return create_report(title=f"Report {uuid.uuid4().hex[:6]}",
                             user_token=world.cast["admin"]["token"], org_id=world.org_id)
    return _new


def _row(world, sandbox_id):
    return world.rows(Sandbox, Sandbox.id == sandbox_id)[0]


# ── a sandbox that runs but cannot be reached keeps its workspace ────────


def test_a_running_sandbox_that_cannot_be_reached_is_not_recreated(world, report, monkeypatch):
    """A router outage with the server still reachable: the container is
    running, its health endpoint is not. Recreating would delete the workspace."""
    rep = report()
    first = world.run_code(rep, world.admin_id, code("echo precious > /workspace/note.txt"))
    stub_id = _row(world, first.sandbox_id).driver_ref["stub_id"]

    async def no_answer(self):
        return False
    with monkeypatch.context() as outage:
        outage.setattr(SandboxRuntimeClient, "health", no_answer)
        with pytest.raises(SandboxError) as refused:
            world.run_code(rep, world.admin_id, code("cat /workspace/note.txt"))
        assert refused.value.code == errors.UNAVAILABLE and refused.value.status == 503
        assert "Nothing in it was changed" in refused.value.message

        row = _row(world, first.sandbox_id)
        assert row.state == "ready" and row.deleted_at is None, "left exactly as it was"
        assert get_stub_host().get(stub_id) is not None, "its container was not removed"

        # The health job sees the same thing and does not write it off either.
        counts = run(jobs.compute_health_tick())
        assert counts["sandboxes_unreachable"] == 1 and counts["sandboxes_failed"] == 0
        assert _row(world, first.sandbox_id).state == "ready"

    # The outage ends: the same sandbox, with its file.
    again = world.run_code(rep, world.admin_id, code("cat /workspace/note.txt"))
    assert (again.sandbox_id, again.recreated, again.stdout) == (first.sandbox_id, False, "precious\n")


def test_a_sandbox_that_is_really_gone_is_still_recreated(world, report):
    rep = report()
    first = world.run_code(rep, world.admin_id, code("echo x"))
    get_stub_host().remove_sandbox(_row(world, first.sandbox_id).driver_ref["stub_id"])
    again = world.run_code(rep, world.admin_id, code("echo y"))
    assert again.recreated is True and again.sandbox_id != first.sandbox_id


# ── snapshots: one export per temporary file, one snapshot at a time ─────


class _SlowExporter:
    """Stands in for a driver: writes ``payload`` in two halves with a pause
    between them, so two exports overlap."""

    def __init__(self):
        self.started = asyncio.Event()

    async def export_workspace(self, handle, write, *, max_bytes):
        payload = handle.ref["payload"]
        half = len(payload) // 2
        await write(payload[:half])
        self.started.set()
        await asyncio.sleep(0.2)
        await write(payload[half:])
        return len(payload)


def test_two_overlapping_exports_of_one_sandbox_do_not_mix_their_bytes(world):
    async def overlap():
        driver = _SlowExporter()
        one = SandboxHandle(sandbox_id="sbx-overlap", ref={"payload": b"AAAAAAAA"})
        two = SandboxHandle(sandbox_id="sbx-overlap", ref={"payload": b"BBBBBBBBBBBB"})
        first = asyncio.create_task(snapshots.take(driver, one, max_bytes=1024))
        await driver.started.wait()
        second = asyncio.create_task(snapshots.take(driver, two, max_bytes=1024))
        return await asyncio.gather(first, second)

    taken = run(overlap())
    assert [t["bytes"] for t in taken] == [8, 12], "both finished; neither failed on the other's file"
    path = taken[1]["path"]
    with open(path, "rb") as stored:
        assert stored.read() in (b"AAAAAAAA", b"BBBBBBBBBBBB"), "one whole export, never a mix"
    assert [name for name in os.listdir(os.path.dirname(path)) if name.endswith(".partial")] == []


def test_a_second_snapshot_request_waits_its_turn_instead_of_overlapping(world, report, test_client, admin, monkeypatch):
    rep = report()
    sandbox_id = world.run_code(rep, world.admin_id, code("echo data > /workspace/f.txt")).sandbox_id
    seen = {}
    real_take = snapshots.take

    async def take_while_another_request_arrives(driver, handle, *, max_bytes):
        # The sandbox is claimed for the copy: a second request is turned away,
        # and so is a run, rather than exporting the same workspace again.
        async with world.session() as other:
            row = await other.get(Sandbox, sandbox_id)
            seen["state"] = row.state
            with pytest.raises(SandboxError) as busy:
                await world.service.snapshot_at_rest(other, row, world.admin_id)
            seen["second"] = busy.value.code
        return await real_take(driver, handle, max_bytes=max_bytes)
    monkeypatch.setattr(snapshots, "take", take_while_another_request_arrives)

    done = test_client.post(f"{BASE}/{sandbox_id}/snapshot", headers=admin)
    assert done.status_code == 200, done.text
    assert seen == {"state": "busy", "second": errors.BUSY}
    row = _row(world, sandbox_id)
    assert row.state == "ready" and row.snapshot and row.snapshot["bytes"] > 0, "given back as it was, with its snapshot"


def test_a_snapshot_request_that_fails_gives_the_sandbox_back(world, report, test_client, admin, monkeypatch):
    sandbox_id = world.run_code(report(), world.admin_id, code("echo x")).sandbox_id

    async def disk_full(driver, handle, *, max_bytes):
        raise OSError("No space left on device")
    monkeypatch.setattr(snapshots, "take", disk_full)
    assert test_client.post(f"{BASE}/{sandbox_id}/snapshot", headers=admin).status_code == 503
    assert _row(world, sandbox_id).state == "ready"


# ── delete: only the sandbox the person was asked about ──────────────────


def test_a_confirmed_delete_does_not_delete_a_replacement(world, report):
    rep = report()
    ref = world.report_ref(rep)
    asked_about = world.run_code(rep, world.admin_id, code("echo old")).sandbox_id
    # While the question is open the sandbox is lost and the report gets a new one.
    get_stub_host().remove_sandbox(_row(world, asked_about).driver_ref["stub_id"])
    replacement = world.run_code(rep, world.admin_id, code("echo new")).sandbox_id
    assert replacement != asked_about

    deleted = world.call(lambda db: world.service.delete_confirmed(db, ref, world.admin_id, asked_about))
    assert deleted is False, "the one they were asked about is already gone"
    assert _row(world, replacement).state == "ready", "the replacement is untouched"


def test_a_confirmed_delete_does_not_take_the_container_from_a_run_that_started_meanwhile(world, report):
    rep = report()
    ref = world.report_ref(rep)
    sandbox_id = world.run_code(rep, world.admin_id, code("echo x")).sandbox_id
    stub_id = _row(world, sandbox_id).driver_ref["stub_id"]

    async def a_run_started(db):
        row = await db.get(Sandbox, sandbox_id)
        row.state = "busy"
        await db.commit()
    world.call(a_run_started)

    with pytest.raises(SandboxError) as busy:
        world.call(lambda db: world.service.delete_confirmed(db, ref, world.admin_id, sandbox_id))
    assert busy.value.code == errors.BUSY
    assert _row(world, sandbox_id).state == "busy" and get_stub_host().get(stub_id) is not None


def test_a_confirmed_delete_checks_the_grant_again(world, report, monkeypatch):
    rep = report()
    ref = world.report_ref(rep)
    sandbox_id = world.run_code(rep, world.admin_id, code("echo x")).sandbox_id

    async def revoked(db, organization_id, user_id, environment_id):
        raise SandboxError(errors.ENVIRONMENT_NOT_ALLOWED, "no longer allowed", status=403)
    monkeypatch.setattr(world.service.access, "require_environment", revoked)
    with pytest.raises(SandboxError) as refused:
        world.call(lambda db: world.service.delete_confirmed(db, ref, world.admin_id, sandbox_id))
    assert refused.value.code == errors.ENVIRONMENT_NOT_ALLOWED
    assert _row(world, sandbox_id).state == "ready", "nothing was claimed or deleted"


def test_a_confirmed_delete_deletes_the_sandbox_it_was_asked_about(world, report):
    rep = report()
    sandbox_id = world.run_code(rep, world.admin_id, code("echo x")).sandbox_id
    stub_id = _row(world, sandbox_id).driver_ref["stub_id"]
    assert world.call(lambda db: world.service.delete_confirmed(db, world.report_ref(rep), world.admin_id, sandbox_id)) is True
    assert _row(world, sandbox_id).state == "deleted" and get_stub_host().get(stub_id) is None


# ── two collaborators create at the same moment ──────────────────────────


def test_the_loser_of_a_concurrent_create_is_checked_against_the_winners_environment(world, report, monkeypatch):
    rep = report()
    ref = world.report_ref(rep)
    winner = world.run_code(rep, world.admin_id, code("echo winner")).sandbox_id
    winner_env = _row(world, winner).environment_id

    # The other collaborator's create read "no sandbox yet" before the winner was recorded.
    real_lookup = world.service.get_for_report
    calls = {"n": 0}

    async def raced(db, report_id):
        calls["n"] += 1
        return None if calls["n"] == 1 else await real_lookup(db, report_id)
    monkeypatch.setattr(world.service, "get_for_report", raced)

    checked = []

    async def not_granted(db, organization_id, user_id, environment_id):
        checked.append(environment_id)
        raise SandboxError(errors.ENVIRONMENT_NOT_ALLOWED, "not yours", status=403)
    monkeypatch.setattr(world.service.access, "require_environment", not_granted)

    with pytest.raises(SandboxError) as refused:
        world.call(lambda db: world.service.ensure(db, ref, world.admin_id))
    assert refused.value.code == errors.ENVIRONMENT_NOT_ALLOWED
    assert checked == [winner_env], "the winner's environment, not the one this caller picked"


# ── compute repair and recovery ──────────────────────────────────────────


def _create(test_client, admin, **fields):
    return test_client.post(COMPUTES, json={"name": f"c-{uuid.uuid4().hex[:6]}", "type": "fake", **fields}, headers=admin).json()


def _ready(test_client, admin, **fields):
    compute = _create(test_client, admin, **fields)
    done = test_client.post(f"{COMPUTES}/{compute['id']}/bootstrap", json={"wait": True}, headers=admin)
    assert done.json()["bootstrap_status"] == "ready", done.text
    return done.json()


def test_test_recovers_a_repair_whose_worker_died(world, test_client, admin):
    """Test stores the time of its check on the compute. That must not make an
    abandoned bootstrap look alive, or Test could never take it over."""
    compute = _ready(test_client, admin)

    async def abandoned(db):
        row = await db.get(SandboxCompute, compute["id"])
        row.bootstrap_status = "running"
        row.bootstrap_progress_at = datetime.utcnow() - timedelta(hours=1)
        await db.commit()
    world.call(abandoned)

    tested = test_client.post(f"{COMPUTES}/{compute['id']}/test", json={"wait": True}, headers=admin).json()
    assert tested["repair_started"] is True and tested["compute"]["bootstrap_status"] == "ready"


def test_test_says_so_when_it_started_nothing_because_a_bootstrap_is_running(world, test_client, admin):
    compute = _ready(test_client, admin)

    async def someone_is_working(db):
        row = await db.get(SandboxCompute, compute["id"])
        row.bootstrap_status = "running"
        row.bootstrap_progress_at = datetime.utcnow()
        await db.commit()
    world.call(someone_is_working)

    tested = test_client.post(f"{COMPUTES}/{compute['id']}/test", json={"wait": True}, headers=admin).json()
    assert tested["repair_started"] is False, "nothing was started by this call"
    assert tested["compute"]["bootstrap_status"] == "running", "and the answer shows the one that is running"


def test_progress_of_a_bootstrap_is_what_keeps_its_claim_not_edits_to_the_compute(world, test_client, admin):
    compute = _create(test_client, admin)

    async def claims(db):
        row = await db.get(SandboxCompute, compute["id"])
        first = await compute_service.claim_bootstrap(db, row, stale_seconds=1800)
        row.bootstrap_progress_at = datetime.utcnow() - timedelta(hours=1)  # the worker died an hour ago
        row.updated_at = datetime.utcnow()                                   # ... and something else touched the row
        await db.commit()
        return first, await compute_service.claim_bootstrap(db, row, stale_seconds=1800)
    assert world.call(claims) == (True, True)


def test_pointing_a_compute_at_another_server_forgets_that_it_was_bootstrapped(world, test_client, admin):
    from app.services.sandbox.drivers.base import ComputeHealth

    compute = test_client.post(COMPUTES, json={"name": "sbx-linux", "type": "docker-ssh", "config": {
        "address": "old.example.com", "ssh_user": "ubuntu"}}, headers=admin).json()

    async def as_if_bootstrapped(db):
        row = await db.get(SandboxCompute, compute["id"])
        row.bootstrap_status, row.bootstrapped_at, row.status = "ready", datetime.utcnow(), "healthy"
        await db.commit()
    world.call(as_if_bootstrapped)
    reachable = ComputeHealth(reachable=True, checks=[{"key": "host_key", "status": "ok"}, {"key": "ssh", "status": "ok"}])
    assert compute_service.repair_wanted(world.rows(SandboxCompute, SandboxCompute.id == compute["id"])[0], reachable) is True

    moved = test_client.put(f"{COMPUTES}/{compute['id']}", json={"config": {
        "address": "new.example.com", "ssh_user": "ubuntu"}}, headers=admin).json()
    assert moved["bootstrap_status"] == "none" and moved["bootstrapped_at"] is None
    row = world.rows(SandboxCompute, SandboxCompute.id == compute["id"])[0]
    assert compute_service.repair_wanted(row, reachable) is False, \
        "once its host key is trusted, Test is a connection check, not a bootstrap of a server nobody prepared"
