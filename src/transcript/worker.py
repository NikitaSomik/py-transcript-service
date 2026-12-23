import asyncio
import logging
import signal
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server

from transcript.config import ListenAddress
from transcript.domain.delete_audio import DeleteAudio
from transcript.domain.transcribe_recording import (
    ClaimLostError,
    TranscribeRecording,
    TranscriptionOutcome,
    TranscriptionQueueUnavailableError,
)
from transcript.domain.transcription import (
    FINAL_STATUSES,
    Claim,
    Transcription,
    TranscriptionNotProcessingError,
    TranscriptionStatus,
)

logger = logging.getLogger(__name__)


class TranscriptionQueue(Protocol):
    async def put_back_expired(self, *, now: datetime) -> tuple[Transcription, ...]:
        """Put back every `processing` transcription whose lease ran out by `now`, through
        `lease_ran_out`, and return them as they are now."""
        ...

    async def claim_oldest_queued(self, *, now: datetime, lease: timedelta) -> Transcription | None:
        """Claim the oldest `queued` transcription that no other worker is claiming, held
        until `now + lease`; `None` when there is none."""
        ...

    async def renew_lease(self, claim: Claim, *, now: datetime, lease: timedelta) -> None:
        """Hold the claimed transcription until `now + lease`; raise `ClaimLostError` when
        the claim no longer holds it."""
        ...

    async def release(self, claim: Claim) -> None:
        """Give the claimed transcription back unfinished; raise `ClaimLostError` when the
        claim no longer holds it."""
        ...

    async def fail_attempt(self, claim: Claim, *, now: datetime) -> Transcription:
        """Count the claim's attempt as failed at `now`, through `fail_attempt`, and return the
        transcription as it is now; raise `ClaimLostError` when the claim no longer holds
        it."""
        ...

    async def count_queued(self) -> int: ...


class Clock(Protocol):
    def now(self) -> datetime: ...

    async def sleep(self, duration: timedelta) -> None: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    async def sleep(self, duration: timedelta) -> None:
        await asyncio.sleep(duration.total_seconds())


class WorkerMetrics:
    """What the worker's `/metrics` shows of the transcriptions."""

    def __init__(self, registry: CollectorRegistry) -> None:
        self._finished = Counter(
            "transcript_transcriptions_finished",
            "Transcriptions the worker brought to a final status",
            ["status"],
            registry=registry,
        )
        for status in (TranscriptionStatus.DONE, TranscriptionStatus.FAILED):
            self._finished.labels(status=status)
        self._handed_over_to_done = Histogram(
            "transcript_transcription_seconds",
            "Time from the hand-over of a recording to its transcription done",
            buckets=(60, 300, 900, 1800, 3600, 7200, 14400, 28800, 86400),
            registry=registry,
        )
        self._recognition_per_audio_minute = Histogram(
            "transcript_recognition_seconds_per_audio_minute",
            "Seconds the model took to recognize one minute of audio",
            buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120),
            registry=registry,
        )
        self._queued = Gauge(
            "transcript_transcriptions_queued",
            "Transcriptions waiting in queued, as the worker last counted them",
            registry=registry,
        )

    def record(self, outcome: TranscriptionOutcome) -> None:
        if outcome.status in FINAL_STATUSES:
            self._finished.labels(status=outcome.status).inc()
        if outcome.audio > timedelta() and outcome.status is TranscriptionStatus.DONE:
            audio_minutes = outcome.audio.total_seconds() / 60
            self._recognition_per_audio_minute.observe(outcome.recognition_seconds / audio_minutes)
        if outcome.handed_over_at is not None and outcome.finished_at is not None:
            self._handed_over_to_done.observe(
                (outcome.finished_at - outcome.handed_over_at).total_seconds()
            )

    def failed_without_an_outcome(self) -> None:
        """A transcription failed by its lease running out or by an unexpected error."""
        self._finished.labels(status=TranscriptionStatus.FAILED).inc()

    def queued(self, count: int) -> None:
        self._queued.set(count)


@dataclass(frozen=True, kw_only=True)
class Pace:
    """How long a claim holds a transcription, how often the worker renews it while it
    works, and how long the worker waits when nothing is queued."""

    lease: timedelta
    renew_every: timedelta
    idle: timedelta


@dataclass(frozen=True, kw_only=True)
class WorkerUseCases:
    transcribe: TranscribeRecording
    delete_audio: DeleteAudio


class Worker:
    """Claims one transcription at a time and runs it, holding its lease while it runs;
    before each claim it deletes the audio that final transcriptions still have."""

    def __init__(
        self,
        *,
        transcriptions: TranscriptionQueue,
        use_cases: WorkerUseCases,
        clock: Clock,
        pace: Pace,
        metrics: WorkerMetrics,
    ) -> None:
        self._transcriptions = transcriptions
        self._use_cases = use_cases
        self._clock = clock
        self._pace = pace
        self._metrics = metrics

    async def claim_and_run_once(self) -> bool:
        """Put back the transcriptions whose lease ran out, delete the audio of the final
        ones, claim the oldest queued one and run it; return whether there was one to claim.
        Cancelled while it runs, it gives the transcription back before it lets the
        cancellation through."""
        try:
            for put_back in await self._transcriptions.put_back_expired(now=self._clock.now()):
                self._log_attempt_failed(put_back, because="its lease ran out", extra={})
            await self._use_cases.delete_audio.handle()
            transcription = await self._transcriptions.claim_oldest_queued(
                now=self._clock.now(), lease=self._pace.lease
            )
        except TranscriptionQueueUnavailableError as unavailable:
            logger.warning("the transcriptions did not answer", extra={"cause": str(unavailable)})
            return False
        if transcription is None:
            await self._count_queued()
            return False
        claim = transcription.claim
        if claim is None:
            raise TranscriptionNotProcessingError(transcription.id, transcription.status)
        try:
            await self._run_holding_the_lease(transcription, claim)
        except asyncio.CancelledError:
            await self._release(claim)
            raise
        await self._count_queued()
        return True

    async def run(self, stop: asyncio.Event) -> None:
        """Claim and run transcriptions until `stop` is set; a transcription running then is
        given back before this returns."""
        while not stop.is_set():
            claimed = await self._until_stopped(self.claim_and_run_once(), stop)
            if claimed is False:
                await self._until_stopped(self._clock.sleep(self._pace.idle), stop)

    async def _until_stopped[T](
        self, work: Coroutine[None, None, T], stop: asyncio.Event
    ) -> T | None:
        """The result of `work`, or `None` once `stop` is set first, with `work` cancelled and
        waited for."""
        working = asyncio.create_task(work)
        stopping = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait({working, stopping}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
            if not working.done():
                working.cancel()
            await asyncio.gather(working, stopping, return_exceptions=True)
        if working.cancelled():
            return None
        return working.result()

    async def _run_holding_the_lease(self, transcription: Transcription, claim: Claim) -> None:
        log = {"transcription_id": transcription.id, "attempts": transcription.attempts}
        logger.info("transcription claimed", extra=log)
        started = time.perf_counter()
        outcome: TranscriptionOutcome | None = None
        try:
            async with asyncio.TaskGroup() as group:
                renewing = group.create_task(self._renew_lease_while_running(transcription, claim))
                outcome = await self._use_cases.transcribe.handle(transcription)
                renewing.cancel()
        except* ClaimLostError:
            logger.warning("the claim was lost: its work is thrown away", extra=log)
        except* TranscriptionQueueUnavailableError as unavailable:
            logger.warning(
                "the transcriptions did not answer: the attempt ends when its lease runs out",
                extra={**log, "cause": str(unavailable.exceptions[0])},
            )
        except* Exception:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            logger.exception(
                "the attempt failed on an unexpected error",
                extra={**log, "duration_ms": duration_ms},
            )
            await self._fail_attempt(claim, duration_ms=duration_ms)
        if outcome is not None:
            self._metrics.record(outcome)

    async def _renew_lease_while_running(self, transcription: Transcription, claim: Claim) -> None:
        """Renew the lease every `renew_every` until cancelled; raise `ClaimLostError` once
        the claim is lost, which cancels the attempt beside it. A renewal the transcriptions
        do not answer is tried again on the next round, while the lease lasts. A claim that
        the attempt's own save gave up, with the renewal waiting on its lock, is not lost:
        the renewal ends. Each renewal is due `renew_every` after the last one began, so a
        slow answer does not push the next one past the lease."""
        renew_at = self._clock.now() + self._pace.renew_every
        while True:
            await self._clock.sleep(max(renew_at - self._clock.now(), timedelta()))
            renew_at = self._clock.now() + self._pace.renew_every
            try:
                await self._transcriptions.renew_lease(
                    claim, now=self._clock.now(), lease=self._pace.lease
                )
            except ClaimLostError:
                if transcription.status is not TranscriptionStatus.PROCESSING:
                    return
                raise
            except TranscriptionQueueUnavailableError as unavailable:
                logger.warning(
                    "the lease was not renewed: the transcriptions did not answer",
                    extra={"claim_id": claim.id, "cause": str(unavailable)},
                )

    async def _count_queued(self) -> None:
        """Show how many transcriptions wait in the metrics; a count the transcriptions do
        not answer leaves the last one shown and holds up no transcription."""
        try:
            self._metrics.queued(await self._transcriptions.count_queued())
        except TranscriptionQueueUnavailableError as unavailable:
            logger.warning(
                "the queued transcriptions were not counted: the transcriptions did not answer",
                extra={"cause": str(unavailable)},
            )

    async def _fail_attempt(self, claim: Claim, *, duration_ms: float) -> None:
        try:
            transcription = await self._transcriptions.fail_attempt(claim, now=self._clock.now())
        except (ClaimLostError, TranscriptionQueueUnavailableError) as not_recorded:
            logger.warning(
                "the failed attempt was not recorded: it is put back once its lease runs out",
                extra={"claim_id": claim.id, "cause": str(not_recorded)},
            )
            return
        self._log_attempt_failed(
            transcription, because="an unexpected error", extra={"duration_ms": duration_ms}
        )

    async def _release(self, claim: Claim) -> None:
        try:
            await self._transcriptions.release(claim)
        except (ClaimLostError, TranscriptionQueueUnavailableError) as not_released:
            logger.warning(
                "the transcription was not given back: it is put back once its lease runs out",
                extra={"claim_id": claim.id, "cause": str(not_released)},
            )
            return
        logger.info("transcription given back unfinished", extra={"claim_id": claim.id})

    def _log_attempt_failed(
        self, transcription: Transcription, *, because: str, extra: dict[str, object]
    ) -> None:
        """Log what became of a transcription whose attempt ended without an outcome, and
        count it when it failed for good."""
        log = {
            "transcription_id": transcription.id,
            "attempts": transcription.attempts,
            "cause": because,
            **extra,
        }
        if transcription.status is TranscriptionStatus.FAILED:
            self._metrics.failed_without_an_outcome()
            logger.warning(
                "transcription failed: its last attempt ended without an outcome", extra=log
            )
            return
        logger.warning(
            "transcription queued again: its attempt ended without an outcome",
            extra={**log, "next_attempt_due_at": transcription.next_attempt_due_at},
        )


@contextmanager
def metrics_served(listen: ListenAddress, registry: CollectorRegistry) -> Iterator[int]:
    """Serve `/metrics` while the block runs; yield the port it listens on."""
    server, thread = start_http_server(listen.port, addr=listen.host, registry=registry)
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def run_worker(
    worker: Worker,
    *,
    metrics_listen: ListenAddress,
    registry: CollectorRegistry,
    stop: asyncio.Event,
) -> None:
    """Serve the worker's metrics while it runs, until `stop` is set."""
    with metrics_served(metrics_listen, registry) as port:
        logger.info("the worker serves its metrics", extra={"port": port})
        await worker.run(stop)
    logger.info("the worker stopped")


async def run_until_signalled(work: Callable[[asyncio.Event], Awaitable[None]]) -> None:
    """Run `work` until SIGTERM or SIGINT sets the event it is given. The event loop takes
    the signal, so that its handler never runs inside a lock the worker holds."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stopping in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(stopping, stop.set)
    await work(stop)
