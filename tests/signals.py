"""A fake of the broker behind `SignalQueue`, and of the consumer's random source and wait."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Self

from transcript.accesssignals.consumer import Delivery, SignalQueueUnavailableError

# A test that waits for what never happens fails instead of hanging the run.
WAITS_AT_MOST_SECONDS = 2.0


class _Lost:
    pass


class FakeSignalQueue:
    """A broker that accepts each connection unless told to refuse the next ones, and then
    delivers what the test delivers until the test loses the connection. As RabbitMQ does
    with an exclusive queue, a connection that ends takes its queue and its undelivered
    messages with it. `observe` is called when the consumer first waits for a delivery on a
    connection, and what it returns kept in `observed_at_first_read`."""

    def __init__(self, *, observe: Callable[[], object] = lambda: None) -> None:
        self._observe = observe
        self._refusing = 0
        self._deliveries: asyncio.Queue[Delivery | _Lost] = asyncio.Queue()
        self._changed = asyncio.Condition()
        self.attempts = 0
        self.connections = 0
        self.open = False
        self.reading = False
        self.observed_at_first_read: list[object] = []

    def refuses_next(self, attempts: int) -> None:
        self._refusing = attempts

    @asynccontextmanager
    async def connected(self) -> AsyncIterator[AsyncIterator[Delivery]]:
        async with self._changed:
            self.attempts += 1
            self._changed.notify_all()
            if self._refusing > 0:
                self._refusing -= 1
                raise SignalQueueUnavailableError("connect to the fake broker: refused")
            self.connections += 1
            self.open = True
            self._deliveries = asyncio.Queue()
            self._changed.notify_all()
        try:
            yield _Deliveries(self)
        finally:
            async with self._changed:
                self.open = False
                self.reading = False
                self._changed.notify_all()

    async def deliver(self, type_name: str | None, body: bytes) -> None:
        """Deliver a message and return once the consumer has acknowledged it."""
        acknowledged = asyncio.Event()

        async def acknowledge() -> None:
            acknowledged.set()

        self._deliveries.put_nowait(
            Delivery(type_name=type_name, body=body, acknowledge=acknowledge)
        )
        async with asyncio.timeout(WAITS_AT_MOST_SECONDS):
            await acknowledged.wait()

    async def lose(self) -> None:
        """End the connection and return once the consumer has left it."""
        self._deliveries.put_nowait(_Lost())
        await self.until(lambda: not self.open)

    async def until_reading(self, *, connection: int = 1) -> None:
        await self.until(lambda: self.reading and self.connections >= connection)

    async def until_attempted(self, *, times: int) -> None:
        await self.until(lambda: self.attempts >= times)

    async def until(self, condition: Callable[[], bool]) -> None:
        async with asyncio.timeout(WAITS_AT_MOST_SECONDS), self._changed:
            await self._changed.wait_for(condition)

    async def _next(self) -> Delivery:
        async with self._changed:
            if not self.reading:
                self.observed_at_first_read.append(self._observe())
            self.reading = True
            self._changed.notify_all()
        delivered = await self._deliveries.get()
        if isinstance(delivered, _Lost):
            raise StopAsyncIteration
        return delivered


class _Deliveries:
    def __init__(self, queue: FakeSignalQueue) -> None:
        self._queue = queue

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Delivery:
        return await self._queue._next()


class FakeRandom:
    """Draws the fraction it is given of each range it is asked for, and keeps the ranges."""

    def __init__(self, *, fraction: float = 0.5) -> None:
        self._fraction = fraction
        self.ranges: list[tuple[float, float]] = []

    def uniform(self, a: float, b: float, /) -> float:
        self.ranges.append((a, b))
        return a + (b - a) * self._fraction


class FakeWait:
    """A wait that keeps how long it was asked to wait and returns only once released, so
    that no test sleeps."""

    def __init__(self) -> None:
        self.waited: list[float] = []
        self.cancelled = 0
        self._released = asyncio.Event()
        self._changed = asyncio.Condition()

    async def __call__(self, seconds: float) -> None:
        async with self._changed:
            self.waited.append(seconds)
            self._changed.notify_all()
        try:
            await self._released.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        self._released.clear()

    def release(self) -> None:
        self._released.set()

    async def until_waiting(self, *, times: int) -> None:
        async with asyncio.timeout(WAITS_AT_MOST_SECONDS), self._changed:
            await self._changed.wait_for(lambda: len(self.waited) >= times)
