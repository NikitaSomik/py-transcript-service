import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from prometheus_client import CollectorRegistry, Counter

from transcript.accesssignals.signals import (
    LoggedOut,
    MemberPermissionsChanged,
    MembershipEnded,
    Signal,
    UnparsedSignalError,
    parse_signal,
)
from transcript.domain.access import TokenId
from transcript.domain.recording import UserId

logger = logging.getLogger(__name__)

# A delay drawn from zero up to the range, which doubles with each refused attempt, so that
# the instances do not all connect, and empty their caches, at once (monolith 0044).
FIRST_RECONNECT_WITHIN_SECONDS = 5.0
LAST_RECONNECT_WITHIN_SECONDS = 60.0
# Enough of a type someone sent by mistake to recognize it, and no more in a log line.
_TYPE_LOGGED_AT_MOST = 100


class KeptAccess(Protocol):
    def forget_member(self, workspace_id: UUID, user_id: UserId) -> None: ...

    def forget_token(self, jti: TokenId) -> None: ...

    def empty_and_follow_signals(self) -> None: ...

    def keep_shorter_without_signals(self) -> None: ...


@dataclass(frozen=True, kw_only=True)
class Delivery:
    """A message as the queue delivered it: its `type` header, its body, and how to tell the
    queue it was handled."""

    type_name: str | None
    body: bytes = field(repr=False)
    acknowledge: Callable[[], Awaitable[None]]


class SignalQueueUnavailableError(Exception):
    """The broker could not be reached, refused the queue, or lost the connection."""


class SignalQueue(Protocol):
    def connected(self) -> AbstractAsyncContextManager[AsyncIterator[Delivery]]:
        """Connect, declare a queue of this instance's own on the signals' exchange, and
        yield its deliveries until the connection ends; raise
        `SignalQueueUnavailableError` when the broker cannot be reached or refuses."""
        ...


class RandomSource(Protocol):
    def uniform(self, a: float, b: float, /) -> float: ...


class AccessSignals:
    """Follows the monolith's signals on a queue of its own and makes the cache forget what
    they name. While connected, the cache keeps answers longer; once the connection is lost
    it keeps them shorter, and the consumer connects again after a random delay and empties
    the cache before it reads, since it cannot know which signals it missed."""

    def __init__(
        self,
        queue: SignalQueue,
        *,
        access: KeptAccess,
        random: RandomSource,
        wait: Callable[[float], Awaitable[None]],
        registry: CollectorRegistry,
    ) -> None:
        self._queue = queue
        self._access = access
        self._random = random
        self._wait = wait
        self._handled = Counter(
            "transcript_access_signals_handled",
            "Signals of the monolith that made the cache forget, by type",
            ["type"],
            registry=registry,
        )
        self._unparsed = Counter(
            "transcript_access_signals_unparsed",
            "Messages on the signals' queue that are none of the signals Transcript reads",
            registry=registry,
        )
        self._connections = Counter(
            "transcript_access_signals_connections",
            "Connections to the signals' queue made",
            registry=registry,
        )

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Follow the signals while the block runs; when it ends, close the connection and
        wait for the consumer."""
        following = asyncio.create_task(self._follow())
        following.add_done_callback(_log_an_unexpected_end)
        try:
            yield
        finally:
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)

    async def _follow(self) -> None:
        try:
            await self._follow_and_reconnect()
        finally:
            # Whatever ends the consumer, the cache no longer hears of a change of access.
            self._access.keep_shorter_without_signals()

    async def _follow_and_reconnect(self) -> None:
        refused_in_a_row = 0
        while True:
            attempted = time.perf_counter()
            try:
                async with self._queue.connected() as deliveries:
                    refused_in_a_row = 0
                    self._connections.inc()
                    self._access.empty_and_follow_signals()
                    async for delivery in deliveries:
                        await self._handle(delivery)
                why = "the connection ended"
            except SignalQueueUnavailableError as error:
                why = str(error)
            self._access.keep_shorter_without_signals()
            within = min(
                FIRST_RECONNECT_WITHIN_SECONDS * 2**refused_in_a_row,
                LAST_RECONNECT_WITHIN_SECONDS,
            )
            delay = self._random.uniform(0.0, within)
            logger.warning(
                "the signals of the monolith are not followed: %s",
                why,
                extra={
                    "error": why,
                    "duration_ms": round((time.perf_counter() - attempted) * 1000, 3),
                    "reconnect_in_seconds": round(delay, 3),
                },
            )
            refused_in_a_row += 1
            await self._wait(delay)

    async def _handle(self, delivery: Delivery) -> None:
        try:
            signal = parse_signal(delivery.type_name, delivery.body)
        except UnparsedSignalError as unparsed:
            self._unparsed.inc()
            logger.warning(
                "a message on the signals' queue is not a signal Transcript reads: %s",
                unparsed,
                extra={"type": (delivery.type_name or "")[:_TYPE_LOGGED_AT_MOST]},
            )
        else:
            self._forget(signal)
            self._handled.labels(type=delivery.type_name).inc()
        await delivery.acknowledge()

    def _forget(self, signal: Signal) -> None:
        match signal:
            case MembershipEnded() | MemberPermissionsChanged():
                self._access.forget_member(signal.workspace_id, signal.user_id)
            case LoggedOut():
                self._access.forget_token(signal.jti)


def _log_an_unexpected_end(following: "asyncio.Task[None]") -> None:
    """The consumer runs until it is stopped; an error that ends it sooner is a bug, which
    nobody awaits until the service stops, so it is logged here."""
    if following.cancelled():
        return
    error = following.exception()
    if error is not None:
        logger.error("the consumer of the monolith's signals stopped", exc_info=error)
