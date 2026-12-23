"""Fakes of the worker's ports: the S3 storage, the model and the clock."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from transcript.domain.recording import Language
from transcript.domain.transcribe_recording import (
    AudioMissingError,
    AudioStoreUnavailableError,
    AudioTooLargeError,
    Recognition,
    RecognizedPhrase,
    UndecodableAudioError,
)
from transcript.domain.transcription import RecognizedBy


class FakeAudioStore:
    """Audio by key; a key it was told is unavailable answers as an S3 storage that is
    down, and one it was told is too large as audio past any bound would."""

    def __init__(self) -> None:
        self.audio: dict[str, bytes] = {}
        self.unavailable: set[str] = set()
        self.too_large: set[str] = set()
        self.reads: list[str] = []
        self.deletes: list[str] = []
        self.deleting = asyncio.Event()
        self.hold_deletes: asyncio.Event | asyncio.Barrier | None = None
        self.bounds: list[int] = []

    async def read(self, key: str, *, at_most_bytes: int) -> bytes:
        self.reads.append(key)
        self.bounds.append(at_most_bytes)
        if key in self.too_large:
            raise AudioTooLargeError(key=key, size=at_most_bytes + 1)
        if key in self.unavailable:
            raise AudioStoreUnavailableError(
                operation="read", key=key, waited_seconds=0, cause="the fake S3 storage is down"
            )
        if key not in self.audio:
            raise AudioMissingError(key)
        if len(self.audio[key]) > at_most_bytes:
            raise AudioTooLargeError(key=key, size=len(self.audio[key]))
        return self.audio[key]

    async def delete(self, key: str) -> None:
        self.deletes.append(key)
        self.deleting.set()
        if self.hold_deletes is not None:
            await self.hold_deletes.wait()
        if key in self.unavailable:
            raise AudioStoreUnavailableError(
                operation="delete", key=key, waited_seconds=0, cause="the fake S3 storage is down"
            )
        self.audio.pop(key, None)


@dataclass(frozen=True, kw_only=True)
class Speech:
    """What the fake model hears in one audio: how long it lasts, the language it would
    detect, and its phrases as (start, end, text) in seconds from the audio's start; or the
    error it breaks with, as a model with a bug would."""

    duration: timedelta = timedelta(minutes=1)
    language: Language = Language.ENGLISH
    phrases: tuple[tuple[float, float, str], ...] = ()
    breaks_with: Exception | None = None


@dataclass
class FakeSpeechRecognizer:
    """Recognizes the audio it was taught; any other audio cannot be decoded. A recognition
    may be held until the test lets it go."""

    speech: dict[bytes, Speech] = field(default_factory=dict)
    asked: list[tuple[bytes, Language | None]] = field(default_factory=list)
    hold: asyncio.Event | None = None
    recognizing: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: int = 0
    recognized_by: RecognizedBy = field(
        default_factory=lambda: RecognizedBy(
            model="tiny", revision="0" * 40, engine="fake-whisper 1.0"
        )
    )

    async def duration_of(self, audio: bytes) -> timedelta:
        return self._speech_in(audio).duration

    async def recognize(self, audio: bytes, language: Language | None) -> Recognition:
        speech = self._speech_in(audio)
        self.asked.append((audio, language))
        self.recognizing.set()
        if self.hold is not None:
            try:
                await self.hold.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if speech.breaks_with is not None:
            raise speech.breaks_with
        return Recognition(
            language=language or speech.language,
            phrases=tuple(
                RecognizedPhrase(
                    start=timedelta(seconds=start), end=timedelta(seconds=end), text=text
                )
                for start, end, text in speech.phrases
            ),
        )

    def _speech_in(self, audio: bytes) -> Speech:
        if audio not in self.speech:
            raise UndecodableAudioError("the fake model was not taught this audio")
        return self.speech[audio]


class FakeClock:
    """A clock that moves only when the test moves it; a sleeper wakes once the clock has
    passed the moment it sleeps until, and the test can wait for someone to fall asleep."""

    def __init__(self, now: datetime) -> None:
        self._now = now
        self._sleepers: list[tuple[datetime, asyncio.Future[None]]] = []
        self._fell_asleep = asyncio.Condition()
        self.sleeps: list[timedelta] = []

    def now(self) -> datetime:
        return self._now

    async def sleep(self, duration: timedelta) -> None:
        wakes: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self._now + duration, wakes))
        async with self._fell_asleep:
            self.sleeps.append(duration)
            self._fell_asleep.notify_all()
        try:
            await wakes
        finally:
            self._sleepers = [(at, f) for at, f in self._sleepers if f is not wakes]

    async def until_slept(self, duration: timedelta, *, times: int) -> None:
        """Return once someone has fallen asleep for `duration` this many times in all; fail
        after five seconds of the event loop's time otherwise."""
        async with asyncio.timeout(5), self._fell_asleep:
            await self._fell_asleep.wait_for(lambda: self.sleeps.count(duration) >= times)

    def advance(self, duration: timedelta) -> None:
        self._now += duration
        for wakes_at, wakes in self._sleepers:
            if wakes_at <= self._now and not wakes.done():
                wakes.set_result(None)
