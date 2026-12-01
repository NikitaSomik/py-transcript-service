import asyncio
import threading

import pytest

from transcript.threads import in_a_stoppable_thread, in_a_thread

pytestmark = pytest.mark.anyio


class Blocked:
    """Work that holds its thread until it is let go, and says whether it has ended."""

    def __init__(self) -> None:
        self.let_go = threading.Event()
        self.ended = threading.Event()

    def __call__(self) -> str:
        try:
            assert self.let_go.wait(timeout=5)
            return "done"
        finally:
            self.ended.set()


async def turns_of_the_loop(count: int) -> None:
    """Let the event loop run this many times, with no clock."""
    for _ in range(count):
        await asyncio.sleep(0)


async def test_work_in_a_thread_returns_what_the_thread_returns() -> None:
    work = Blocked()
    work.let_go.set()

    assert await in_a_thread(work) == "done"


async def test_work_cancelled_twice_waits_for_its_thread_before_it_is_cancelled() -> None:
    work = Blocked()
    running = asyncio.create_task(in_a_thread(work))
    await turns_of_the_loop(1)

    running.cancel()
    await turns_of_the_loop(1)
    running.cancel()
    await turns_of_the_loop(5)

    assert not running.done()
    work.let_go.set()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(5):
            await running
    assert work.ended.is_set()


async def test_a_stoppable_thread_is_told_to_stop_when_its_work_is_cancelled() -> None:
    stopping = threading.Event()
    stopped = threading.Event()

    def until_told_to_stop() -> None:
        assert stopping.wait(timeout=5)
        stopped.set()

    running = asyncio.create_task(in_a_stoppable_thread(until_told_to_stop, stopping=stopping))
    await turns_of_the_loop(1)
    running.cancel()

    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(5):
            await running
    assert stopped.is_set()


async def test_an_error_of_the_thread_after_a_cancellation_does_not_replace_it() -> None:
    stopping = threading.Event()

    def fails_once_told_to_stop() -> None:
        assert stopping.wait(timeout=5)
        raise RuntimeError("the engine broke while it stopped")

    running = asyncio.create_task(in_a_stoppable_thread(fails_once_told_to_stop, stopping=stopping))
    await turns_of_the_loop(1)
    running.cancel()

    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(5):
            await running


async def test_an_error_of_the_thread_reaches_the_caller_when_nothing_cancelled_it() -> None:
    def fails() -> None:
        raise RuntimeError("the engine broke")

    with pytest.raises(RuntimeError, match="the engine broke"):
        await in_a_thread(fails)
