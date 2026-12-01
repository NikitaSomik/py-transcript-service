import asyncio
import os
import time
from datetime import timedelta
from pathlib import Path

import pytest

from transcript.config import MalformedVariableError
from transcript.domain.recording import Language
from transcript.domain.transcribe_recording import UndecodableAudioError
from transcript.domain.transcription import RecognizedBy
from transcript.whisper.recognizer import WhisperSpeechRecognizer

pytestmark = pytest.mark.anyio

SPEECH = Path(__file__).parent / "speech"
SMALLEST_MODEL = "tiny"
SMALLEST_MODEL_REVISION = "d90ca5fe260221311c53c58e660288d3deb8d356"
# Every sample begins with this much silence, so that its first phrase has an offset.
SILENCE_BEFORE_SPEECH = timedelta(seconds=1.5)


@pytest.fixture(scope="session")
def recognizer() -> WhisperSpeechRecognizer:
    """The smallest model, downloaded once into a folder that CI keeps between runs."""
    models_dir = os.environ.get(
        "WHISPER_TEST_MODELS_DIR", str(Path(__file__).parent.parent / ".cache" / "whisper-models")
    )
    return WhisperSpeechRecognizer.loaded(
        SMALLEST_MODEL, revision=SMALLEST_MODEL_REVISION, models_dir=models_dir
    )


def sample(name: str) -> bytes:
    return (SPEECH / name).read_bytes()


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


def test_a_model_in_a_local_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MalformedVariableError, match=r"^WHISPER_MODEL must be "):
        WhisperSpeechRecognizer.loaded(
            str(tmp_path), revision=SMALLEST_MODEL_REVISION, models_dir=str(tmp_path)
        )
