import io
import threading
from collections.abc import Iterator
from datetime import timedelta
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Self

import av
import numpy as np

from faster_whisper import WhisperModel
from faster_whisper.vad import get_speech_timestamps
from transcript.config import MalformedVariableError
from transcript.domain.recording import Language
from transcript.domain.transcribe_recording import (
    Recognition,
    RecognizedPhrase,
    UndecodableAudioError,
)
from transcript.domain.transcription import RecognizedBy
from transcript.threads import in_a_stoppable_thread, in_a_thread
from transcript.whisper.chunks import (
    SAMPLE_RATE,
    Chunk,
    ChunkLength,
    RecognitionStoppedError,
    Samples,
    chunks_of,
)

CHUNK_LENGTH = ChunkLength(shortest=timedelta(minutes=10), cut_within=timedelta(seconds=30))

_SPEECH_TO_TELL_A_LANGUAGE_BY = 30 * SAMPLE_RATE
"""As much as Whisper hears at once."""

_DEVICE = "cpu"
_COMPUTE_TYPE = "int8"


class WhisperSpeechRecognizer:
    """faster-whisper on the CPU, a chunk of the track at a time. The model blocks, so each
    call runs off the event loop; a recognition that is cancelled stops after the segment it
    is on, or before the next step of its chunk. No type of faster-whisper leaves this class."""

    def __init__(
        self,
        whisper: WhisperModel,
        *,
        recognized_by: RecognizedBy,
        chunk_length: ChunkLength = CHUNK_LENGTH,
    ) -> None:
        self._whisper = whisper
        self._recognized_by = recognized_by
        self._chunk_length = chunk_length

    @property
    def recognized_by(self) -> RecognizedBy:
        return self._recognized_by

    @classmethod
    def loaded(
        cls,
        model: str,
        *,
        revision: str,
        models_dir: str,
        chunk_length: ChunkLength = CHUNK_LENGTH,
    ) -> Self:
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
            chunk_length=chunk_length,
        )

    async def duration_of(self, audio: bytes) -> timedelta:
        return await in_a_thread(partial(_duration_of, audio))

    async def recognize(self, audio: bytes, language: Language | None) -> Recognition:
        stopping = threading.Event()
        return await in_a_stoppable_thread(
            partial(self._recognized, audio, language, stopping), stopping=stopping
        )

    def _recognized(
        self, audio: bytes, language: Language | None, stopping: threading.Event
    ) -> Recognition:
        if language is None:
            language = self._most_likely_language(audio, stopping)
            if language is None:
                return Recognition(language=None, phrases=())
        phrases: list[RecognizedPhrase] = []
        for chunk in chunks_of(audio, length=self._chunk_length, stopping=stopping):
            if stopping.is_set():
                raise RecognitionStoppedError
            phrases.extend(self._phrases_of(chunk, language, stopping))
        return Recognition(language=language, phrases=tuple(phrases))

    def _phrases_of(
        self, chunk: Chunk, language: Language, stopping: threading.Event
    ) -> Iterator[RecognizedPhrase]:
        segments, _ = self._whisper.transcribe(
            chunk.samples,
            language=language.value,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        for segment in segments:
            if stopping.is_set():
                raise RecognitionStoppedError
            text = segment.text.strip()
            if text:
                # Whisper may time a phrase past the end of what it heard: into the next chunk.
                yield RecognizedPhrase(
                    start=chunk.offset + min(timedelta(seconds=segment.start), chunk.lasts),
                    end=chunk.offset + min(timedelta(seconds=segment.end), chunk.lasts),
                    text=text,
                )

    def _most_likely_language(self, audio: bytes, stopping: threading.Event) -> Language | None:
        """The likeliest of Transcript's languages, not of all Whisper knows: on Ukrainian
        speech it often finds Russian, which no meeting is held in; none without speech. It is
        heard in the first speech of the track, from as many chunks as that takes: a chunk may
        hold one word, too little to tell a language by."""
        heard: list[Samples] = []
        still_to_hear = _SPEECH_TO_TELL_A_LANGUAGE_BY
        for chunk in chunks_of(audio, length=self._chunk_length, stopping=stopping):
            if stopping.is_set():
                raise RecognitionStoppedError
            for spoken in get_speech_timestamps(chunk.samples):
                speech = chunk.samples[spoken["start"] : spoken["end"]][:still_to_hear].copy()
                heard.append(speech)
                still_to_hear -= speech.size
            if still_to_hear == 0:
                break
        if not heard:
            return None
        if stopping.is_set():
            raise RecognitionStoppedError
        _, _, probabilities = self._whisper.detect_language(np.concatenate(heard))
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
