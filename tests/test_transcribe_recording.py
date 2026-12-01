import uuid
from datetime import UTC, datetime, timedelta

import pytest

from tests.fakes import FakeAudioStore, FakeClock, FakeSpeechRecognizer, Speech
from transcript.domain.phrase import Phrase
from transcript.domain.recording import Language, Recording, Track, UserId
from transcript.domain.transcribe_recording import (
    LARGEST_TRACK_BYTES,
    LONGEST_TRACK,
    ClaimLostError,
    Recognition,
    RecognizedPhrase,
    TranscribeRecording,
    TranscriptionQueueUnavailableError,
    language_of_transcript,
    merged_phrases,
)
from transcript.domain.transcription import Claim, Transcription, TranscriptionStatus

pytestmark = pytest.mark.anyio

MEETING_STARTED = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 1, 11, 0, tzinfo=UTC)
LEASE = timedelta(minutes=5)


def track(user_id: int, key: str, *, started_after_seconds: float = 0) -> Track:
    return Track(
        user_id=UserId(user_id),
        key=key,
        started_at=MEETING_STARTED + timedelta(seconds=started_after_seconds),
    )


def recognition(
    *phrases: tuple[float, float, str], language: Language = Language.ENGLISH
) -> Recognition:
    return Recognition(
        language=language,
        phrases=tuple(
            RecognizedPhrase(start=timedelta(seconds=start), end=timedelta(seconds=end), text=text)
            for start, end, text in phrases
        ),
    )


def at(seconds: float) -> datetime:
    return MEETING_STARTED + timedelta(seconds=seconds)


class QueueOfSaves:
    """The transcriptions as the use case sees them: it only saves what became of one."""

    def __init__(self) -> None:
        self.saved: list[tuple[TranscriptionStatus, Claim]] = []
        self.refuse_with: Exception | None = None

    async def save(self, transcription: Transcription, *, claimed_as: Claim) -> None:
        if self.refuse_with is not None:
            raise self.refuse_with
        self.saved.append((transcription.status, claimed_as))


class Stand:
    def __init__(self) -> None:
        self.queue = QueueOfSaves()
        self.audio = FakeAudioStore()
        self.recognizer = FakeSpeechRecognizer()
        self.use_case = TranscribeRecording(
            transcriptions=self.queue,
            audio_store=self.audio,
            recognizer=self.recognizer,
            clock=FakeClock(NOW),
        )

    def has(self, key: str, speech: Speech) -> None:
        self.audio.audio[key] = key.encode()
        self.recognizer.speech[key.encode()] = speech


def claimed(
    *tracks: Track, language: Language | None = None, attempts_before: int = 0
) -> Transcription:
    transcription = Transcription.of(
        Recording(
            meeting_id=uuid.uuid4(),
            workspace_id=uuid.uuid4(),
            language=language,
            tracks=tracks,
            lost_user_ids=frozenset(),
        )
    )
    for _ in range(attempts_before):
        transcription.claim_for(now=transcription.next_attempt_due_at or NOW, lease=LEASE)
        transcription.fail_attempt(now=NOW)
    transcription.claim_for(now=transcription.next_attempt_due_at or NOW, lease=LEASE)
    return transcription


def test_phrases_of_two_tracks_are_merged_in_the_order_they_started_in_the_meetings_time() -> None:
    anna = track(7, "a", started_after_seconds=0)
    ben = track(8, "b", started_after_seconds=10)

    merged = merged_phrases(
        [
            (anna, recognition((1.0, 2.5, "Hallo"), (12.0, 13.0, "Ja"))),
            (ben, recognition((0.5, 1.5, "Guten Tag"))),
        ]
    )

    assert merged == (
        Phrase(user_id=UserId(7), started_at=at(1.0), ended_at=at(2.5), text="Hallo"),
        Phrase(user_id=UserId(8), started_at=at(10.5), ended_at=at(11.5), text="Guten Tag"),
        Phrase(user_id=UserId(7), started_at=at(12.0), ended_at=at(13.0), text="Ja"),
    )


def test_two_tracks_of_one_user_both_count() -> None:
    first = track(7, "first", started_after_seconds=0)
    again = track(7, "again", started_after_seconds=60)

    merged = merged_phrases(
        [(first, recognition((1, 2, "Bin weg"))), (again, recognition((1, 2, "Wieder da")))]
    )

    assert [(phrase.user_id, phrase.text) for phrase in merged] == [
        (7, "Bin weg"),
        (7, "Wieder da"),
    ]


def test_a_silent_track_adds_no_phrase() -> None:
    merged = merged_phrases(
        [(track(7, "a"), recognition((1, 2, "Hallo"))), (track(8, "b"), recognition())]
    )

    assert [phrase.user_id for phrase in merged] == [7]


def test_the_transcript_takes_the_chosen_language() -> None:
    recognized = [(track(7, "a"), recognition((0, 30, "…"), language=Language.GERMAN))]

    assert language_of_transcript(Language.UKRAINIAN, recognized) is Language.UKRAINIAN


def test_without_a_chosen_language_the_transcript_takes_that_of_the_track_with_most_speech() -> (
    None
):
    recognized = [
        (track(7, "a"), recognition((0, 5, "…"), (6, 10, "…"), language=Language.ENGLISH)),
        (track(8, "b"), recognition((0, 9.5, "…"), language=Language.GERMAN)),
        (track(9, "c"), recognition((0, 6, "…"), (7, 11, "…"), language=Language.UKRAINIAN)),
    ]

    assert language_of_transcript(None, recognized) is Language.UKRAINIAN


def test_on_a_tie_of_speech_the_transcript_takes_the_language_of_the_earlier_track() -> None:
    recognized = [
        (
            track(7, "a", started_after_seconds=30),
            recognition((0, 5, "…"), language=Language.GERMAN),
        ),
        (
            track(8, "b", started_after_seconds=10),
            recognition((0, 5, "…"), language=Language.ENGLISH),
        ),
    ]

    assert language_of_transcript(None, recognized) is Language.ENGLISH


def test_without_a_chosen_language_and_without_speech_the_transcript_has_no_language() -> None:
    recognized = [(track(7, "a"), recognition(language=Language.GERMAN))]

    assert language_of_transcript(None, recognized) is None


async def test_a_claimed_transcription_is_done_with_the_phrases_of_every_track() -> None:
    stand = Stand()
    stand.has("a", Speech(phrases=((1, 2, "Hello"),)))
    stand.has("b", Speech(phrases=((0, 1, "Hi"),)))
    transcription = claimed(track(7, "a"), track(8, "b", started_after_seconds=5))
    claim = transcription.claim

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.DONE
    assert transcription.status is TranscriptionStatus.DONE
    assert [(phrase.user_id, phrase.text) for phrase in transcription.phrases] == [
        (7, "Hello"),
        (8, "Hi"),
    ]
    assert transcription.finished_at == NOW
    assert transcription.recognized_by == stand.recognizer.recognized_by
    assert stand.queue.saved == [(TranscriptionStatus.DONE, claim)]


async def test_with_a_language_every_track_is_recognized_in_it() -> None:
    stand = Stand()
    stand.has("a", Speech(language=Language.ENGLISH, phrases=((0, 1, "…"),)))
    stand.has("b", Speech(language=Language.GERMAN, phrases=((0, 1, "…"),)))

    await stand.use_case.handle(claimed(track(7, "a"), track(8, "b"), language=Language.UKRAINIAN))

    assert stand.recognizer.asked == [(b"a", Language.UKRAINIAN), (b"b", Language.UKRAINIAN)]


async def test_without_a_language_each_track_is_detected_by_itself() -> None:
    stand = Stand()
    stand.has("a", Speech(language=Language.ENGLISH, phrases=((0, 1, "…"),)))
    stand.has("b", Speech(language=Language.GERMAN, phrases=((0, 9, "…"),)))
    transcription = claimed(track(7, "a"), track(8, "b"))

    await stand.use_case.handle(transcription)

    assert stand.recognizer.asked == [(b"a", None), (b"b", None)]
    assert transcription.transcript_language is Language.GERMAN


async def test_every_track_silent_is_done_with_no_phrases() -> None:
    stand = Stand()
    stand.has("a", Speech())
    stand.has("b", Speech())
    transcription = claimed(track(7, "a"), track(8, "b"))

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.DONE
    assert transcription.phrases == ()
    assert transcription.transcript_language is None


async def test_a_track_of_the_longest_a_meeting_lasts_is_transcribed() -> None:
    stand = Stand()
    stand.has("a", Speech(duration=LONGEST_TRACK, phrases=((0, 1, "…"),)))

    outcome = await stand.use_case.handle(claimed(track(7, "a")))

    assert timedelta(minutes=240) == LONGEST_TRACK
    assert outcome.status is TranscriptionStatus.DONE


async def test_a_track_longer_than_a_meeting_lasts_fails_the_transcription_unrecognized() -> None:
    stand = Stand()
    stand.has("a", Speech(phrases=((0, 1, "…"),)))
    stand.has("b", Speech(duration=LONGEST_TRACK + timedelta(seconds=1)))
    transcription = claimed(track(7, "a"), track(8, "b"))

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.FAILED
    assert stand.recognizer.asked == [(b"a", None)]
    assert stand.queue.saved[0][0] is TranscriptionStatus.FAILED


async def test_a_track_is_read_up_to_the_size_of_the_longest_a_meeting_lasts() -> None:
    stand = Stand()
    stand.has("a", Speech(phrases=((0, 1, "…"),)))

    outcome = await stand.use_case.handle(claimed(track(7, "a")))

    assert stand.audio.bounds == [LARGEST_TRACK_BYTES]
    assert LARGEST_TRACK_BYTES == 240 * 60 * 128_000 // 8
    assert outcome.status is TranscriptionStatus.DONE


async def test_a_file_larger_than_the_longest_track_fails_on_its_first_attempt() -> None:
    stand = Stand()
    stand.has("a", Speech(phrases=((0, 1, "…"),)))
    stand.audio.too_large.add("a")
    transcription = claimed(track(7, "a"))

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.FAILED
    assert transcription.attempts == 1
    assert stand.recognizer.asked == []


async def test_a_missing_file_fails_the_transcription_on_its_first_attempt() -> None:
    stand = Stand()
    transcription = claimed(track(7, "gone"))

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.FAILED
    assert transcription.attempts == 1


async def test_a_file_that_cannot_be_decoded_fails_the_transcription_on_its_first_attempt() -> None:
    stand = Stand()
    stand.audio.audio["noise"] = b"not audio"
    transcription = claimed(track(7, "noise"))

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.FAILED
    assert transcription.attempts == 1


async def test_the_s3_storage_not_answering_queues_the_transcription_again() -> None:
    stand = Stand()
    stand.has("a", Speech())
    stand.audio.unavailable.add("a")
    transcription = claimed(track(7, "a"))

    outcome = await stand.use_case.handle(transcription)

    assert outcome.status is TranscriptionStatus.QUEUED
    assert stand.queue.saved[0][0] is TranscriptionStatus.QUEUED


async def test_the_s3_storage_not_answering_a_third_time_fails_the_transcription() -> None:
    stand = Stand()
    stand.has("a", Speech())
    stand.audio.unavailable.add("a")

    outcome = await stand.use_case.handle(claimed(track(7, "a"), attempts_before=2))

    assert outcome.status is TranscriptionStatus.FAILED


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(ClaimLostError(uuid.uuid4()), id="claim lost"),
        pytest.param(
            TranscriptionQueueUnavailableError(operation="save", waited_seconds=1, cause="down"),
            id="postgresql down",
        ),
    ],
)
async def test_a_save_that_is_refused_reaches_the_worker(refusal: Exception) -> None:
    stand = Stand()
    stand.has("a", Speech())
    stand.queue.refuse_with = refusal

    with pytest.raises(type(refusal)):
        await stand.use_case.handle(claimed(track(7, "a")))


async def test_the_outcome_counts_the_audio_of_every_track() -> None:
    stand = Stand()
    stand.has("a", Speech(duration=timedelta(minutes=2)))
    stand.has("b", Speech(duration=timedelta(minutes=3)))

    outcome = await stand.use_case.handle(claimed(track(7, "a"), track(8, "b")))

    assert outcome.audio == timedelta(minutes=5)
