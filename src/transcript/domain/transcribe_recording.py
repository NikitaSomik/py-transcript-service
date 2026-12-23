import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from transcript.domain.phrase import Phrase
from transcript.domain.recording import Language, Track
from transcript.domain.transcription import (
    Claim,
    RecognizedBy,
    Transcription,
    TranscriptionNotProcessingError,
    TranscriptionStatus,
)

logger = logging.getLogger(__name__)

LONGEST_TRACK = timedelta(minutes=240)
"""Longer than any meeting can last: a track past it is not a meeting's, and decoding it could
take more memory than the worker has."""

LARGEST_TRACK_BYTES = int(LONGEST_TRACK.total_seconds() * 128_000 / 8)
"""The longest track at 128 kbit/s, four times the bitrate of speech in Opus: a file past it is
refused before it is read into memory."""


class AudioMissingError(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(f"no audio under the key {key}")
        self.key = key


class AudioTooLargeError(Exception):
    def __init__(self, *, key: str, size: int) -> None:
        super().__init__(
            f"the audio under the key {key} is {size} bytes, more than {LARGEST_TRACK_BYTES}"
        )
        self.key = key
        self.size = size


class AudioStoreUnavailableError(Exception):
    """The S3 storage did not answer, or answered with an error that may pass."""

    def __init__(self, *, operation: str, key: str, waited_seconds: float, cause: str) -> None:
        super().__init__(
            f"{operation} the audio under the key {key}, after {waited_seconds:.3f}s: {cause}"
        )
        self.operation = operation
        self.key = key
        self.waited_seconds = waited_seconds
        self.cause = cause


class UndecodableAudioError(Exception):
    def __init__(self, cause: str) -> None:
        super().__init__(f"the audio cannot be decoded: {cause}")
        self.cause = cause


class TrackTooLongError(Exception):
    def __init__(self, *, key: str, duration: timedelta) -> None:
        super().__init__(f"the track {key} lasts {duration}, longer than {LONGEST_TRACK}")
        self.key = key
        self.duration = duration


class ClaimLostError(Exception):
    """The transcription is no longer held by this claim: its lease ran out and it was put
    back, or another worker holds it now."""

    def __init__(self, claim_id: UUID) -> None:
        super().__init__(f"claim {claim_id} no longer holds its transcription")
        self.claim_id = claim_id


class TranscriptionQueueUnavailableError(Exception):
    """The transcriptions did not answer within the time they are given; nothing changed."""

    def __init__(self, *, operation: str, waited_seconds: float, cause: str) -> None:
        super().__init__(f"{operation}, after {waited_seconds:.3f}s: {cause}")
        self.operation = operation
        self.waited_seconds = waited_seconds
        self.cause = cause


class AudioStore(Protocol):
    async def read(self, key: str, *, at_most_bytes: int) -> bytes:
        """The audio under the key; raise `AudioMissingError` when there is none,
        `AudioTooLargeError` when it is larger than `at_most_bytes`, without reading it, and
        `AudioStoreUnavailableError` when the S3 storage does not answer."""
        ...

    async def delete(self, key: str) -> None:
        """Delete the audio under the key; none there is not an error. Raise
        `AudioStoreUnavailableError` when the S3 storage does not answer."""
        ...


@dataclass(frozen=True, kw_only=True)
class RecognizedPhrase:
    """A phrase as the recognizer finds it, its start and end counted from the start of its
    track."""

    start: timedelta
    end: timedelta
    text: str


@dataclass(frozen=True, kw_only=True)
class Recognition:
    """The phrases of one track, and the language they were recognized in; none when the
    track holds no sound to detect one from."""

    language: Language | None
    phrases: tuple[RecognizedPhrase, ...]

    @property
    def speech(self) -> timedelta:
        return sum((phrase.end - phrase.start for phrase in self.phrases), timedelta())


class SpeechRecognizer(Protocol):
    @property
    def recognized_by(self) -> RecognizedBy:
        """What a transcript it recognizes records as having recognized it."""
        ...

    async def duration_of(self, audio: bytes) -> timedelta:
        """How long the audio lasts, without decoding it; raise `UndecodableAudioError` when
        it is not audio the recognizer reads."""
        ...

    async def recognize(self, audio: bytes, language: Language | None) -> Recognition:
        """The phrases of the audio in the language, or, with none, in the language among
        Transcript's that the audio is most likely in; raise `UndecodableAudioError` when it
        is not audio the recognizer reads."""
        ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class Transcriptions(Protocol):
    async def save(self, transcription: Transcription, *, claimed_as: Claim) -> None:
        """Store what became of the claimed transcription, its phrases with `done` in one
        transaction; raise `ClaimLostError` when the claim no longer holds it, and
        `TranscriptionQueueUnavailableError` when the transcriptions do not answer."""
        ...


@dataclass(frozen=True, kw_only=True)
class TranscriptionOutcome:
    """What one attempt came to, for the worker's metrics."""

    status: TranscriptionStatus
    audio: timedelta
    recognition_seconds: float
    handed_over_at: datetime | None
    finished_at: datetime | None


def merged_phrases(recognized: list[tuple[Track, Recognition]]) -> tuple[Phrase, ...]:
    """The phrases of all tracks in the meeting's time, in the order they started; phrases
    that start together keep the order of their tracks."""
    phrases = [
        Phrase(
            user_id=track.user_id,
            started_at=track.started_at + phrase.start,
            ended_at=track.started_at + phrase.end,
            text=phrase.text,
        )
        for track, recognition in recognized
        for phrase in recognition.phrases
    ]
    return tuple(sorted(phrases, key=lambda phrase: phrase.started_at))


def language_of_transcript(
    chosen: Language | None, recognized: list[tuple[Track, Recognition]]
) -> Language | None:
    """The language the creator chose; with none, the language of the track with the most
    speech, the one that started first on a tie; with none chosen and no speech, none."""
    if chosen is not None:
        return chosen
    spoken = [(track, recognition) for track, recognition in recognized if recognition.speech]
    if not spoken:
        return None
    _, most_speech = min(
        spoken, key=lambda pair: (-pair[1].speech.total_seconds(), pair[0].started_at)
    )
    return most_speech.language


class TranscribeRecording:
    """Recognize every track of a claimed transcription and store its transcript, or what
    else the attempt came to, and log it."""

    def __init__(
        self,
        *,
        transcriptions: Transcriptions,
        audio_store: AudioStore,
        recognizer: SpeechRecognizer,
        clock: Clock,
    ) -> None:
        self._transcriptions = transcriptions
        self._audio_store = audio_store
        self._recognizer = recognizer
        self._clock = clock

    async def handle(self, transcription: Transcription) -> TranscriptionOutcome:
        claim = transcription.claim
        if claim is None:
            raise TranscriptionNotProcessingError(transcription.id, transcription.status)
        started = time.perf_counter()
        recording = transcription.recording
        recognized: list[tuple[Track, Recognition]] = []
        audio = timedelta()
        recognition_seconds = 0.0
        log: dict[str, object] = {
            "transcription_id": transcription.id,
            "meeting_id": recording.meeting_id,
        }
        try:
            for track in recording.tracks:
                recognition, duration, seconds = await self._recognized(track, recording.language)
                recognized.append((track, recognition))
                audio += duration
                recognition_seconds += seconds
        except (
            AudioMissingError,
            AudioTooLargeError,
            UndecodableAudioError,
            TrackTooLongError,
        ) as unreadable:
            transcription.fail()
            level, message = logging.WARNING, "transcription failed: a track cannot be transcribed"
            log["cause"] = str(unreadable)
        except AudioStoreUnavailableError as unavailable:
            transcription.fail_attempt(now=self._clock.now())
            level, message = logging.WARNING, "the attempt failed: the S3 storage did not answer"
            log["cause"] = str(unavailable)
        else:
            transcription.finish(
                language=language_of_transcript(recording.language, recognized),
                phrases=merged_phrases(recognized),
                recognized_by=self._recognizer.recognized_by,
                now=self._clock.now(),
            )
            level, message = logging.INFO, "transcription done"
            log["phrases"] = len(transcription.phrases)
        await self._transcriptions.save(transcription, claimed_as=claim)
        if transcription.status is TranscriptionStatus.QUEUED:
            log["next_attempt_due_at"] = transcription.next_attempt_due_at
        logger.log(
            level,
            message,
            extra={
                **log,
                "status": transcription.status,
                "attempts": transcription.attempts,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            },
        )
        return TranscriptionOutcome(
            status=transcription.status,
            audio=audio,
            recognition_seconds=recognition_seconds,
            handed_over_at=transcription.handed_over_at,
            finished_at=transcription.finished_at,
        )

    async def _recognized(
        self, track: Track, language: Language | None
    ) -> tuple[Recognition, timedelta, float]:
        """The track's recognition, how long its audio lasts, and the seconds the recognizer
        took; a track longer than a meeting lasts is not recognized."""
        content = await self._audio_store.read(track.key, at_most_bytes=LARGEST_TRACK_BYTES)
        duration = await self._recognizer.duration_of(content)
        if duration > LONGEST_TRACK:
            raise TrackTooLongError(key=track.key, duration=duration)
        started = time.perf_counter()
        recognition = await self._recognizer.recognize(content, language)
        return recognition, duration, time.perf_counter() - started
