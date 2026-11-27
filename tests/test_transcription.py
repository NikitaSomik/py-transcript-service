import uuid
from datetime import UTC, datetime

import pytest

from transcript.domain.recording import EmptyRecordingError, Language, Recording, Track, UserId
from transcript.domain.transcription import (
    Transcription,
    TranscriptionIsFinalError,
    TranscriptionStatus,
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

    transcription.fail()

    assert transcription.status is TranscriptionStatus.FAILED


def test_a_failed_transcription_does_not_fail_again() -> None:
    transcription = Transcription.of(recording_of(tracks=(), lost_user_ids=frozenset({UserId(7)})))

    with pytest.raises(TranscriptionIsFinalError):
        transcription.fail()

    assert transcription.status is TranscriptionStatus.FAILED
