"""Running a coroutine from a synchronous test."""
import asyncio


def run(coro):
    """Run ``coro`` to completion on a fresh event loop and return its result."""
    return asyncio.run(coro)
