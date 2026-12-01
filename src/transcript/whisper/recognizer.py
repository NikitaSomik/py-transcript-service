import asyncio
import contextlib
import io
import threading
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from typing import Self

import av
import numpy as np
from numpy.typing import NDArray

from faster_whisper import WhisperModel
from transcript.config import MalformedVariableError
from transcript.domain.recording import Language
from transcript.domain.transcribe_recording import (
    Recognition,
    RecognizedPhrase,
    UndecodableAudioError,
)
from transcript.domain.transcription import RecognizedBy

SAMPLE_RATE = 16_000
"""The rate Whisper's models hear at."""

_DEVICE = "cpu"
_COMPUTE_TYPE = "int8"


class _RecognitionStoppedError(Exception):
    pass


class WhisperSpeechRecognizer:
    """faster-whisper on the CPU. The model blocks for as long as the audio lasts, so each
    call runs off the event loop; a recognition that is cancelled stops after the segment it
    is on. No type of faster-whisper leaves this class."""

    def __init__(self, whisper: WhisperModel, *, recognized_by: RecognizedBy) -> None:
        self._whisper = whisper
        self._recognized_by = recognized_by

    @property
    def recognized_by(self) -> RecognizedBy:
        return self._recognized_by

    @classmethod
    def loaded(cls, model: str, *, revision: str, models_dir: str) -> Self:
        """The model of that size or name at that revision of its weights, downloaded into
        `models_dir` the first time. It blocks: call it before the worker starts its loop.
        A local directory is refused: faster-whisper loads it as it is, whatever the
        revision says, and the transcripts would record a revision they were not made by."""
        if Path(model).is_dir():
            raise MalformedVariableError(
                "WHISPER_MODEL",
                must_be="a model's size or its repository on Hugging Face, not a directory",
            )
        return cls(
            WhisperModel(
                model,
                device=_DEVICE,
                compute_type=_COMPUTE_TYPE,
                download_root=models_dir,
                revision=revision,
            ),
            recognized_by=RecognizedBy(
                model=model,
                revision=revision,
                engine=(
                    f"faster-whisper {version('faster-whisper')}"
                    f" ctranslate2 {version('ctranslate2')} {_DEVICE} {_COMPUTE_TYPE}"
                ),
            ),
        )

    async def duration_of(self, audio: bytes) -> timedelta:
        return await asyncio.to_thread(_duration_of, audio)

    async def recognize(self, audio: bytes, language: Language | None) -> Recognition:
        stopping = threading.Event()
        recognizing = asyncio.ensure_future(
            asyncio.to_thread(self._recognized, audio, language, stopping)
        )
        try:
            return await asyncio.shield(recognizing)
        except asyncio.CancelledError:
            stopping.set()
            with contextlib.suppress(_RecognitionStoppedError):
                await recognizing
            raise

    def _recognized(
        self, audio: bytes, language: Language | None, stopping: threading.Event
    ) -> Recognition:
        samples = _decoded(audio)
        if samples.size == 0:
            return Recognition(language=language, phrases=())
        if language is None:
            language = self._most_likely_language(samples)
        segments, _ = self._whisper.transcribe(samples, language=language.value, vad_filter=True)
        phrases: list[RecognizedPhrase] = []
        for segment in segments:
            if stopping.is_set():
                raise _RecognitionStoppedError
            text = segment.text.strip()
            if text:
                phrases.append(
                    RecognizedPhrase(
                        start=timedelta(seconds=segment.start),
                        end=timedelta(seconds=segment.end),
                        text=text,
                    )
                )
        return Recognition(language=language, phrases=tuple(phrases))

    def _most_likely_language(self, samples: NDArray[np.float32]) -> Language:
        """The likeliest of Transcript's languages, not of all Whisper knows: on Ukrainian
        speech it often finds Russian, which no meeting is held in."""
        _, _, probabilities = self._whisper.detect_language(samples, vad_filter=True)
        probability_of = dict(probabilities)
        return max(Language, key=lambda language: probability_of.get(language.value, 0.0))


def _duration_of(audio: bytes) -> timedelta:
    """How long the audio lasts, by its container, without decoding it."""
    try:
        with av.open(io.BytesIO(audio), mode="r") as container:
            if container.duration is not None:
                return timedelta(microseconds=container.duration)
            stream = container.streams.audio[0]
            if stream.duration is not None and stream.time_base is not None:
                return timedelta(seconds=float(stream.duration * stream.time_base))
    except (av.FFmpegError, IndexError) as unreadable:
        raise UndecodableAudioError(f"{type(unreadable).__name__}: {unreadable}") from unreadable
    raise UndecodableAudioError("the container does not say how long the audio lasts")


def _decoded(audio: bytes) -> NDArray[np.float32]:
    """The audio as one channel of floats at the rate the model hears. Decoded here rather
    than by faster-whisper's `decode_audio`, which passes PyAV an option PyAV 17 dropped."""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks: list[NDArray[np.float32]] = []
    try:
        with av.open(io.BytesIO(audio), mode="r") as container:
            for frame in container.decode(audio=0):
                chunks.extend(_floats_of(resampled) for resampled in resampler.resample(frame))
            chunks.extend(_floats_of(resampled) for resampled in resampler.resample(None))
    except av.FFmpegError as unreadable:
        raise UndecodableAudioError(f"{type(unreadable).__name__}: {unreadable}") from unreadable
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks, axis=1).reshape(-1)


def _floats_of(frame: av.AudioFrame) -> NDArray[np.float32]:
    """A frame of signed 16-bit samples as floats between -1 and 1."""
    return (frame.to_ndarray().astype(np.float32) / 32768.0).astype(np.float32)
