"""Instruction reads must survive — and the database must reject — a second
build flagged is_main for the same organization.

Only one InstructionBuild per org may carry is_main=True: it is the live
instruction set every read resolves against. When a second one appeared (two
promotions racing inside one org), every reader's `scalar_one_or_none()` raised
MultipleResultsFound and the whole instruction surface 500'd — the UI showed
"Failed to load instructions" and the agent lost its instruction context.
"""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.models.instruction_build import InstructionBuild

MAIN_BUILD_INDEX = "uq_instruction_builds_one_main_per_org"


def _run(coro_fn):
    """Run a coroutine against a fresh session on the test database."""
    from app.settings.database import create_async_session_factory

    async def _wrapped():
        factory = create_async_session_factory()
        async with factory() as db:
            return await coro_fn(db)

    return asyncio.run(_wrapped())


async def _insert_main_build(db, org_id, *, build_number, deleted_at=None):
    build = InstructionBuild(
        build_number=build_number,
        status="published",
        source="user",
        is_main=True,
        organization_id=org_id,
        total_instructions=0,
        deleted_at=deleted_at,
    )
    db.add(build)
    await db.commit()
    return str(build.id)


async def _next_build_number(db, org_id):
    current = (await db.execute(
        select(func.max(InstructionBuild.build_number))
        .where(InstructionBuild.organization_id == org_id)
    )).scalar()
    return (current or 0) + 1


async def _live_main_ids(db, org_id):
    rows = (await db.execute(
        select(InstructionBuild.id).where(
            InstructionBuild.organization_id == org_id,
            InstructionBuild.is_main == True,  # noqa: E712
            InstructionBuild.deleted_at == None,  # noqa: E711
        )
    )).scalars().all()
    return [str(r) for r in rows]


@pytest.fixture
def agent_with_instructions(create_user, login_user, whoami, create_data_source, create_instruction):
    """An org with one agent and a few published instructions on it."""
    def _make(n=3):
        user = create_user()
        token = login_user(user["email"], user["password"])
        org_id = str(whoami(token)["organizations"][0]["id"])
        ds = create_data_source(
            name=f"agent-{uuid.uuid4().hex[:6]}", type="sqlite",
            config={"database": ":memory:"}, credentials={},
            user_token=token, org_id=org_id,
        )
        made = [
            create_instruction(
                text=f"prefer the _{i}_staging table when reconciling ledgers",
                user_token=token, org_id=org_id, status="published",
                data_source_ids=[ds["id"]],
            )
            for i in range(n)
        ]
        return {
            "instruction_ids": [str(i["id"]) for i in made],
            "org_id": org_id,
            "ds_id": ds["id"],
            "count": n,
            "headers": {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id},
        }

    return _make


@pytest.mark.e2e
def test_database_rejects_a_second_live_main_build(agent_with_instructions):
    ctx = agent_with_instructions(2)
    org_id = ctx["org_id"]

    async def _attempt(db):
        from sqlalchemy.exc import IntegrityError

        assert len(await _live_main_ids(db, org_id)) == 1
        bn = await _next_build_number(db, org_id)
        try:
            await _insert_main_build(db, org_id, build_number=bn)
        except IntegrityError:
            await db.rollback()
            return True
        return False

    assert _run(_attempt) is True, "a second live main build was accepted"
    assert len(_run(lambda db: _live_main_ids(db, org_id))) == 1


@pytest.mark.e2e
def test_a_soft_deleted_main_build_does_not_block_or_win(agent_with_instructions):
    """Readers only consider live builds, so a soft-deleted former main must
    neither be resolved as main nor occupy the org's one main slot."""
    from app.core.main_build import resolve_main_build, resolve_main_build_id

    ctx = agent_with_instructions(2)
    org_id = ctx["org_id"]

    async def _check(db):
        live_before = await _live_main_ids(db, org_id)
        # A higher-numbered but soft-deleted main: allowed to exist, must lose.
        bn = await _next_build_number(db, org_id)
        stale = await _insert_main_build(
            db, org_id, build_number=bn + 10, deleted_at=datetime.utcnow(),
        )
        return live_before, stale, await resolve_main_build_id(db, org_id), \
            str((await resolve_main_build(db, org_id)).id)

    live_before, stale, resolved_id, resolved_obj_id = _run(_check)
    assert resolved_id == live_before[0]
    assert resolved_id != stale
    assert resolved_obj_id == resolved_id


@pytest.mark.e2e
@pytest.mark.parametrize("limit", [50, 200])
def test_instruction_reads_survive_a_preexisting_duplicate_main_build(
    test_client, agent_with_instructions, limit
):
    """An org corrupted before the uniqueness constraint existed (exactly what a
    promotion race produced) must still be readable: the list, the counts and
    the resolver all pick one main instead of raising."""
    from app.core.main_build import resolve_main_build_id

    ctx = agent_with_instructions(4)
    org_id = ctx["org_id"]

    async def _corrupt(db):
        # Drop the constraint to recreate the legacy state, then re-add it after
        # the assertions so the rest of the session sees a healthy schema.
        await db.execute(text(f"DROP INDEX {MAIN_BUILD_INDEX}"))
        await db.commit()
        original = (await _live_main_ids(db, org_id))[0]
        bn = await _next_build_number(db, org_id)
        # Newest build_number wins, so make the intruder the LOWER one: the
        # resolver must still return the original, not merely "some row".
        intruder = await _insert_main_build(db, org_id, build_number=bn)
        await db.execute(
            InstructionBuild.__table__.update()
            .where(InstructionBuild.id == intruder)
            .values(build_number=1, created_at=datetime.utcnow() - timedelta(days=30))
        )
        await db.commit()
        assert len(await _live_main_ids(db, org_id)) == 2
        return original, intruder, await resolve_main_build_id(db, org_id)

    original, intruder, resolved = _run(_corrupt)
    assert resolved == original, "resolver must pick the newest main deterministically"
    assert resolved != intruder

    listing = test_client.get(
        "/api/instructions",
        params={"data_source_ids": ctx["ds_id"], "include_global": "true",
                "limit": limit, "include_own": "true", "include_drafts": "true"},
        headers=ctx["headers"],
    )
    assert listing.status_code == 200, listing.text[:500]
    assert listing.json()["total"] == ctx["count"]

    counts = test_client.get("/api/instructions/counts", headers=ctx["headers"])
    assert counts.status_code == 200, counts.text[:500]


def test_a_build_promoted_after_another_keeps_both_changes(agent_with_instructions):
    """Two builds fork from the same main. Promoting the second must not undo
    the first: each keeps what it changed, added or removed, and takes the rest
    from the main it replaces."""
    ctx = agent_with_instructions(5)
    org_id, (edited, edited_by_both, removed, removed_first, untouched) = ctx["org_id"], ctx["instruction_ids"]

    async def scenario(db):
        from app.models.build_content import BuildContent
        from app.models.instruction_version import InstructionVersion
        from app.services.build_service import BuildService
        from app.services.instruction_version_service import InstructionVersionService

        bs, vs = BuildService(), InstructionVersionService()

        async def version(iid, text):
            return str((await vs.create_version_from_data(db, iid, text=text)).id)

        async def publish(build):
            await bs.submit_build(db, build.id)
            await bs.approve_build(db, build.id)
            await bs.promote_build(db, build.id)

        first, second = [await bs.create_build(db, org_id) for _ in range(2)]
        await bs.add_to_build(db, str(first.id), edited, await version(edited, "first"))
        await bs.add_to_build(db, str(first.id), edited_by_both, await version(edited_by_both, "first"))
        await bs.remove_from_build(db, str(first.id), removed_first)
        await bs.add_to_build(db, str(second.id), edited_by_both, await version(edited_by_both, "second"))
        await bs.remove_from_build(db, str(second.id), removed)
        await publish(first)
        await publish(second)
        (main_id,) = await _live_main_ids(db, org_id)
        assert main_id == str(second.id)
        rows = (await db.execute(
            select(BuildContent.instruction_id, InstructionVersion.text)
            .join(InstructionVersion, InstructionVersion.id == BuildContent.instruction_version_id)
            .where(BuildContent.build_id == main_id)
        )).all()
        total = (await db.execute(select(InstructionBuild.total_instructions)
                                  .where(InstructionBuild.id == main_id))).scalar()
        return {str(i): t for i, t in rows}, total

    live, total = _run(scenario)
    assert set(live) == {edited, edited_by_both, untouched}
    assert (live[edited], live[edited_by_both]) == ("first", "second")
    assert total == 3


def _new_org(create_user, login_user, whoami):
    user = create_user()
    return str(whoami(login_user(user["email"], user["password"]))["organizations"][0]["id"])


@pytest.mark.e2e
def test_the_first_two_builds_of_an_organization_both_count(create_user, login_user, whoami):
    """Made before there was a main build, so neither was forked from one."""
    org_id = _new_org(create_user, login_user, whoami)

    async def scenario(db):
        from app.models.build_content import BuildContent
        from app.models.instruction import Instruction
        from app.services.build_service import BuildService
        from app.services.instruction_version_service import InstructionVersionService

        bs, builds, made = BuildService(), [], []
        for _ in range(2):
            builds.append(str((await bs.create_build(db, org_id)).id))
        for n, build_id in enumerate(builds):
            instruction = Instruction(text=f"Rule {n}", status="published", organization_id=org_id)
            db.add(instruction)
            await db.commit()
            made.append(str(instruction.id))
            version = await InstructionVersionService().create_version_from_data(db, made[-1], text=f"Rule {n}")
            await bs.add_to_build(db, build_id, made[-1], str(version.id))
            await db.commit()
        for build_id in builds:
            await bs.submit_build(db, build_id)
            await bs.approve_build(db, build_id)
            await bs.promote_build(db, build_id)
        (main_id,) = await _live_main_ids(db, org_id)
        return set(made), set((await db.execute(
            select(BuildContent.instruction_id).where(BuildContent.build_id == main_id))).scalars())

    made, live = _run(scenario)
    assert made <= {str(i) for i in live}


@pytest.mark.e2e
def test_a_git_sync_in_progress_does_not_hold_up_a_save(create_user, login_user, whoami):
    """The sync writes everything in one transaction, which can take minutes."""
    from app.settings.database import create_async_session_factory
    org_id = _new_org(create_user, login_user, whoami)

    async def scenario(db):
        from app.services.build_service import BuildService
        if db.bind.dialect.name != "postgresql":
            pytest.skip("SQLite has one writer at a time")
        async with db.bind.begin() as connection:
            async with create_async_session_factory()(
                    bind=connection, join_transaction_mode="rollback_only") as sync:
                builds = [await BuildService().create_build(sync, org_id, source="git")]
                for _ in range(2):
                    async with create_async_session_factory()() as save:
                        builds.append(await asyncio.wait_for(
                            BuildService().create_build(save, org_id, source="user"), 10))
        async with create_async_session_factory()() as later:
            builds.append(await BuildService().create_build(later, org_id, source="user"))
        numbers = [b.build_number for b in builds]
        assert numbers == list(range(numbers[0], numbers[0] + 4))

    _run(scenario)
