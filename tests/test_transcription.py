import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from transcript.domain.phrase import Phrase
from transcript.domain.recording import EmptyRecordingError, Language, Recording, Track, UserId
from transcript.domain.transcription import (
    MOST_ATTEMPTS,
    QUEUED_UNTRIED,
    AttemptNotDueError,
    LeaseNotExpiredError,
    RecognizedBy,
    Transcription,
    TranscriptionIsFinalError,
    TranscriptionNotProcessingError,
    TranscriptionNotQueuedError,
    TranscriptionStatus,
    wait_before_next_attempt,
)

A_TRACK = Track(
    user_id=UserId(7),
    key="recordings/meeting/TR_one.ogg",
    started_at=datetime(2026, 12, 1, tzinfo=UTC),
)


def recording_of(*, tracks: tuple[Track, ...], lost_user_ids: frozenset[UserId]) -> Recording:
    return Recording(
        meeting_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        language=Language.UKRAINIAN,
        tracks=tracks,
        lost_user_ids=lost_user_ids,
    )


def test_a_recording_with_a_track_and_no_lost_user_is_a_recording() -> None:
    recording = recording_of(tracks=(A_TRACK,), lost_user_ids=frozenset())

    assert recording.tracks == (A_TRACK,)


def test_a_recording_whose_every_track_was_lost_is_a_recording() -> None:
    recording = recording_of(tracks=(), lost_user_ids=frozenset({UserId(7)}))

    assert recording.lost_user_ids == {7}


def test_a_recording_with_neither_a_track_nor_a_lost_user_is_refused() -> None:
    with pytest.raises(EmptyRecordingError):
        recording_of(tracks=(), lost_user_ids=frozenset())


def test_a_transcription_of_a_recording_with_a_track_is_queued() -> None:
    recording = recording_of(tracks=(A_TRACK,), lost_user_ids=frozenset({UserId(8)}))

    transcription = Transcription.of(recording)

    assert transcription.status is TranscriptionStatus.QUEUED
    assert transcription.recording == recording


def test_a_transcription_of_a_recording_whose_every_track_was_lost_is_failed_at_once() -> None:
    transcription = Transcription.of(recording_of(tracks=(), lost_user_ids=frozenset({UserId(7)})))

    assert transcription.status is TranscriptionStatus.FAILED


def test_two_transcriptions_have_two_ids() -> None:
    recording = recording_of(tracks=(A_TRACK,), lost_user_ids=frozenset())

    assert Transcription.of(recording).id != Transcription.of(recording).id


def test_a_queued_transcription_fails() -> None:
    transcription = Transcription.of(recording_of(tracks=(A_TRACK,), lost_user_ids=frozenset()))

    transcription.fail(now=NOW)

    assert transcription.status is TranscriptionStatus.FAILED
    assert transcription.finished_at == NOW


def test_a_failed_transcription_does_not_fail_again() -> None:
    transcription = Transcription.of(recording_of(tracks=(), lost_user_ids=frozenset({UserId(7)})))

    with pytest.raises(TranscriptionIsFinalError):
        transcription.fail(now=NOW)

    assert transcription.status is TranscriptionStatus.FAILED


NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
LEASE = timedelta(minutes=5)
MODEL = RecognizedBy(
    model="tiny",
    revision="d90ca5fe260221311c53c58e660288d3deb8d356",
    engine="faster-whisper 1.2.1 ctranslate2 4.9.1 cpu int8",
)


def a_queued_transcription() -> Transcription:
    return Transcription.of(recording_of(tracks=(A_TRACK,), lost_user_ids=frozenset()))


def a_claimed_transcription(*, attempts_before: int = 0) -> Transcription:
    transcription = a_queued_transcription()
    for _ in range(attempts_before):
        transcription.claim_for(now=due_or_now(transcription), lease=LEASE)
        transcription.fail_attempt(now=NOW)
    transcription.claim_for(now=due_or_now(transcription), lease=LEASE)
    return transcription


def due_or_now(transcription: Transcription) -> datetime:
    return transcription.next_attempt_due_at or NOW


def a_phrase() -> Phrase:
    return Phrase(
        user_id=UserId(7), started_at=NOW, ended_at=NOW + timedelta(seconds=2), text="Hallo"
    )


def test_a_queued_transcription_is_claimed_for_an_attempt_held_until_its_lease_runs_out() -> None:
    transcription = a_queued_transcription()

    claim = transcription.claim_for(now=NOW, lease=LEASE)

    assert transcription.status is TranscriptionStatus.PROCESSING
    assert transcription.attempts == 1
    assert transcription.claim == claim
    assert claim.lease_expires_at == NOW + LEASE


def test_two_claims_of_one_transcription_have_two_ids() -> None:
    transcription = a_claimed_transcription()
    first = transcription.claim
    transcription.fail_attempt(now=NOW)

    second = transcription.claim_for(now=due_or_now(transcription), lease=LEASE)

    assert first is not None
    assert second.id != first.id


@pytest.mark.parametrize(
    ("transcription", "refusal"),
    [
        pytest.param(a_claimed_transcription, TranscriptionNotQueuedError, id="processing"),
        pytest.param(
            lambda: Transcription.of(recording_of(tracks=(), lost_user_ids=frozenset({UserId(7)}))),
            TranscriptionIsFinalError,
            id="failed",
        ),
    ],
)
def test_a_transcription_that_is_not_queued_is_not_claimed(
    transcription: Callable[[], Transcription], refusal: type[Exception]
) -> None:
    refused = transcription()
    status = refused.status

    with pytest.raises(refusal):
        refused.claim_for(now=NOW, lease=LEASE)

    assert refused.status is status


def test_a_renewed_lease_runs_from_the_renewal() -> None:
    transcription = a_claimed_transcription()
    claim = transcription.claim
    later = NOW + timedelta(minutes=1)

    transcription.renew_lease(now=later, lease=LEASE)

    assert transcription.claim is not None
    assert claim is not None
    assert transcription.claim.id == claim.id
    assert transcription.claim.lease_expires_at == later + LEASE


def test_the_lease_of_a_queued_transcription_is_not_renewed() -> None:
    with pytest.raises(TranscriptionNotProcessingError):
        a_queued_transcription().renew_lease(now=NOW, lease=LEASE)


def test_a_processing_transcription_finishes_done_with_its_language_phrases_and_model() -> None:
    transcription = a_claimed_transcription()
    finished_at = NOW + timedelta(minutes=3)

    transcription.finish(
        language=Language.GERMAN, phrases=(a_phrase(),), recognized_by=MODEL, now=finished_at
    )

    assert transcription.status is TranscriptionStatus.DONE
    assert transcription.transcript_language is Language.GERMAN
    assert transcription.phrases == (a_phrase(),)
    assert transcription.finished_at == finished_at
    assert transcription.recognized_by == MODEL
    assert transcription.claim is None


def test_a_queued_transcription_does_not_finish() -> None:
    transcription = a_queued_transcription()

    with pytest.raises(TranscriptionNotProcessingError):
        transcription.finish(language=Language.GERMAN, phrases=(), recognized_by=MODEL, now=NOW)

    assert transcription.status is TranscriptionStatus.QUEUED


@pytest.mark.parametrize("attempts_before", [0, 1])
def test_a_failed_attempt_before_the_last_queues_the_transcription_again(
    attempts_before: int,
) -> None:
    transcription = a_claimed_transcription(attempts_before=attempts_before)

    transcription.fail_attempt(now=NOW)

    assert transcription.status is TranscriptionStatus.QUEUED
    assert transcription.attempts == attempts_before + 1
    assert transcription.claim is None


def test_a_failure_of_the_third_attempt_fails_the_transcription() -> None:
    transcription = a_claimed_transcription(attempts_before=MOST_ATTEMPTS - 1)

    transcription.fail_attempt(now=NOW)

    assert MOST_ATTEMPTS == 3
    assert transcription.status is TranscriptionStatus.FAILED
    assert transcription.attempts == 3
    assert transcription.finished_at == NOW


def test_an_attempt_of_a_queued_transcription_does_not_fail() -> None:
    with pytest.raises(TranscriptionNotProcessingError):
        a_queued_transcription().fail_attempt(now=NOW)


def test_a_lease_that_ran_out_counts_as_a_failed_attempt() -> None:
    transcription = a_claimed_transcription()

    transcription.lease_ran_out(now=NOW + LEASE)

    assert transcription.status is TranscriptionStatus.QUEUED
    assert transcription.attempts == 1
    assert transcription.finished_at is None


def test_a_lease_that_ran_out_on_the_third_attempt_fails_the_transcription() -> None:
    transcription = a_claimed_transcription(attempts_before=2)
    claim = transcription.claim
    assert claim is not None

    transcription.lease_ran_out(now=claim.lease_expires_at)

    assert transcription.status is TranscriptionStatus.FAILED
    assert transcription.finished_at == claim.lease_expires_at


def test_a_lease_that_has_not_run_out_does_not_put_the_transcription_back() -> None:
    transcription = a_claimed_transcription()

    with pytest.raises(LeaseNotExpiredError):
        transcription.lease_ran_out(now=NOW + LEASE - timedelta(microseconds=1))

    assert transcription.status is TranscriptionStatus.PROCESSING


def test_a_released_transcription_is_queued_and_its_attempt_does_not_count() -> None:
    transcription = a_claimed_transcription(attempts_before=1)

    transcription.release()

    assert transcription.status is TranscriptionStatus.QUEUED
    assert transcription.attempts == 1
    assert transcription.claim is None


def test_a_queued_transcription_is_not_released() -> None:
    with pytest.raises(TranscriptionNotProcessingError):
        a_queued_transcription().release()


def test_a_processing_transcription_fails() -> None:
    transcription = a_claimed_transcription()

    transcription.fail(now=NOW)

    assert transcription.status is TranscriptionStatus.FAILED
    assert transcription.claim is None
    assert transcription.finished_at == NOW


def done_transcription() -> Transcription:
    transcription = a_claimed_transcription()
    transcription.finish(language=None, phrases=(), recognized_by=MODEL, now=NOW)
    return transcription


def failed_transcription() -> Transcription:
    return Transcription.of(recording_of(tracks=(), lost_user_ids=frozenset({UserId(7)})))


@pytest.mark.parametrize("final", [done_transcription, failed_transcription])
@pytest.mark.parametrize(
    "transition",
    [
        pytest.param(lambda t: t.claim_for(now=NOW, lease=LEASE), id="claim"),
        pytest.param(lambda t: t.renew_lease(now=NOW, lease=LEASE), id="renew"),
        pytest.param(
            lambda t: t.finish(language=None, phrases=(), recognized_by=MODEL, now=NOW), id="finish"
        ),
        pytest.param(lambda t: t.fail_attempt(now=NOW), id="fail an attempt"),
        pytest.param(lambda t: t.lease_ran_out(now=NOW + LEASE), id="lease ran out"),
        pytest.param(lambda t: t.release(), id="release"),
        pytest.param(lambda t: t.fail(now=NOW), id="fail"),
    ],
)
def test_no_transition_leaves_a_final_status(
    final: Callable[[], Transcription], transition: Callable[[Transcription], object]
) -> None:
    transcription = final()
    status = transcription.status

    with pytest.raises(TranscriptionIsFinalError):
        transition(transcription)

    assert transcription.status is status


def within_the_spread_of(wait: timedelta) -> tuple[timedelta, timedelta]:
    return wait * 0.8, wait * 1.2


@pytest.mark.parametrize(
    ("attempts_before", "wait"),
    [
        pytest.param(0, timedelta(seconds=30), id="after the first attempt, about 30 s"),
        pytest.param(1, timedelta(minutes=2), id="after the second attempt, about 2 min"),
    ],
)
def test_a_failed_attempt_before_the_last_makes_the_next_one_wait(
    attempts_before: int, wait: timedelta
) -> None:
    transcription = a_claimed_transcription(attempts_before=attempts_before)

    transcription.fail_attempt(now=NOW)

    due_at = transcription.next_attempt_due_at
    assert due_at is not None
    shortest, longest = within_the_spread_of(wait)
    assert NOW + shortest <= due_at <= NOW + longest


def test_a_failure_of_the_last_attempt_leaves_no_attempt_due() -> None:
    transcription = a_claimed_transcription(attempts_before=MOST_ATTEMPTS - 1)

    transcription.fail_attempt(now=NOW)

    assert transcription.status is TranscriptionStatus.FAILED
    assert transcription.next_attempt_due_at is None


def test_a_lease_that_ran_out_makes_the_next_attempt_wait_from_when_it_is_put_back() -> None:
    transcription = a_claimed_transcription()
    put_back_at = NOW + LEASE + timedelta(minutes=5)

    transcription.lease_ran_out(now=put_back_at)

    due_at = transcription.next_attempt_due_at
    assert due_at is not None
    shortest, longest = within_the_spread_of(timedelta(seconds=30))
    assert put_back_at + shortest <= due_at <= put_back_at + longest


def test_a_new_transcription_may_be_claimed_at_once() -> None:
    assert a_queued_transcription().next_attempt_due_at is None


def test_a_released_transcription_may_be_claimed_again_at_once() -> None:
    transcription = a_claimed_transcription(attempts_before=1)

    transcription.release()

    assert transcription.next_attempt_due_at is None
    transcription.claim_for(now=NOW, lease=LEASE)


def test_a_transcription_is_not_claimed_before_its_next_attempt_is_due() -> None:
    transcription = a_claimed_transcription()
    transcription.fail_attempt(now=NOW)
    due_at = transcription.next_attempt_due_at
    assert due_at is not None

    with pytest.raises(AttemptNotDueError):
        transcription.claim_for(now=due_at - timedelta(microseconds=1), lease=LEASE)

    assert transcription.status is TranscriptionStatus.QUEUED


def test_a_transcription_is_claimed_once_its_next_attempt_is_due() -> None:
    transcription = a_claimed_transcription()
    transcription.fail_attempt(now=NOW)
    due_at = transcription.next_attempt_due_at
    assert due_at is not None

    transcription.claim_for(now=due_at, lease=LEASE)

    assert transcription.status is TranscriptionStatus.PROCESSING
    assert transcription.next_attempt_due_at is None


def test_transcriptions_that_fail_together_spread_their_next_attempts() -> None:
    waits = {
        wait_before_next_attempt(uuid.UUID(int=index * 7919 << 64), after_attempt=1)
        for index in range(200)
    }

    shortest, longest = within_the_spread_of(timedelta(seconds=30))
    assert all(shortest <= wait <= longest for wait in waits)
    assert max(waits) - min(waits) > timedelta(seconds=10)


def test_one_transcription_waits_the_same_whenever_its_wait_is_asked() -> None:
    transcription_id = uuid.uuid4()

    assert wait_before_next_attempt(transcription_id, after_attempt=2) == wait_before_next_attempt(
        transcription_id, after_attempt=2
    )


def test_a_progress_read_back_keeps_when_the_next_attempt_is_due() -> None:
    due_at = NOW + timedelta(seconds=30)
    transcription = Transcription(
        transcription_id=uuid.uuid4(),
        recording=recording_of(tracks=(A_TRACK,), lost_user_ids=frozenset()),
        progress=replace(QUEUED_UNTRIED, attempts=1, next_attempt_due_at=due_at),
        handed_over_at=NOW,
    )

    with pytest.raises(AttemptNotDueError):
        transcription.claim_for(now=NOW, lease=LEASE)
