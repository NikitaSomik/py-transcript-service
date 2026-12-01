"""Blocking work run in a thread that is never left running behind its caller."""

import asyncio
import contextlib
import threading
from collections.abc import Callable


async def in_a_thread[T](work: Callable[[], T]) -> T:
    """Run `work` off the event loop. Cancelled, even again while it waits, it waits for the
    thread to end before it lets the cancellation through, so that nothing the thread uses is
    closed under it, and the thread's outcome never replaces the cancellation."""
    running = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        await _until_done(running)
        raise


async def in_a_stoppable_thread[T](work: Callable[[], T], *, stopping: threading.Event) -> T:
    """`in_a_thread` for work that watches `stopping`: set once the work is cancelled, so
    that the wait for the thread is short."""
    running = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        stopping.set()
        await _until_done(running)
        raise


async def _until_done[T](running: "asyncio.Future[T]") -> None:
    """Wait for `running` to end, however often the wait is cancelled, and drop its outcome:
    the caller was cancelled and takes none, and an outcome left unread is reported."""
    while not running.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({running})
    if not running.cancelled():
        running.exception()
