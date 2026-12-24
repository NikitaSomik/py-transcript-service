import asyncio
import io
import os
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast, override

import av
import numpy as np
import pytest

from faster_whisper import WhisperModel
from transcript.config import MalformedVariableError
from transcript.domain.recording import Language
from transcript.domain.transcribe_recording import UndecodableAudioError
from transcript.domain.transcription import RecognizedBy
from transcript.whisper.chunks import SAMPLE_RATE, ChunkLength, Samples, chunks_of
from transcript.whisper.recognizer import CHUNK_LENGTH, WhisperSpeechRecognizer

if TYPE_CHECKING:
    from faster_whisper import Segment, TranscriptionInfo

pytestmark = pytest.mark.anyio

SPEECH = Path(__file__).parent / "speech"
SMALLEST_MODEL = "tiny"
SMALLEST_MODEL_REVISION = "d90ca5fe260221311c53c58e660288d3deb8d356"
# Every sample begins with this much silence, so that its first phrase has an offset.
SILENCE_BEFORE_SPEECH = timedelta(seconds=1.5)
SHORT_CHUNKS = ChunkLength(shortest=timedelta(seconds=30), cut_within=timedelta(seconds=10))
# The longest silences of `two-minutes-en.ogg` in the windows SHORT_CHUNKS cuts in: the middle
# of each and where the speech goes on, as Silero's voice activity detector hears the sample.
PAUSES_IN_TWO_MINUTES = [
    (timedelta(seconds=middle), timedelta(seconds=speech))
    for middle, speech in ((32.2, 33.1), (65.0, 66.2), (100.9, 101.9))
]


def models_dir() -> str:
    """A folder that CI keeps between runs, so that the model is downloaded once."""
    return os.environ.get(
        "WHISPER_TEST_MODELS_DIR", str(Path(__file__).parent.parent / ".cache" / "whisper-models")
    )


@pytest.fixture(scope="session")
def recognizer() -> WhisperSpeechRecognizer:
    return WhisperSpeechRecognizer.loaded(
        SMALLEST_MODEL, revision=SMALLEST_MODEL_REVISION, models_dir=models_dir()
    )


@pytest.fixture(scope="session")
def recognizer_in_short_chunks() -> WhisperSpeechRecognizer:
    return WhisperSpeechRecognizer.loaded(
        SMALLEST_MODEL,
        revision=SMALLEST_MODEL_REVISION,
        models_dir=models_dir(),
        chunk_length=SHORT_CHUNKS,
    )


def sample(name: str) -> bytes:
    return (SPEECH / name).read_bytes()


def samples_of(audio: bytes) -> Samples:
    [whole] = chunks_of(audio, length=CHUNK_LENGTH, stopping=threading.Event())
    return whole.samples


def silence(*, lasting: timedelta) -> Samples:
    return np.zeros(int(lasting.total_seconds() * SAMPLE_RATE), dtype=np.float32)


def encoded(*samples: Samples) -> bytes:
    """The samples, one after another, as an OGG/Opus file."""
    file = io.BytesIO()
    with av.open(file, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=SAMPLE_RATE, layout="mono")
        frame = av.AudioFrame.from_ndarray(
            (np.concatenate(samples) * 32767).astype(np.int16).reshape(1, -1),
            format="s16",
            layout="mono",
        )
        frame.sample_rate = SAMPLE_RATE
        container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return file.getvalue()


class HeldWhisper(WhisperModel):
    """A model that hears two segments in any audio, and holds at one point until let go. It
    answers as `WhisperModel` of faster-whisper 1.2.1 does: a segment is recognized once it is
    iterated to. The casts hold because the recognizer reads only a segment's start, end and
    text, and nothing of the info."""

    def __init__(self, held_at: str) -> None:
        self._held_at = held_at
        self.heard: list[str] = []
        self.holding = threading.Event()
        self.let_go = threading.Event()

    @override
    def detect_language(
        self, *args: object, **kwargs: object
    ) -> tuple[str, float, list[tuple[str, float]]]:
        self._hear("detect")
        return "en", 1.0, [("en", 1.0)]

    @override
    def transcribe(
        self, *args: object, **kwargs: object
    ) -> tuple[Iterator["Segment"], "TranscriptionInfo"]:
        self._hear("transcribe")
        return self._segments(), cast("TranscriptionInfo", SimpleNamespace())

    def _segments(self) -> Iterator["Segment"]:
        for number in (1, 2):
            self._hear(f"segment {number}")
            yield cast(
                "Segment",
                SimpleNamespace(start=float(number), end=number + 0.5, text=f"segment {number}"),
            )

    def _hear(self, what: str) -> None:
        self.heard.append(what)
        if what == self._held_at:
            self.holding.set()
            assert self.let_go.wait(timeout=10)


class OverrunningWhisper(WhisperModel):
    """A model that times a phrase past the end of the audio, and one wholly after it, as
    faster-whisper may: it hears the last window of an audio filled up to 30 seconds."""

    def __init__(self) -> None:
        pass

    @override
    def transcribe(
        self, audio: object, *args: object, **kwargs: object
    ) -> tuple[Iterator["Segment"], "TranscriptionInfo"]:
        lasts = np.size(cast("Samples", audio)) / SAMPLE_RATE
        segments = (
            SimpleNamespace(start=lasts - 1, end=lasts + 6, text="cut short"),
            SimpleNamespace(start=lasts + 1, end=lasts + 2, text="after the end"),
        )
        return cast("Iterator[Segment]", iter(segments)), cast(
            "TranscriptionInfo", SimpleNamespace()
        )


@pytest.mark.parametrize(
    ("name", "language"),
    [
        pytest.param("en.ogg", Language.ENGLISH, id="english"),
        pytest.param("de.ogg", Language.GERMAN, id="german"),
        pytest.param("uk.ogg", Language.UKRAINIAN, id="ukrainian"),
    ],
)
async def test_the_language_of_a_track_is_detected_and_its_phrases_keep_their_offsets(
    recognizer: WhisperSpeechRecognizer, name: str, language: Language
) -> None:
    audio = sample(name)
    duration = await recognizer.duration_of(audio)

    recognition = await recognizer.recognize(audio, None)

    assert recognition.language is language
    assert recognition.phrases
    assert recognition.phrases[0].start >= SILENCE_BEFORE_SPEECH - timedelta(seconds=0.5)
    for phrase in recognition.phrases:
        assert timedelta() <= phrase.start < phrase.end <= duration
        assert phrase.text.strip() == phrase.text
        assert phrase.text


def test_the_recognizer_names_its_model_the_revision_of_its_weights_and_its_engine(
    recognizer: WhisperSpeechRecognizer,
) -> None:
    assert recognizer.recognized_by == RecognizedBy(
        model="tiny",
        revision=SMALLEST_MODEL_REVISION,
        engine="faster-whisper 1.2.1 ctranslate2 4.9.1 cpu int8",
    )


async def test_a_track_is_recognized_in_the_language_it_is_given(
    recognizer: WhisperSpeechRecognizer,
) -> None:
    recognition = await recognizer.recognize(sample("de.ogg"), Language.GERMAN)

    assert recognition.language is Language.GERMAN
    assert recognition.phrases


async def test_a_silent_track_has_no_phrase(recognizer: WhisperSpeechRecognizer) -> None:
    recognition = await recognizer.recognize(sample("silence.ogg"), None)

    assert recognition.phrases == ()
    assert recognition.language is None


async def test_a_silent_track_in_a_chosen_language_keeps_it_and_has_no_phrase(
    recognizer: WhisperSpeechRecognizer,
) -> None:
    recognition = await recognizer.recognize(sample("silence.ogg"), Language.GERMAN)

    assert recognition.phrases == ()
    assert recognition.language is Language.GERMAN


async def test_the_phrases_of_a_track_longer_than_a_chunk_keep_their_offsets_and_none_is_cut(
    recognizer_in_short_chunks: WhisperSpeechRecognizer,
) -> None:
    recognition = await recognizer_in_short_chunks.recognize(
        sample("two-minutes-en.ogg"), Language.ENGLISH
    )

    for pause, speech_goes_on in PAUSES_IN_TWO_MINUTES:
        assert not [p for p in recognition.phrases if p.start < pause < p.end]
        next_phrase = min(p.start for p in recognition.phrases if p.start > pause)
        assert abs(next_phrase - speech_goes_on) < timedelta(seconds=1)
    starts = [phrase.start for phrase in recognition.phrases]
    assert starts == sorted(starts)


async def test_a_phrase_the_model_times_past_the_end_of_its_chunk_ends_with_the_chunk() -> None:
    recognizer = WhisperSpeechRecognizer(
        OverrunningWhisper(),
        recognized_by=RecognizedBy(model="tiny", revision="0" * 40, engine="overrunning"),
        chunk_length=SHORT_CHUNKS,
    )
    audio = sample("two-minutes-en.ogg")

    recognition = await recognizer.recognize(audio, Language.ENGLISH)

    [first, second, *_] = chunks_of(audio, length=SHORT_CHUNKS, stopping=threading.Event())
    assert [(phrase.start, phrase.end) for phrase in recognition.phrases[:3]] == [
        (second.offset - timedelta(seconds=1), second.offset),
        (second.offset, second.offset),
        (second.offset + second.lasts - timedelta(seconds=1), second.offset + second.lasts),
    ]
    assert first.offset + first.lasts == second.offset


async def test_the_language_of_a_track_silent_for_its_first_chunks_is_detected(
    recognizer_in_short_chunks: WhisperSpeechRecognizer,
) -> None:
    german = samples_of(sample("de.ogg"))

    recognition = await recognizer_in_short_chunks.recognize(
        encoded(silence(lasting=timedelta(seconds=70)), german), None
    )

    assert recognition.language is Language.GERMAN
    assert recognition.phrases
    assert recognition.phrases[0].start >= timedelta(seconds=70)


async def test_one_short_word_in_the_first_chunk_does_not_decide_the_language_of_the_track(
    recognizer: WhisperSpeechRecognizer, recognizer_in_short_chunks: WhisperSpeechRecognizer
) -> None:
    ukrainian = samples_of(sample("uk.ogg"))
    word = ukrainian[int(2.3 * SAMPLE_RATE) : int(2.9 * SAMPLE_RATE)]
    before_the_speech = silence(lasting=timedelta(seconds=60))
    alone = await recognizer.recognize(encoded(before_the_speech[:SAMPLE_RATE], word), None)
    assert alone.language is not Language.UKRAINIAN

    recognition = await recognizer_in_short_chunks.recognize(
        encoded(before_the_speech[:SAMPLE_RATE], word, before_the_speech, ukrainian), None
    )

    assert recognition.language is Language.UKRAINIAN


async def test_the_duration_of_a_track_is_read_without_recognizing_it(
    recognizer: WhisperSpeechRecognizer,
) -> None:
    duration = await recognizer.duration_of(sample("silence.ogg"))

    assert abs(duration - timedelta(seconds=4)) < timedelta(milliseconds=20)


async def test_a_file_that_is_not_audio_cannot_be_decoded(
    recognizer: WhisperSpeechRecognizer,
) -> None:
    with pytest.raises(UndecodableAudioError):
        await recognizer.duration_of(b"not audio at all")
    with pytest.raises(UndecodableAudioError):
        await recognizer.recognize(b"not audio at all", None)


async def test_a_cancelled_recognition_stops_after_the_segment_it_is_on(
    recognizer: WhisperSpeechRecognizer,
) -> None:
    two_minutes = sample("two-minutes-en.ogg")
    started = time.perf_counter()
    await recognizer.recognize(two_minutes, Language.ENGLISH)
    whole = time.perf_counter() - started

    started = time.perf_counter()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(whole / 5):
            await recognizer.recognize(two_minutes, Language.ENGLISH)
    cancelled = time.perf_counter() - started

    assert cancelled < whole / 2


@pytest.mark.parametrize(
    ("held_at", "language", "heard"),
    [
        pytest.param("detect", None, ["detect"], id="while the language is detected"),
        pytest.param("segment 1", Language.ENGLISH, ["transcribe", "segment 1"], id="on a segment"),
        pytest.param(
            "segment 2",
            Language.ENGLISH,
            ["transcribe", "segment 1", "segment 2"],
            id="on the last segment of a chunk",
        ),
    ],
)
async def test_a_stopped_recognition_asks_the_model_for_nothing_more(
    held_at: str, language: Language | None, heard: list[str]
) -> None:
    whisper = HeldWhisper(held_at)
    stopped = WhisperSpeechRecognizer(
        whisper,
        recognized_by=RecognizedBy(model="tiny", revision="0" * 40, engine="held"),
        chunk_length=SHORT_CHUNKS,
    )
    recognizing = asyncio.create_task(stopped.recognize(sample("two-minutes-en.ogg"), language))
    assert await asyncio.to_thread(whisper.holding.wait, 10)

    recognizing.cancel()
    await asyncio.sleep(0)
    assert not recognizing.done()
    whisper.let_go.set()

    with pytest.raises(asyncio.CancelledError):
        await recognizing
    assert whisper.heard == heard


def test_a_model_in_a_local_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MalformedVariableError, match=r"^WHISPER_MODEL must be "):
        WhisperSpeechRecognizer.loaded(
            str(tmp_path), revision=SMALLEST_MODEL_REVISION, models_dir=str(tmp_path)
        )
