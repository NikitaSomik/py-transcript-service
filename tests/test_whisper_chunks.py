import threading
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from transcript.domain.transcribe_recording import UndecodableAudioError
from transcript.whisper.chunks import (
    SAMPLE_RATE,
    ChunkLength,
    RecognitionStoppedError,
    Samples,
    chunks_of,
    pause_after,
)

SPEECH = Path(__file__).parent / "speech"
WHOLE = ChunkLength(shortest=timedelta(minutes=10), cut_within=timedelta(seconds=30))
SHORT = ChunkLength(shortest=timedelta(seconds=30), cut_within=timedelta(seconds=10))


def sample(name: str) -> bytes:
    return (SPEECH / name).read_bytes()


def decoded(name: str) -> Samples:
    [whole] = chunks_of(sample(name), length=WHOLE, stopping=threading.Event())
    return whole.samples


def seconds(count: float) -> int:
    return int(count * SAMPLE_RATE)


@pytest.fixture(scope="module")
def sentence() -> Samples:
    """Four seconds of one sentence read without a pause."""
    return decoded("two-minutes-en.ogg")[seconds(9) : seconds(13)]


def silence(lasting: float) -> Samples:
    return np.zeros(seconds(lasting), dtype=np.float32)


def test_a_track_no_longer_than_a_chunk_is_one_chunk() -> None:
    [chunk] = chunks_of(sample("en.ogg"), length=WHOLE, stopping=threading.Event())

    assert chunk.offset == timedelta()
    assert abs(len(chunk.samples) / SAMPLE_RATE - 7.62) < 0.05


def test_the_chunks_of_a_longer_track_follow_each_other_and_lose_no_sample() -> None:
    whole = decoded("two-minutes-en.ogg")

    chunks = list(chunks_of(sample("two-minutes-en.ogg"), length=SHORT, stopping=threading.Event()))

    assert len(chunks) == 4
    assert np.array_equal(np.concatenate([chunk.samples for chunk in chunks]), whole)
    begins = 0
    for chunk in chunks:
        assert chunk.offset == timedelta(seconds=begins / SAMPLE_RATE)
        begins += len(chunk.samples)
    for chunk in chunks[:-1]:
        assert seconds(30) < len(chunk.samples) < seconds(40)


def test_a_file_that_is_not_audio_has_no_chunk() -> None:
    with pytest.raises(UndecodableAudioError):
        next(chunks_of(b"not audio at all", length=WHOLE, stopping=threading.Event()))


def test_a_stop_set_before_decoding_leaves_the_track_undecoded() -> None:
    stopping = threading.Event()
    stopping.set()

    with pytest.raises(RecognitionStoppedError):
        next(chunks_of(sample("two-minutes-en.ogg"), length=SHORT, stopping=stopping))


def test_a_stop_set_between_two_chunks_ends_the_decoding() -> None:
    stopping = threading.Event()
    chunks = chunks_of(sample("two-minutes-en.ogg"), length=SHORT, stopping=stopping)
    next(chunks)

    stopping.set()

    with pytest.raises(RecognitionStoppedError):
        next(chunks)


def test_the_cut_is_in_the_middle_of_the_longest_silence(sentence: Samples) -> None:
    window = np.concatenate([sentence, silence(1), sentence, silence(3), sentence])

    assert abs(pause_after(0, window) - seconds(4 + 1 + 4 + 1.5)) < seconds(0.5)


def test_a_silence_at_the_end_of_the_window_may_be_the_longest(sentence: Samples) -> None:
    window = np.concatenate([sentence, silence(1), sentence, silence(3)])

    assert abs(pause_after(0, window) - seconds(4 + 1 + 4 + 1.5)) < seconds(0.5)


def test_a_window_without_speech_is_cut_in_its_middle() -> None:
    assert abs(pause_after(0, silence(10)) - seconds(5)) <= seconds(0.1)


def test_speech_without_a_silence_is_cut_at_its_quietest_point(sentence: Samples) -> None:
    samples = sentence.copy()
    samples[seconds(2.5) : seconds(2.58)] *= 0.001

    assert seconds(2.5) <= pause_after(seconds(1.5), samples) <= seconds(2.58)


def test_a_longer_silence_before_the_window_is_not_cut(sentence: Samples) -> None:
    samples = np.concatenate([sentence, silence(3), sentence, silence(1), sentence])

    assert abs(pause_after(seconds(8), samples) - seconds(4 + 3 + 4 + 0.5)) < seconds(0.5)
