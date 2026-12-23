import asyncio
import io
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from prometheus_client import CollectorRegistry

from tests.fakes import FakeAudioStore, FakeClock, FakeSpeechRecognizer, Speech
from tests.running import (
    ALWAYS_ANSWERS_WITHIN,
    ANSWERS_WITHIN_IN_TESTS,
    PACE,
    WorkerPorts,
    worker_of,
)
from transcript.domain.delete_audio import MOST_DELETED_IN_A_ROUND
from transcript.domain.recording import Language, Recording, Track, UserId
from transcript.domain.take_recording import TakeRecording
from transcript.domain.transcription import MOST_ATTEMPTS
from transcript.metrics import new_registry
from transcript.postgres.database import Pool, new_pool
from transcript.postgres.transcriptions import PostgreSQLTranscriptions
from transcript.worker import Pace, Worker

pytestmark = pytest.mark.anyio

# A worker that stops renewing its lease, as one stalled or killed would.
STALLED = Pace(lease=PACE.lease, renew_every=timedelta(hours=1), idle=PACE.idle)
# A worker that renews its lease only after it ran out, as one paused for that long would.
LATE = Pace(lease=PACE.lease, renew_every=PACE.lease * 2, idle=PACE.idle)


@dataclass
class Stand:
    """Transcript's PostgreSQL with the S3 storage, the model and the clock as fakes; each
    worker of a test gets a recognizer of its own and shares the rest."""

    pool: Pool
    database_url: str
    clock: FakeClock
    audio: FakeAudioStore

    def worker(
        self,
        recognizer: FakeSpeechRecognizer,
        *,
        pace: Pace = PACE,
        registry: CollectorRegistry | None = None,
        postgresql_answers_within: float = ALWAYS_ANSWERS_WITHIN,
    ) -> Worker:
        return worker_of(
            self.pool,
            WorkerPorts(audio_store=self.audio, recognizer=recognizer, clock=self.clock),
            pace=pace,
            registry=registry,
            postgresql_answers_within=postgresql_answers_within,
        )

    def has(self, recognizer: FakeSpeechRecognizer, key: str, speech: Speech) -> None:
        self.audio.audio[key] = key.encode()
        recognizer.speech[key.encode()] = speech

    async def handed_over(
        self,
        *tracks: Track,
        language: Language | None = None,
        lost: frozenset[UserId] = frozenset(),
    ) -> uuid.UUID:
        meeting_id = uuid.uuid4()
        await TakeRecording(
            PostgreSQLTranscriptions(self.pool, answers_within=ANSWERS_WITHIN_IN_TESTS)
        ).handle(
            Recording(
                meeting_id=meeting_id,
                workspace_id=uuid.uuid4(),
                language=language,
                tracks=tracks,
                lost_user_ids=lost,
            )
        )
        return meeting_id

    def row(self, meeting_id: uuid.UUID) -> tuple[str, int, datetime | None, str | None]:
        """The status, the attempts, the lease and the transcript's language."""
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT status, attempts, lease_expires_at, transcript_language"
                " FROM transcriptions WHERE meeting_id = %s",
                (meeting_id,),
            ).fetchone()
        assert row is not None
        return row

    def all_failed(self) -> None:
        with psycopg.connect(self.database_url) as connection:
            connection.execute("UPDATE transcriptions SET status = 'failed'")

    def audio_gone(self, meeting_id: uuid.UUID) -> bool:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT bool_and(k.audio_gone) FROM transcription_tracks k"
                " JOIN transcriptions t ON t.id = k.transcription_id WHERE t.meeting_id = %s",
                (meeting_id,),
            ).fetchone()
        assert row is not None
        gone: bool = row[0]
        return gone

    def next_attempt_due_at(self, meeting_id: uuid.UUID) -> datetime | None:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT next_attempt_due_at FROM transcriptions WHERE meeting_id = %s",
                (meeting_id,),
            ).fetchone()
        assert row is not None
        due_at: datetime | None = row[0]
        return due_at

    def until_the_next_attempt_is_due(self, meeting_id: uuid.UUID) -> None:
        """Move the clock to when the transcription's next attempt is due."""
        due_at = self.next_attempt_due_at(meeting_id)
        assert due_at is not None
        self.clock.advance(due_at - self.clock.now())

    async def put_back_until_due(self, meeting_id: uuid.UUID) -> None:
        """Let a worker's round put back the transcription whose lease ran out, then move the
        clock to when its next attempt is due."""
        assert not await self.worker(FakeSpeechRecognizer()).claim_and_run_once()
        self.until_the_next_attempt_is_due(meeting_id)

    def recognized_by(self, meeting_id: uuid.UUID) -> tuple[str | None, str | None, str | None]:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT recognized_by_model, recognized_by_revision, recognized_by_engine"
                " FROM transcriptions WHERE meeting_id = %s",
                (meeting_id,),
            ).fetchone()
        assert row is not None
        return row

    def phrases(self, meeting_id: uuid.UUID) -> list[tuple[int, datetime, datetime, str]]:
        with psycopg.connect(self.database_url) as connection:
            return connection.execute(
                "SELECT p.user_id, p.started_at, p.ended_at, p.text"
                " FROM transcription_phrases p JOIN transcriptions t ON t.id = p.transcription_id"
                " WHERE t.meeting_id = %s ORDER BY p.started_at",
                (meeting_id,),
            ).fetchall()


@pytest.fixture
async def stand(migrated_database: str) -> AsyncIterator[Stand]:
    pool = new_pool(migrated_database)
    await pool.open()
    try:
        yield Stand(
            pool=pool,
            database_url=migrated_database,
            clock=FakeClock(datetime.now(UTC).replace(microsecond=0)),
            audio=FakeAudioStore(),
        )
    finally:
        await pool.close(timeout=1)


MEETING_STARTED = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def track(user_id: int, key: str, *, started_after_seconds: float = 0) -> Track:
    return Track(
        user_id=UserId(user_id),
        key=key,
        started_at=MEETING_STARTED + timedelta(seconds=started_after_seconds),
    )


def at(seconds: float) -> datetime:
    return MEETING_STARTED + timedelta(seconds=seconds)


def logged_by_the_use_case(logs: io.StringIO, level: str) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    return [
        line
        for line in lines
        if line["logger"] == "transcript.domain.transcribe_recording" and line["level"] == level
    ]


def logged_by_the_worker(logs: io.StringIO, level: str) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    return [
        line for line in lines if line["logger"] == "transcript.worker" and line["level"] == level
    ]


def warnings_of(logs: io.StringIO) -> list[object]:
    return [line["message"] for line in logged_by_the_worker(logs, "WARNING")]


async def until_waiting_on_a_lock(database_url: str, *, sessions: int) -> None:
    """Return once this many sessions of the database wait on a lock; fail after five
    seconds."""
    async with (
        asyncio.timeout(5),
        await psycopg.AsyncConnection.connect(database_url, autocommit=True) as watcher,
    ):
        while True:
            cursor = await watcher.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
            row = await cursor.fetchone()
            if row is not None and row[0] >= sessions:
                return


@asynccontextmanager
async def running[T](step: "asyncio.Future[T]") -> AsyncIterator[None]:
    try:
        yield
    finally:
        if not step.done():
            step.cancel()
        async with asyncio.timeout(5):
            await asyncio.gather(step, return_exceptions=True)


async def until_recognizing[T](recognizer: FakeSpeechRecognizer, step: "asyncio.Future[T]") -> None:
    """Fails, instead of waiting for ever, when the worker ends or stalls before it
    recognizes."""
    ended = asyncio.Event()
    step.add_done_callback(lambda _: ended.set())
    waits = {
        asyncio.ensure_future(recognizer.recognizing.wait()),
        asyncio.ensure_future(ended.wait()),
    }
    try:
        async with asyncio.timeout(5):
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()
        await asyncio.gather(*waits, return_exceptions=True)
    assert recognizer.recognizing.is_set(), f"the worker ended before it recognized: {step}"


async def test_a_queued_transcription_is_done_with_the_phrases_of_its_tracks_in_order(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "anna", Speech(phrases=((1.0, 2.5, "Hello"), (9.0, 9.5, "Bye"))))
    stand.has(recognizer, "ben", Speech(phrases=((0.25, 1.0, "Hi"),)))
    meeting_id = await stand.handed_over(
        track(7, "anna"), track(8, "ben", started_after_seconds=3), language=Language.ENGLISH
    )

    assert await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(meeting_id)[:2] == ("done", 1)
    assert stand.row(meeting_id)[3] == "en"
    assert stand.recognized_by(meeting_id) == (
        recognizer.recognized_by.model,
        recognizer.recognized_by.revision,
        recognizer.recognized_by.engine,
    )
    assert stand.phrases(meeting_id) == [
        (7, at(1.0), at(2.5), "Hello"),
        (8, at(3.25), at(4.0), "Hi"),
        (7, at(9.0), at(9.5), "Bye"),
    ]


async def test_the_worker_claims_the_oldest_queued_transcription_first(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "first", Speech())
    stand.has(recognizer, "second", Speech())
    first = await stand.handed_over(track(7, "first"))
    second = await stand.handed_over(track(7, "second"))

    await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(first)[0] == "done"
    assert stand.row(second)[0] == "queued"


async def test_with_nothing_queued_the_worker_claims_nothing(stand: Stand) -> None:
    assert not await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()


async def test_a_failed_transcription_is_not_claimed(stand: Stand) -> None:
    meeting_id = await stand.handed_over(lost=frozenset({UserId(7)}))

    assert not await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("failed", 0)


async def test_a_done_transcription_is_not_claimed_again(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(phrases=((0, 1, "Hallo"),)))
    meeting_id = await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)
    await worker.claim_and_run_once()

    assert not await worker.claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("done", 1)
    assert len(stand.phrases(meeting_id)) == 1


@pytest.mark.parametrize(
    ("audio", "speech"),
    [
        pytest.param(None, None, id="missing file"),
        pytest.param(b"noise", None, id="file that cannot be decoded"),
        pytest.param(
            b"long", Speech(duration=timedelta(minutes=240, seconds=1)), id="track over 240 minutes"
        ),
    ],
)
async def test_a_track_that_cannot_be_transcribed_fails_the_transcription_at_once(
    stand: Stand, audio: bytes | None, speech: Speech | None
) -> None:
    recognizer = FakeSpeechRecognizer()
    if audio is not None:
        stand.audio.audio["a"] = audio
        if speech is not None:
            recognizer.speech[audio] = speech
    meeting_id = await stand.handed_over(track(7, "a"))

    await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(meeting_id)[:2] == ("failed", 1)
    assert stand.phrases(meeting_id) == []


async def test_the_s3_storage_not_answering_queues_the_transcription_again_until_the_third(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    stand.audio.unavailable.add("a")
    meeting_id = await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)

    await worker.claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("queued", 1)
    stand.until_the_next_attempt_is_due(meeting_id)
    await worker.claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("queued", 2)
    stand.until_the_next_attempt_is_due(meeting_id)
    await worker.claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("failed", 3)
    assert not await worker.claim_and_run_once()


async def test_the_lease_is_renewed_while_the_worker_works(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    claimed_at = stand.clock.now()
    step = asyncio.create_task(stand.worker(recognizer).claim_and_run_once())
    async with running(step):
        await until_recognizing(recognizer, step)
        assert stand.row(meeting_id)[2] == claimed_at + PACE.lease

        await stand.clock.until_slept(PACE.renew_every, times=1)
        stand.clock.advance(PACE.renew_every)
        await stand.clock.until_slept(PACE.renew_every, times=2)

        assert stand.row(meeting_id)[:2] == ("processing", 1)
        assert stand.row(meeting_id)[2] == claimed_at + PACE.renew_every + PACE.lease
        assert recognizer.hold is not None
        recognizer.hold.set()
        async with asyncio.timeout(5):
            await step
    assert stand.row(meeting_id)[0] == "done"


async def test_a_transcription_whose_lease_ran_out_is_queued_again_and_claimed_by_the_next(
    stand: Stand,
) -> None:
    stalled = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(stalled, "a", Speech(phrases=((0, 1, "Hallo"),)))
    meeting_id = await stand.handed_over(track(7, "a"))
    stalled_step = asyncio.create_task(stand.worker(stalled, pace=STALLED).claim_and_run_once())
    async with running(stalled_step):
        await until_recognizing(stalled, stalled_step)
        stand.clock.advance(PACE.lease)
        await stand.put_back_until_due(meeting_id)
        next_worker = FakeSpeechRecognizer()
        stand.has(next_worker, "a", Speech(phrases=((0, 1, "Hallo"),)))

        assert await stand.worker(next_worker).claim_and_run_once()
        assert stand.row(meeting_id)[:2] == ("done", 2)

        assert stalled.hold is not None
        stalled.hold.set()
        async with asyncio.timeout(5):
            await stalled_step

    assert stand.row(meeting_id)[:2] == ("done", 2)
    assert stand.phrases(meeting_id) == [(7, at(0), at(1), "Hallo")]


async def stalled_three_times(stand: Stand, meeting_id: uuid.UUID) -> list[asyncio.Task[bool]]:
    """Three workers in turn claim the transcription of "a" and stall in it, each until its
    lease runs out; a round puts the transcription back, and the next one claims it once its
    attempt is due."""
    steps: list[asyncio.Task[bool]] = []
    async with AsyncExitStack() as owned:
        for attempt in range(3):
            if attempt > 0:
                await stand.put_back_until_due(meeting_id)
            stalled = FakeSpeechRecognizer(hold=asyncio.Event())
            stand.has(stalled, "a", Speech())
            step = asyncio.create_task(stand.worker(stalled, pace=STALLED).claim_and_run_once())
            await owned.enter_async_context(running(step))
            steps.append(step)
            await until_recognizing(stalled, step)
            stand.clock.advance(PACE.lease)
        owned.pop_all()
    return steps


async def test_a_lease_that_ran_out_on_the_third_attempt_fails_the_transcription(
    stand: Stand,
) -> None:
    meeting_id = await stand.handed_over(track(7, "a"))
    steps = await stalled_three_times(stand, meeting_id)
    try:
        assert not await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()
        assert stand.row(meeting_id)[:2] == ("failed", 3)
    finally:
        for step in steps:
            step.cancel()
        async with asyncio.timeout(5):
            await asyncio.gather(*steps, return_exceptions=True)
    assert stand.row(meeting_id)[:2] == ("failed", 3)


async def test_postgresql_not_answering_at_the_end_queues_the_transcription_again(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech(phrases=((0, 1, "Hallo"),)))
    meeting_id = await stand.handed_over(track(7, "a"))
    step = asyncio.create_task(
        stand.worker(
            recognizer, pace=STALLED, postgresql_answers_within=ANSWERS_WITHIN_IN_TESTS
        ).claim_and_run_once()
    )
    async with running(step):
        await until_recognizing(recognizer, step)
        with psycopg.connect(stand.database_url) as holder, holder.transaction():
            holder.execute(
                "SELECT 1 FROM transcriptions WHERE meeting_id = %s FOR UPDATE", (meeting_id,)
            )
            assert recognizer.hold is not None
            recognizer.hold.set()
            async with asyncio.timeout(5):
                await step
    assert stand.row(meeting_id)[:2] == ("processing", 1)

    stand.clock.advance(PACE.lease)
    await stand.put_back_until_due(meeting_id)
    retried = FakeSpeechRecognizer()
    stand.has(retried, "a", Speech(phrases=((0, 1, "Hallo"),)))
    await stand.worker(retried).claim_and_run_once()

    assert stand.row(meeting_id)[:2] == ("done", 2)
    assert len(stand.phrases(meeting_id)) == 1


async def test_postgresql_not_answering_at_the_claim_claims_nothing(
    silent_port: int, logs: io.StringIO
) -> None:
    pool = new_pool(f"postgresql://transcript:secret@127.0.0.1:{silent_port}/transcript")
    await pool.open()
    try:
        worker = worker_of(
            pool,
            WorkerPorts(
                audio_store=FakeAudioStore(),
                recognizer=FakeSpeechRecognizer(),
                clock=FakeClock(datetime.now(UTC)),
            ),
        )

        assert not await worker.claim_and_run_once()
    finally:
        await pool.close(timeout=1)
    assert warnings_of(logs) == ["the transcriptions did not answer"]


async def test_a_renewal_postgresql_does_not_answer_is_tried_again_on_the_next_round(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    claimed_at = stand.clock.now()
    step = asyncio.create_task(
        stand.worker(
            recognizer, postgresql_answers_within=ANSWERS_WITHIN_IN_TESTS
        ).claim_and_run_once()
    )
    async with running(step):
        await until_recognizing(recognizer, step)
        await stand.clock.until_slept(PACE.renew_every, times=1)
        with psycopg.connect(stand.database_url) as holder, holder.transaction():
            holder.execute(
                "SELECT 1 FROM transcriptions WHERE meeting_id = %s FOR UPDATE", (meeting_id,)
            )
            stand.clock.advance(PACE.renew_every)
            await stand.clock.until_slept(PACE.renew_every, times=2)
        assert stand.row(meeting_id)[2] == claimed_at + PACE.lease

        stand.clock.advance(PACE.renew_every)
        await stand.clock.until_slept(PACE.renew_every, times=3)
        assert stand.row(meeting_id)[2] == claimed_at + 2 * PACE.renew_every + PACE.lease

        assert recognizer.hold is not None
        recognizer.hold.set()
        async with asyncio.timeout(5):
            await step
    assert stand.row(meeting_id)[:2] == ("done", 1)
    assert warnings_of(logs) == ["the lease was not renewed: the transcriptions did not answer"]


async def test_a_renewal_that_finds_its_claim_lost_cancels_the_attempt(
    stand: Stand, logs: io.StringIO
) -> None:
    late = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(late, "a", Speech(phrases=((0, 1, "Hallo"),)))
    meeting_id = await stand.handed_over(track(7, "a"))
    claimed_at = stand.clock.now()
    late_step = asyncio.create_task(stand.worker(late, pace=LATE).claim_and_run_once())
    async with running(late_step):
        await until_recognizing(late, late_step)
        await stand.clock.until_slept(LATE.renew_every, times=1)
        stand.clock.advance(PACE.lease)
        await stand.put_back_until_due(meeting_id)
        next_worker = FakeSpeechRecognizer()
        stand.has(next_worker, "a", Speech(phrases=((0, 1, "Hallo"),)))
        assert await stand.worker(next_worker).claim_and_run_once()

        stand.clock.advance(claimed_at + LATE.renew_every - stand.clock.now())
        async with asyncio.timeout(5):
            assert await late_step

    assert late.cancelled == 1
    assert stand.row(meeting_id)[:2] == ("done", 2)
    assert stand.phrases(meeting_id) == [(7, at(0), at(1), "Hallo")]
    assert "the claim was lost: its work is thrown away" in warnings_of(logs)


async def test_a_renewal_that_waited_on_the_save_of_its_own_attempt_keeps_the_work(
    stand: Stand, logs: io.StringIO
) -> None:
    registry = new_registry()
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech(phrases=((0, 1, "Hallo"),)))
    meeting_id = await stand.handed_over(track(7, "a"))
    step = asyncio.create_task(
        stand.worker(
            recognizer, registry=registry, postgresql_answers_within=ANSWERS_WITHIN_IN_TESTS
        ).claim_and_run_once()
    )
    async with running(step):
        await until_recognizing(recognizer, step)
        await stand.clock.until_slept(PACE.renew_every, times=1)
        async with (
            await psycopg.AsyncConnection.connect(stand.database_url) as holder,
            holder.transaction(),
        ):
            await holder.execute(
                "SELECT 1 FROM transcriptions WHERE meeting_id = %s FOR UPDATE", (meeting_id,)
            )
            assert recognizer.hold is not None
            recognizer.hold.set()
            await until_waiting_on_a_lock(stand.database_url, sessions=1)
            stand.clock.advance(PACE.renew_every)
            await until_waiting_on_a_lock(stand.database_url, sessions=2)
        async with asyncio.timeout(5):
            assert await step

    assert stand.row(meeting_id)[:2] == ("done", 1)
    assert sample(registry, "transcript_transcriptions_finished_total", {"status": "done"}) == 1
    assert warnings_of(logs) == []


A_BUG = RuntimeError("the model's bug ÄÖÜ")


async def test_an_unexpected_error_queues_the_transcription_again_and_is_logged(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(breaks_with=A_BUG))
    meeting_id = await stand.handed_over(track(7, "a"))

    assert await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(meeting_id)[:2] == ("queued", 1)
    [error] = logged_by_the_worker(logs, "ERROR")
    assert error["message"] == "the attempt failed on an unexpected error"
    assert "RuntimeError: the model's bug ÄÖÜ" in str(error["exception"])
    [queued_again] = logged_by_the_worker(logs, "WARNING")
    assert (queued_again["message"], queued_again["cause"]) == (
        "transcription queued again: its attempt ended without an outcome",
        "an unexpected error",
    )
    assert datetime.fromisoformat(str(queued_again["next_attempt_due_at"])) == (
        stand.next_attempt_due_at(meeting_id)
    )


async def test_after_unexpected_errors_the_worker_goes_on_to_the_next_transcription(
    stand: Stand,
) -> None:
    registry = new_registry()
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(breaks_with=A_BUG))
    stand.has(recognizer, "b", Speech(phrases=((0, 1, "Hallo"),)))
    broken = await stand.handed_over(track(7, "a"))
    next_one = await stand.handed_over(track(8, "b"))
    stop = asyncio.Event()
    running_worker = asyncio.create_task(stand.worker(recognizer, registry=registry).run(stop))
    async with running(running_worker):
        await stand.clock.until_slept(PACE.idle, times=1)
        for idled in (2, 3):
            stand.until_the_next_attempt_is_due(broken)
            await stand.clock.until_slept(PACE.idle, times=idled)

        stop.set()
        async with asyncio.timeout(5):
            await running_worker

    assert stand.row(broken)[:2] == ("failed", 3)
    assert stand.row(next_one)[:2] == ("done", 1)
    assert sample(registry, "transcript_transcriptions_finished_total", {"status": "failed"}) == 1


async def test_a_refusal_of_postgresql_is_logged_without_the_text_of_the_phrases(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(phrases=((2.0, 1.0, "Geheimnis von Frau Müller"),)))
    meeting_id = await stand.handed_over(track(7, "a"))

    assert await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(meeting_id)[:2] == ("queued", 1)
    [error] = logged_by_the_worker(logs, "ERROR")
    assert "Geheimnis" not in logs.getvalue()
    assert (
        "PostgreSQL refused it with CheckViolation (23514) on table transcription_phrases,"
        " constraint transcription_phrases_check"
    ) in str(error["exception"])


async def test_an_error_of_psycopg_itself_is_logged_with_its_message(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(phrases=((1.0, 2.0, "Frau Müller\x00"),)))
    meeting_id = await stand.handed_over(track(7, "a"))

    assert await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(meeting_id)[:2] == ("queued", 1)
    [error] = logged_by_the_worker(logs, "ERROR")
    assert "DataError: PostgreSQL text fields cannot contain NUL (0x00) bytes" in str(
        error["exception"]
    )


async def test_a_failed_attempt_postgresql_does_not_record_is_left_to_the_lease(
    stand: Stand, logs: io.StringIO
) -> None:
    breaking = asyncio.Event()
    recognizer = FakeSpeechRecognizer(hold=breaking)
    stand.has(recognizer, "a", Speech(breaks_with=A_BUG))
    meeting_id = await stand.handed_over(track(7, "a"))
    step = asyncio.create_task(
        stand.worker(
            recognizer, postgresql_answers_within=ANSWERS_WITHIN_IN_TESTS
        ).claim_and_run_once()
    )
    async with running(step):
        await until_recognizing(recognizer, step)
        with psycopg.connect(stand.database_url) as holder, holder.transaction():
            holder.execute(
                "SELECT 1 FROM transcriptions WHERE meeting_id = %s FOR UPDATE", (meeting_id,)
            )
            breaking.set()
            async with asyncio.timeout(5):
                assert await step

    assert stand.row(meeting_id)[:2] == ("processing", 1)
    assert warnings_of(logs) == [
        "the failed attempt was not recorded: it is put back once its lease runs out"
    ]


async def test_two_workers_claim_two_transcriptions_and_neither_waits_on_the_other(
    stand: Stand,
) -> None:
    first = FakeSpeechRecognizer(hold=asyncio.Event())
    second = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(first, "a", Speech())
    stand.has(first, "b", Speech())
    stand.has(second, "a", Speech())
    stand.has(second, "b", Speech())
    meetings = [await stand.handed_over(track(7, "a")), await stand.handed_over(track(8, "b"))]
    steps = [
        asyncio.create_task(stand.worker(first).claim_and_run_once()),
        asyncio.create_task(stand.worker(second).claim_and_run_once()),
    ]
    async with running(steps[0]), running(steps[1]):
        async with asyncio.timeout(5):
            await until_recognizing(first, steps[0])
            await until_recognizing(second, steps[1])

        assert [stand.row(meeting)[0] for meeting in meetings] == ["processing", "processing"]
        assert {audio for audio, _ in first.asked + second.asked} == {b"a", b"b"}
        for recognizer in (first, second):
            assert recognizer.hold is not None
            recognizer.hold.set()
        async with asyncio.timeout(5):
            await asyncio.gather(*steps)

    assert [stand.row(meeting)[0] for meeting in meetings] == ["done", "done"]


async def test_a_worker_told_to_stop_releases_its_claim_before_it_returns(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    stop = asyncio.Event()
    running_worker = asyncio.create_task(stand.worker(recognizer).run(stop))
    async with running(running_worker):
        await until_recognizing(recognizer, running_worker)

        stop.set()
        async with asyncio.timeout(5):
            await running_worker

    assert recognizer.cancelled == 1
    assert stand.row(meeting_id)[:2] == ("queued", 0)


async def test_a_worker_stopped_after_its_claim_was_lost_leaves_the_next_claim_alone(
    stand: Stand, logs: io.StringIO
) -> None:
    stalled = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(stalled, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    stop = asyncio.Event()
    stalled_worker = asyncio.create_task(stand.worker(stalled, pace=STALLED).run(stop))
    async with running(stalled_worker):
        await until_recognizing(stalled, stalled_worker)
        stand.clock.advance(PACE.lease)
        await stand.put_back_until_due(meeting_id)
        next_worker = FakeSpeechRecognizer(hold=asyncio.Event())
        stand.has(next_worker, "a", Speech())
        next_step = asyncio.create_task(stand.worker(next_worker).claim_and_run_once())
        async with running(next_step):
            await until_recognizing(next_worker, next_step)

            stop.set()
            async with asyncio.timeout(5):
                await stalled_worker
            assert stand.row(meeting_id)[:2] == ("processing", 2)

            assert next_worker.hold is not None
            next_worker.hold.set()
            async with asyncio.timeout(5):
                await next_step
    assert stand.row(meeting_id)[:2] == ("done", 2)
    assert "the transcription was not given back: it is put back once its lease runs out" in (
        warnings_of(logs)
    )


async def test_a_worker_stopped_while_postgresql_does_not_answer_leaves_its_claim_to_the_lease(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    stop = asyncio.Event()
    running_worker = asyncio.create_task(
        stand.worker(recognizer, postgresql_answers_within=ANSWERS_WITHIN_IN_TESTS).run(stop)
    )
    async with running(running_worker):
        await until_recognizing(recognizer, running_worker)

        with psycopg.connect(stand.database_url) as holder, holder.transaction():
            holder.execute(
                "SELECT 1 FROM transcriptions WHERE meeting_id = %s FOR UPDATE", (meeting_id,)
            )
            stop.set()
            async with asyncio.timeout(5):
                await running_worker

    assert stand.row(meeting_id)[:2] == ("processing", 1)
    assert warnings_of(logs) == [
        "the transcription was not given back: it is put back once its lease runs out"
    ]


async def test_an_idle_worker_told_to_stop_returns(stand: Stand) -> None:
    stop = asyncio.Event()
    running_worker = asyncio.create_task(stand.worker(FakeSpeechRecognizer()).run(stop))
    async with running(running_worker):
        await stand.clock.until_slept(PACE.idle, times=1)

        stop.set()
        async with asyncio.timeout(5):
            await running_worker


async def test_an_idle_worker_claims_what_is_queued_once_it_has_waited(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    stop = asyncio.Event()
    running_worker = asyncio.create_task(stand.worker(recognizer).run(stop))
    async with running(running_worker):
        await stand.clock.until_slept(PACE.idle, times=1)
        meeting_id = await stand.handed_over(track(7, "a"))

        stand.clock.advance(PACE.idle)
        await stand.clock.until_slept(PACE.idle, times=2)
        stop.set()
        async with asyncio.timeout(5):
            await running_worker

    assert stand.row(meeting_id)[0] == "done"


def sample(registry: CollectorRegistry, name: str, labels: dict[str, str] | None = None) -> float:
    value = registry.get_sample_value(name, labels or {})
    assert value is not None, f"no sample {name} {labels}"
    return value


async def test_the_metrics_count_transcriptions_by_final_status_and_time_them(
    stand: Stand,
) -> None:
    registry = new_registry()
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(duration=timedelta(minutes=2)))
    await stand.handed_over(track(7, "a"))
    await stand.handed_over(track(7, "gone"))
    await stand.handed_over(track(7, "later"))
    worker = stand.worker(recognizer, registry=registry)

    await worker.claim_and_run_once()
    await worker.claim_and_run_once()

    done = {"status": "done"}
    failed = {"status": "failed"}
    assert sample(registry, "transcript_transcriptions_finished_total", done) == 1
    assert sample(registry, "transcript_transcriptions_finished_total", failed) == 1
    assert sample(registry, "transcript_transcription_seconds_count") == 1
    assert sample(registry, "transcript_recognition_seconds_per_audio_minute_count") == 1
    assert sample(registry, "transcript_transcriptions_queued") == 1


async def test_the_metrics_count_a_transcription_failed_by_its_lease(stand: Stand) -> None:
    registry = new_registry()
    meeting_id = await stand.handed_over(track(7, "a"))
    steps = await stalled_three_times(stand, meeting_id)
    try:
        await stand.worker(FakeSpeechRecognizer(), registry=registry).claim_and_run_once()
    finally:
        for step in steps:
            step.cancel()
        async with asyncio.timeout(5):
            await asyncio.gather(*steps, return_exceptions=True)

    assert sample(registry, "transcript_transcriptions_finished_total", {"status": "failed"}) == 1


async def test_a_transcription_the_s3_storage_did_not_answer_waits_before_its_next_attempt(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(phrases=((0, 1, "Grüß Gott"),)))
    stand.audio.unavailable.add("a")
    meeting_id = await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)
    failed_at = stand.clock.now()
    assert await worker.claim_and_run_once()
    stand.audio.unavailable.clear()
    due_at = stand.next_attempt_due_at(meeting_id)
    assert due_at is not None
    assert failed_at + timedelta(seconds=24) <= due_at <= failed_at + timedelta(seconds=36)

    stand.clock.advance(due_at - stand.clock.now() - timedelta(microseconds=1))
    assert not await worker.claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("queued", 1)

    stand.clock.advance(timedelta(microseconds=1))
    assert await worker.claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("done", 2)
    assert stand.next_attempt_due_at(meeting_id) is None


async def test_an_attempt_the_s3_storage_did_not_answer_logs_when_the_next_one_is_due(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    stand.audio.unavailable.add("a")
    meeting_id = await stand.handed_over(track(7, "a"))

    assert await stand.worker(recognizer).claim_and_run_once()

    [failed] = logged_by_the_use_case(logs, "WARNING")
    assert failed["message"] == "the attempt failed: the S3 storage did not answer"
    assert datetime.fromisoformat(str(failed["next_attempt_due_at"])) == (
        stand.next_attempt_due_at(meeting_id)
    )


async def test_the_last_attempt_the_s3_storage_did_not_answer_logs_no_next_one(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    stand.audio.unavailable.add("a")
    meeting_id = await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)
    for _ in range(MOST_ATTEMPTS - 1):
        assert await worker.claim_and_run_once()
        stand.until_the_next_attempt_is_due(meeting_id)

    assert await worker.claim_and_run_once()

    *_, last = logged_by_the_use_case(logs, "WARNING")
    assert last["status"] == "failed"
    assert "next_attempt_due_at" not in last


async def test_the_last_attempt_an_unexpected_error_failed_logs_no_next_one(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(breaks_with=A_BUG))
    meeting_id = await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)
    for _ in range(MOST_ATTEMPTS - 1):
        assert await worker.claim_and_run_once()
        stand.until_the_next_attempt_is_due(meeting_id)

    assert await worker.claim_and_run_once()

    *_, last = logged_by_the_worker(logs, "WARNING")
    assert last["message"] == "transcription failed: its last attempt ended without an outcome"
    assert "next_attempt_due_at" not in last


async def test_a_newer_transcription_is_claimed_while_an_older_one_waits(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    stand.has(recognizer, "b", Speech())
    stand.audio.unavailable.add("a")
    older = await stand.handed_over(track(7, "a"))
    newer = await stand.handed_over(track(8, "b"))
    worker = stand.worker(recognizer)

    assert await worker.claim_and_run_once()
    assert await worker.claim_and_run_once()

    assert stand.row(older)[:2] == ("queued", 1)
    assert stand.row(newer)[:2] == ("done", 1)


async def test_an_unexpected_error_makes_the_next_attempt_wait(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech(breaks_with=A_BUG))
    meeting_id = await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)

    assert await worker.claim_and_run_once()

    assert stand.next_attempt_due_at(meeting_id) is not None
    assert not await worker.claim_and_run_once()


async def test_a_transcription_whose_lease_ran_out_waits_before_the_next_worker_claims_it(
    stand: Stand,
) -> None:
    stalled = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(stalled, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    stalled_step = asyncio.create_task(stand.worker(stalled, pace=STALLED).claim_and_run_once())
    async with running(stalled_step):
        await until_recognizing(stalled, stalled_step)
        stand.clock.advance(PACE.lease)
        next_worker = FakeSpeechRecognizer()
        stand.has(next_worker, "a", Speech())

        assert not await stand.worker(next_worker).claim_and_run_once()
        assert stand.row(meeting_id)[:2] == ("queued", 1)
        assert stand.next_attempt_due_at(meeting_id) is not None

        stalled_step.cancel()
        async with asyncio.timeout(5):
            await asyncio.gather(stalled_step, return_exceptions=True)


async def test_two_workers_do_not_claim_one_transcription_once_its_attempt_is_due(
    stand: Stand,
) -> None:
    first = FakeSpeechRecognizer(hold=asyncio.Event())
    second = FakeSpeechRecognizer(hold=asyncio.Event())
    for recognizer in (first, second):
        stand.has(recognizer, "a", Speech())
    stand.audio.unavailable.add("a")
    meeting_id = await stand.handed_over(track(7, "a"))
    assert await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()
    stand.audio.unavailable.clear()
    due_at = stand.next_attempt_due_at(meeting_id)
    assert due_at is not None
    stand.clock.advance(due_at - stand.clock.now())

    steps = [
        asyncio.create_task(stand.worker(first).claim_and_run_once()),
        asyncio.create_task(stand.worker(second).claim_and_run_once()),
    ]
    async with running(steps[0]), running(steps[1]):
        async with asyncio.timeout(5):
            done, _ = await asyncio.wait(steps, return_when=asyncio.FIRST_COMPLETED)
        assert [step.result() for step in done] == [False]
        for recognizer in (first, second):
            assert recognizer.hold is not None
            recognizer.hold.set()
        async with asyncio.timeout(5):
            claimed = await asyncio.gather(*steps)

    assert sorted(claimed) == [False, True]
    assert stand.row(meeting_id)[:2] == ("done", 2)


async def test_a_transcription_given_back_on_a_stop_is_claimed_again_at_once(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    stop = asyncio.Event()
    running_worker = asyncio.create_task(stand.worker(recognizer).run(stop))
    async with running(running_worker):
        await until_recognizing(recognizer, running_worker)
        stop.set()
        async with asyncio.timeout(5):
            await running_worker
    next_worker = FakeSpeechRecognizer()
    stand.has(next_worker, "a", Speech())

    assert stand.next_attempt_due_at(meeting_id) is None
    assert await stand.worker(next_worker).claim_and_run_once()
    assert stand.row(meeting_id)[:2] == ("done", 1)


async def test_the_audio_of_a_done_transcription_is_deleted_in_the_next_step(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "anna", Speech(phrases=((0, 1, "Grüße"),)))
    stand.has(recognizer, "ben", Speech())
    meeting_id = await stand.handed_over(track(7, "anna"), track(8, "ben"))
    worker = stand.worker(recognizer)

    await worker.claim_and_run_once()
    assert not await worker.claim_and_run_once()

    assert stand.audio.audio == {}
    assert stand.audio_gone(meeting_id)
    assert stand.row(meeting_id)[0] == "done"
    assert [text for *_, text in stand.phrases(meeting_id)] == ["Grüße"]


async def test_audio_once_gone_is_not_deleted_again(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    await stand.handed_over(track(7, "a"))
    worker = stand.worker(recognizer)

    for _ in range(4):
        await worker.claim_and_run_once()

    assert stand.audio.deletes == ["a"]


async def test_the_audio_of_a_failed_transcription_is_deleted_and_a_missing_file_is_no_error(
    stand: Stand,
) -> None:
    stand.audio.audio["ben"] = b"ben"
    meeting_id = await stand.handed_over(track(7, "missing"), track(8, "ben"))
    worker = stand.worker(FakeSpeechRecognizer())

    await worker.claim_and_run_once()
    await worker.claim_and_run_once()

    assert stand.row(meeting_id)[0] == "failed"
    assert stand.audio.audio == {}
    assert stand.audio_gone(meeting_id)


async def test_the_audio_of_a_transcription_failed_by_its_lease_is_deleted(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    with psycopg.connect(stand.database_url) as connection:
        connection.execute(
            "UPDATE transcriptions SET status = 'processing', attempts = %s,"
            " claim_id = gen_random_uuid(), lease_expires_at = %s",
            (MOST_ATTEMPTS, stand.clock.now() - timedelta(seconds=1)),
        )

    await stand.worker(recognizer).claim_and_run_once()

    assert stand.row(meeting_id)[0] == "failed"
    assert stand.audio.audio == {}
    assert stand.audio_gone(meeting_id)


async def test_audio_the_s3_storage_did_not_delete_is_deleted_by_the_next_worker(
    stand: Stand, logs: io.StringIO
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "anna", Speech())
    stand.has(recognizer, "ben", Speech())
    meeting_id = await stand.handed_over(track(7, "anna"), track(8, "ben"))
    worker = stand.worker(recognizer)
    await worker.claim_and_run_once()
    stand.audio.unavailable = {"ben"}

    await worker.claim_and_run_once()

    assert stand.row(meeting_id)[0] == "done"
    assert not stand.audio_gone(meeting_id)
    assert "ben" in stand.audio.audio
    [warning] = [
        line
        for line in map(json.loads, logs.getvalue().splitlines())
        if line["logger"] == "transcript.domain.delete_audio" and line["level"] == "WARNING"
    ]
    assert warning["meeting_id"] == str(meeting_id)
    assert "ben" in warning["cause"]

    stand.audio.unavailable = set()
    await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()

    assert stand.audio.audio == {}
    assert stand.audio_gone(meeting_id)


async def test_audio_left_is_deleted_before_new_work_is_claimed(stand: Stand) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "next", Speech())
    stand.audio.audio["bad"] = b"noise"
    await stand.handed_over(track(7, "bad"))
    await stand.handed_over(track(7, "next"))
    worker = stand.worker(recognizer)
    await worker.claim_and_run_once()

    step = asyncio.ensure_future(worker.claim_and_run_once())
    async with running(step):
        await until_recognizing(recognizer, step)
        assert list(stand.audio.audio) == ["next"]


async def test_new_work_is_claimed_while_the_audio_of_the_last_cannot_be_deleted(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "first", Speech())
    stand.has(recognizer, "second", Speech())
    await stand.handed_over(track(7, "first"))
    second = await stand.handed_over(track(7, "second"))
    worker = stand.worker(recognizer)
    await worker.claim_and_run_once()
    stand.audio.unavailable = {"first"}

    assert await worker.claim_and_run_once()

    assert stand.row(second)[0] == "done"


async def test_audio_that_can_never_be_deleted_keeps_no_other_audio(stand: Stand) -> None:
    keys = ("never", "of the same meeting", "never too", "last")
    stand.audio.audio = dict.fromkeys(keys, b"OggS")
    first = await stand.handed_over(track(7, keys[0]), track(8, keys[1]))
    second = await stand.handed_over(track(7, keys[2]), track(8, keys[3]))
    stand.all_failed()
    stand.audio.unavailable = {"never", "never too"}
    worker = stand.worker(FakeSpeechRecognizer())

    for _ in range(3):
        await worker.claim_and_run_once()

    assert set(stand.audio.audio) == {"never", "never too"}
    assert not stand.audio_gone(first)
    assert not stand.audio_gone(second)

    stand.audio.unavailable = set()
    await worker.claim_and_run_once()

    assert stand.audio.audio == {}
    assert stand.audio_gone(first)
    assert stand.audio_gone(second)


async def test_a_backlog_of_audio_is_deleted_in_rounds_that_let_new_work_through(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer()
    backlog = [track(7, f"old {number}") for number in range(MOST_DELETED_IN_A_ROUND + 1)]
    await stand.handed_over(*backlog)
    stand.all_failed()
    stand.has(recognizer, "new", Speech())
    new = await stand.handed_over(track(7, "new"))
    worker = stand.worker(recognizer)

    await worker.claim_and_run_once()
    assert stand.audio.deletes == [track.key for track in backlog[:-1]]
    assert stand.row(new)[0] == "done"

    await worker.claim_and_run_once()
    assert stand.audio.deletes[MOST_DELETED_IN_A_ROUND:] == [backlog[-1].key, "new"]


async def test_two_workers_deleting_the_same_audio_both_go_on(stand: Stand) -> None:
    stand.audio.audio["a"] = b"OggS"
    meeting_id = await stand.handed_over(track(7, "a"))
    stand.all_failed()
    stand.audio.hold_deletes = asyncio.Barrier(2)
    steps = asyncio.gather(
        *(stand.worker(FakeSpeechRecognizer()).claim_and_run_once() for _ in range(2))
    )
    async with running(steps), asyncio.timeout(5):
        assert await steps == [False, False]

    assert stand.audio.deletes == ["a", "a"]
    assert stand.audio_gone(meeting_id)


async def test_the_audio_of_a_queued_or_processing_transcription_is_never_deleted(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer(hold=asyncio.Event())
    stand.has(recognizer, "processing", Speech())
    stand.has(recognizer, "queued", Speech())
    await stand.handed_over(track(7, "processing"))
    waiting = await stand.handed_over(track(7, "queued"))
    with psycopg.connect(stand.database_url) as connection:
        connection.execute(
            "UPDATE transcriptions SET attempts = 1, next_attempt_due_at = %s"
            " WHERE meeting_id = %s",
            (stand.clock.now() + timedelta(minutes=1), waiting),
        )
    step = asyncio.ensure_future(stand.worker(recognizer).claim_and_run_once())
    async with running(step):
        await until_recognizing(recognizer, step)

        assert not await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()

        assert stand.audio.deletes == []


async def test_a_transcription_failed_at_the_hand_over_has_no_audio_to_delete(
    stand: Stand,
) -> None:
    meeting_id = await stand.handed_over(lost=frozenset({UserId(7)}))

    await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()

    assert stand.row(meeting_id)[0] == "failed"
    assert stand.audio.deletes == []


async def test_a_worker_told_to_stop_while_it_deletes_audio_leaves_it_to_the_next_worker(
    stand: Stand,
) -> None:
    recognizer = FakeSpeechRecognizer()
    stand.has(recognizer, "a", Speech())
    meeting_id = await stand.handed_over(track(7, "a"))
    stand.audio.hold_deletes = asyncio.Event()
    stop = asyncio.Event()
    running_worker = asyncio.create_task(stand.worker(recognizer).run(stop))
    async with running(running_worker):
        async with asyncio.timeout(5):
            await stand.audio.deleting.wait()
            stop.set()
            await running_worker
    assert stand.row(meeting_id)[0] == "done"
    assert not stand.audio_gone(meeting_id)

    stand.audio.hold_deletes = None
    await stand.worker(FakeSpeechRecognizer()).claim_and_run_once()

    assert stand.audio.audio == {}
    assert stand.audio_gone(meeting_id)
