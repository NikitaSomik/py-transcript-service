import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Self

import aio_pika
from aio_pika.abc import AbstractIncomingMessage, AbstractQueueIterator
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
            async with messages:
                yield _Deliveries(messages)
        finally:
            # A connection already lost has nothing left to close.
            with contextlib.suppress(*_UNAVAILABLE):
                await connection.close()

    async def _queue_on(self, connection: aio_pika.abc.AbstractConnection) -> AbstractQueueIterator:
        within = self._answers_within
        try:
            channel = await connection.channel()
            await channel.set_qos(prefetch_count=_DELIVERED_AHEAD, timeout=within)
            exchange = await channel.declare_exchange(
                self._exchange, aio_pika.ExchangeType.FANOUT, durable=True, timeout=within
            )
            queue = await channel.declare_queue(exclusive=True, auto_delete=True, timeout=within)
            await queue.bind(exchange, timeout=within)
            return queue.iterator()
        except _UNAVAILABLE as error:
            raise SignalQueueUnavailableError(
                f"declare a queue on the exchange {self._exchange}: {type(error).__name__}: {error}"
            ) from error


class _Deliveries:
    def __init__(self, messages: AbstractQueueIterator) -> None:
        self._messages = messages

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Delivery:
        message = await anext(self._messages)
        return Delivery(
            type_name=_type_of(message),
            body=message.body,
            acknowledge=lambda: _acknowledge(message),
        )


def _type_of(message: AbstractIncomingMessage) -> str | None:
    """The `type` header, where Symfony's `InteropSerializer` writes the type name; not the
    message's `type` property."""
    type_name = message.headers.get("type")
    if isinstance(type_name, bytes):
        try:
            return type_name.decode()
        except UnicodeDecodeError:
            return None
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
