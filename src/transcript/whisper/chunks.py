"""A track's audio decoded chunk by chunk, each cut at a pause, so that a worker never
holds a whole track in memory and can be stopped before the next chunk."""

import io
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

import av
import numpy as np
from numpy.typing import NDArray

from faster_whisper.vad import VadOptions, get_speech_timestamps
from transcript.domain.transcribe_recording import UndecodableAudioError

SAMPLE_RATE = 16_000
"""The rate Whisper's models hear at."""

_SHORTEST_SILENCE_MS = 100
"""A silence shorter than this may be inside a word."""

_HEARD_BEFORE = SAMPLE_RATE
"""How much the voice activity detector hears before the samples a cut is looked for in: it
takes the first moments it hears for silence, even in the middle of a word."""

_QUIET_POINT = SAMPLE_RATE // 20
"""How long a point is when the quietest one is looked for: 50 ms."""

type Samples = NDArray[np.float32]


class RecognitionStoppedError(Exception):
    pass


@dataclass(frozen=True, kw_only=True)
class ChunkLength:
    """A chunk lasts at least `shortest`, and is cut at a pause in the `cut_within` that
    follow."""

    shortest: timedelta
    cut_within: timedelta


@dataclass(frozen=True, kw_only=True)
class Chunk:
    offset: timedelta
    samples: Samples

    @property
    def lasts(self) -> timedelta:
        return timedelta(seconds=self.samples.size / SAMPLE_RATE)


def chunks_of(audio: bytes, *, length: ChunkLength, stopping: threading.Event) -> Iterator[Chunk]:
    """The track's chunks, each decoded once it is asked for; raise `RecognitionStoppedError`
    once `stopping` is set, and `UndecodableAudioError` where the audio cannot be decoded."""
    shortest = _samples_in(length.shortest)
    longest = shortest + _samples_in(length.cut_within)
    begins = 0
    held: list[Samples] = []
    held_samples = 0
    for block in _decoded(audio, stopping):
        held.append(block)
        held_samples += block.size
        while held_samples >= longest:
            samples = np.concatenate(held)
            cut = pause_after(shortest, samples[:longest])
            yield _chunk(begins, samples[:cut])
            begins += cut
            held = [samples[cut:].copy()]
            held_samples -= cut
            del samples
    if held_samples:
        yield _chunk(begins, np.concatenate(held))


def pause_after(begins: int, samples: Samples) -> int:
    """Where to cut the samples from `begins` on: the middle of the longest silence there, or,
    in speech without a silence, its quietest point."""
    heard_from = max(begins - _HEARD_BEFORE, 0)
    speech = get_speech_timestamps(
        samples[heard_from:],
        VadOptions(min_silence_duration_ms=_SHORTEST_SILENCE_MS, speech_pad_ms=0),
    )
    silence_starts = [begins, *(max(heard_from + spoken["end"], begins) for spoken in speech)]
    silence_ends = [*(heard_from + spoken["start"] for spoken in speech), samples.size]
    start, end = max(
        zip(silence_starts, silence_ends, strict=True), key=lambda silence: silence[1] - silence[0]
    )
    if end - start >= SAMPLE_RATE * _SHORTEST_SILENCE_MS // 1000:
        return (start + end) // 2
    window = samples[begins:]
    points = window[: window.size - window.size % _QUIET_POINT].reshape(-1, _QUIET_POINT)
    quietest = int(np.argmin(np.square(points).sum(axis=1)))
    return begins + quietest * _QUIET_POINT + _QUIET_POINT // 2


def _chunk(begins: int, samples: Samples) -> Chunk:
    return Chunk(offset=timedelta(seconds=begins / SAMPLE_RATE), samples=samples)


def _samples_in(duration: timedelta) -> int:
    return int(duration.total_seconds() * SAMPLE_RATE)


def _decoded(audio: bytes, stopping: threading.Event) -> Iterator[Samples]:
    """The audio, block by block, as one channel of floats at the rate the model hears.
    Decoded here rather than by faster-whisper's `decode_audio`, which passes PyAV an option
    PyAV 17 dropped."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    try:
        with av.open(io.BytesIO(audio), mode="r") as container:
            for frame in container.decode(audio=0):
                if stopping.is_set():
                    raise RecognitionStoppedError
                yield from map(_floats_of, resampler.resample(frame))
            yield from map(_floats_of, resampler.resample(None))
    except av.FFmpegError as unreadable:
        raise UndecodableAudioError(f"{type(unreadable).__name__}: {unreadable}") from unreadable


def _floats_of(frame: av.AudioFrame) -> Samples:
    """A frame of signed 16-bit samples as floats between -1 and 1."""
    return (frame.to_ndarray().reshape(-1).astype(np.float32) / 32768.0).astype(np.float32)
