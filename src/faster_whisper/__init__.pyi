"""The part of faster-whisper 1.2.1 that `transcript.whisper` calls, typed for mypy, which
finds it through `mypy_path`: faster-whisper ships no types. Python never imports a `.pyi`,
and the package built from this repository holds only `transcript`."""

from collections.abc import Iterator

import numpy as np
from numpy.typing import NDArray

class Segment:
    start: float
    end: float
    text: str

class TranscriptionInfo:
    language: str
    language_probability: float
    duration: float

class WhisperModel:
    def __init__(
        self,
        model_size_or_path: str,
        *,
        device: str = "auto",
        device_index: int | list[int] = 0,
        compute_type: str = "default",
        cpu_threads: int = 0,
        num_workers: int = 1,
        download_root: str | None = None,
        local_files_only: bool = False,
        revision: str | None = None,
    ) -> None: ...
    def detect_language(
        self,
        audio: NDArray[np.float32] | None = None,
        *,
        features: NDArray[np.float32] | None = None,
        vad_filter: bool = False,
        language_detection_segments: int = 1,
        language_detection_threshold: float = 0.5,
    ) -> tuple[str, float, list[tuple[str, float]]]: ...
    def transcribe(
        self,
        audio: NDArray[np.float32],
        *,
        language: str | None = None,
        task: str = "transcribe",
        beam_size: int = 5,
        vad_filter: bool = False,
        condition_on_previous_text: bool = True,
    ) -> tuple[Iterator[Segment], TranscriptionInfo]: ...
