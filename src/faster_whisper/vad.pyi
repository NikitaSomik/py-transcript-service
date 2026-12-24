from dataclasses import dataclass
from typing import TypedDict

import numpy as np
from numpy.typing import NDArray

class SpeechTimestamps(TypedDict):
    start: int
    end: int

@dataclass
class VadOptions:
    threshold: float = 0.5
    min_speech_duration_ms: int = 0
    min_silence_duration_ms: int = 2000
    speech_pad_ms: int = 400

def get_speech_timestamps(
    audio: NDArray[np.float32], vad_options: VadOptions | None = None
) -> list[SpeechTimestamps]: ...
