"""Regression: context builders must not collide on the hub's shared session.

Production failure class (reproduced against Postgres in a live sandbox):
``ContextHub.refresh_warm`` and ``prime_static`` ran their builders under
``asyncio.gather(..., return_exceptions=True)``. Every builder is constructed
with the *same* ``AsyncSession``, which is not safe for concurrent use, so the
overlapping calls raised ``This session is provisioning a new connection;
concurrent operations are not permitted``.

The window is widest when the session holds no connection yet — exactly the
state ``agent_v2._release_db_between_steps()`` leaves it in before each loop
iteration's refresh. Measured: every one of 20 refreshes that followed a commit
lost at least one section.

The damage was silent. Each builder catches its own failure and returns an empty
section, so the planner was handed a ``<queries>`` section with no items — the
agent's record of what it had already queried — as though the report genuinely
had none.

Guarding only the builder list was not enough, which is what these tests now
pin. Both public methods touch the session *outside* their builder list
(``_instruction_query()``, the org-settings read, the scheduled-tasks read), and
``agent_v2`` gathers the two methods concurrently on one hub at startup — so the
same race survived one layer up until the lock moved to the public entry points.
"""
import asyncio
import logging

import pytest

from app.ai.context.context_hub import ContextHub


def _bare_hub():
    """A ContextHub with only what the locking machinery touches.

    The real constructor wires a dozen builders against live ORM objects; this
    exercises the serialization contract without that apparatus.
    """
    hub = object.__new__(ContextHub)
    hub._db_lock = asyncio.Lock()
    return hub


class _ConcurrencyTracker:
    """Records the peak number of overlapping sections."""

    def __init__(self):
        self._active = 0
        self.max_concurrency = 0

    async def section(self, hold=0.01):
        self._active += 1
        self.max_concurrency = max(self.max_concurrency, self._active)
        try:
            await asyncio.sleep(hold)
        finally:
            self._active -= 1


# --------------------------------------------------------------------------
# The public lifecycle: what agent_v2 actually does at startup
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_prime_static_and_refresh_warm_serialize_against_each_other():
    """``agent_v2`` gathers these two on one hub and one session:

        await asyncio.gather(
            self.context_hub.prime_static(query=prompt_text),
            self.context_hub.refresh_warm(),
        )

    So the guard has to sit at the public entry points. Stubbing the locked
    bodies keeps this pinned to lock *placement* rather than to the shape of the
    builder graph underneath.
    """
    hub = _bare_hub()
    tracker = _ConcurrencyTracker()

    async def fake_prime(query=None):
        await tracker.section()

    async def fake_warm():
        await tracker.section()

    hub._prime_static_locked = fake_prime
    hub._refresh_warm_locked = fake_warm

    await asyncio.gather(hub.prime_static(query="q"), hub.refresh_warm())

    assert tracker.max_concurrency == 1, (
        "prime_static and refresh_warm overlapped on the shared session"
    )


@pytest.mark.asyncio
async def test_run_builders_refuses_to_run_without_the_lock():
    """The lock moved to the callers, so a direct call must not silently skip it.

    Without this, re-introducing the original gap — guarding only the builder
    list while the surrounding session reads run free — would pass unnoticed.
    """
    hub = _bare_hub()

    async def ok():
        return "fine"

    with pytest.raises(RuntimeError, match="_db_lock"):
        await hub._run_builders("refresh_warm", [("messages", ok)])


# --------------------------------------------------------------------------
# Inside one phase
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failing_builder_is_reported_not_swallowed():
    """A failure names its section in the log and comes back positionally.

    The old ``return_exceptions=True`` tuple was unpacked straight into
    ``x if not isinstance(x, Exception) else None``, so a lost section left no
    trace anywhere.

    Captures via an explicit handler rather than ``caplog``, and re-enables the
    logger for the duration: the test configuration leaves the app's loggers
    with ``disabled = True``, so neither ``caplog`` nor a plain handler sees
    anything until that is lifted.
    """
    async def ok():
        return "fine"

    async def boom():
        raise RuntimeError("builder exploded")

    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = _Capture(level=logging.WARNING)
    hub_logger = logging.getLogger("app.ai.context.context_hub")
    was_disabled = hub_logger.disabled
    hub_logger.disabled = False
    hub_logger.addHandler(handler)
    try:
        hub = _bare_hub()
        async with hub._db_lock:
            results = await hub._run_builders("prime_static", [
                ("schemas", ok),
                ("instructions", boom),
            ])
    finally:
        hub_logger.removeHandler(handler)
        hub_logger.disabled = was_disabled

    assert results[0] == "fine"
    assert isinstance(results[1], RuntimeError)
    text = "\n".join(records)
    assert "instructions" in text, f"section not named in log: {text!r}"
    assert "prime_static" in text, f"phase not named in log: {text!r}"
