import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Mapping
from contextlib import asynccontextmanager
from typing import Self

import aio_pika
from aio_pika.abc import AbstractConnection, AbstractIncomingMessage, AbstractQueueIterator
from aio_pika.exceptions import AMQPError, ChannelInvalidStateError

from transcript.accesssignals.consumer import Delivery, SignalQueueUnavailableError

# What aio-pika raises when the broker cannot be reached, refuses, or goes away.
_UNAVAILABLE = (AMQPError, ChannelInvalidStateError, ConnectionError, OSError, TimeoutError)
# Signals are handled one at a time; a few in flight keep the queue moving between them.
_DELIVERED_AHEAD = 16


class RabbitMQSignalQueue:
    """The monolith's fanout exchange of signals on RabbitMQ, read through a queue of this
    instance's own: named by the broker, exclusive to the connection and deleted with it, so
    that every instance hears every signal and a queue does not outlive its reader (monolith
    0044, 0046). The exchange is declared as the monolith declares it, so that an instance
    started first does not wait for the monolith's first signal."""

    def __init__(self, url: str, *, exchange: str, answers_within: float) -> None:
        self._url = url
        self._exchange = exchange
        self._answers_within = answers_within

    @asynccontextmanager
    async def connected(self) -> AsyncIterator[AsyncIterator[Delivery]]:
        try:
            connection = await aio_pika.connect(self._url, timeout=self._answers_within)
        except _UNAVAILABLE as error:
            raise SignalQueueUnavailableError(
                f"connect to RabbitMQ: {type(error).__name__}: {error}"
            ) from error
        try:
            messages = await self._queue_on(connection)
            try:
                yield _Deliveries(messages)
            finally:
                await self._closed_quietly(messages.close())
        finally:
            await self._closed_quietly(connection.close())

    async def _queue_on(self, connection: AbstractConnection) -> AbstractQueueIterator:
        within = self._answers_within
        try:
            channel = await connection.channel()
            await channel.set_qos(prefetch_count=_DELIVERED_AHEAD, timeout=within)
            exchange = await channel.declare_exchange(
                self._exchange, aio_pika.ExchangeType.FANOUT, durable=True, timeout=within
            )
            queue = await channel.declare_queue(exclusive=True, auto_delete=True, timeout=within)
            await queue.bind(exchange, timeout=within)
            messages = queue.iterator()
            async with asyncio.timeout(within):
                await messages.consume()
        except _UNAVAILABLE as error:
            raise SignalQueueUnavailableError(
                f"declare a queue on the exchange {self._exchange}: {type(error).__name__}: {error}"
            ) from error
        return messages

    async def _closed_quietly(self, closing: Awaitable[object]) -> None:
        """A connection already lost, or a broker that no longer answers, has nothing left to
        close in time: the connection is dropped either way, and its queue with it. A failure
        to give back the messages not yet handled comes as a group."""
        with contextlib.suppress(*_UNAVAILABLE, ExceptionGroup):
            async with asyncio.timeout(self._answers_within):
                await closing


class _Deliveries:
    def __init__(self, messages: AbstractQueueIterator) -> None:
        self._messages = messages

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Delivery:
        try:
            message = await anext(self._messages)
        except _UNAVAILABLE as error:
            raise SignalQueueUnavailableError(
                f"read a signal: {type(error).__name__}: {error}"
            ) from error
        return Delivery(
            type_name=type_name_in(message.headers),
            body=message.body,
            acknowledge=lambda: _acknowledge(message),
        )


def type_name_in(headers: Mapping[str, object]) -> str | None:
    """The `type` header, where Symfony's `InteropSerializer` writes the type name; not the
    message's `type` property. pamqp decodes a header to `str`, and to `bytes` only when it
    is no UTF-8, which is no type name either."""
    type_name = headers.get("type")
    if isinstance(type_name, str):
        return type_name
    return None


async def _acknowledge(message: AbstractIncomingMessage) -> None:
    try:
        await message.ack()
    except _UNAVAILABLE as error:
        raise SignalQueueUnavailableError(
            f"acknowledge a signal: {type(error).__name__}: {error}"
        ) from error
