"""Measures the speech models Transcript may use on open recordings in its three languages.
Run by hand; measurements/README.md says how and what it found."""

import argparse
import csv
import hashlib
import io
import json
import re
import resource
import sys
import tarfile
import threading
import time
import unicodedata
from asyncio import run
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import av
import numpy as np
import onnx_asr
from huggingface_hub import hf_hub_download, snapshot_download
from num2words import num2words
from pyarrow import parquet

from transcript.domain.recording import Language
from transcript.whisper.chunks import SAMPLE_RATE, ChunkLength, Samples, chunks_of
from transcript.whisper.recognizer import WhisperSpeechRecognizer

DATA = Path(".cache/measurements")
PAUSE_BETWEEN_CLIPS = np.zeros(SAMPLE_RATE * 7 // 10, dtype=np.float32)
MINUTES_PER_TRACK = 8
LOUDNESS = 0.05
"""The root mean square of a clip's samples: about -26 dB, as most of the clips have."""

FLEURS = ("google/fleurs", "70bb2e84b976b7e960aa89f1c648e09c59f894dd")
FLEURS_NAMES = {"en": "en_us", "de": "de_de", "uk": "uk_ua"}
EUROSPEECH = ("disco-eth/EuroSpeech", "7a55bbcee3933f5d9817bb2d4c37399d596f543d")
SPEECHES = {
    "de": (*EUROSPEECH, "germany/test-00002-of-00005.parquet"),
    "uk": (*EUROSPEECH, "ukraine/test-00003-of-00007.parquet"),
}
AMI = (
    "edinburghcstr/ami",
    "46f28f2503e2ec48f8867a84eef356c70476beab",
    "ihm/test-00001-of-00004.parquet",
)

WHISPER = {
    "whisper-small": ("small", "536b0662742c02347bc0e980a01041f333bce120"),
    "whisper-large-v3-turbo": ("large-v3-turbo", "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"),
}
PARAKEET_V3 = ("istupakov/parakeet-tdt-0.6b-v3-onnx", "14bad591109f9512ad41f964d38c55b3c5d4a67e")
PARAKEET_ULTRA = (
    "Olicorne/parakeet-tdt-0.6b-v3-ultra-onnx",
    "1024c48eabd5238be40858ec784ddd2c67ab0a5a",
)
HALF_A_MINUTE = ChunkLength(shortest=timedelta(seconds=20), cut_within=timedelta(seconds=10))
A_MINUTE = ChunkLength(shortest=timedelta(seconds=50), cut_within=timedelta(seconds=10))

FILLERS = {"uh", "um", "mm", "hmm", "mhm", "mmhmm", "huh", "ah", "eh", "äh", "ähm", "ем"}
RUSSIAN_LETTERS = re.compile("[ыэъё]")


@dataclass(frozen=True)
class Clip:
    samples: Samples
    text: str


def decoded(audio: bytes) -> Samples:
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    blocks: list[Samples] = []
    with av.open(io.BytesIO(audio)) as container:
        for frame in [*container.decode(audio=0), None]:
            blocks.extend(
                part.to_ndarray().reshape(-1).astype(np.float32) / 32768
                for part in resampler.resample(frame)
            )
    return np.concatenate(blocks)


def as_opus(samples: Samples) -> bytes:
    """As Meet's Egress writes a track: OGG/Opus."""
    file = io.BytesIO()
    with av.open(file, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=SAMPLE_RATE, layout="mono")
        whole = (np.clip(samples, -1, 1) * 32767).astype(np.int16).reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(whole, format="s16", layout="mono")
        frame.sample_rate = SAMPLE_RATE
        container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return file.getvalue()


def read_sentences(language: str) -> Iterator[Clip]:
    """FLEURS: a sentence of Wikinews or a travel guide, read aloud by a native speaker."""
    repository, revision = FLEURS
    name = FLEURS_NAMES[language]

    def file(path: str) -> str:
        return hf_hub_download(repository, path, repo_type="dataset", revision=revision)

    with Path(file(f"data/{name}/test.tsv")).open(encoding="utf-8") as listing:
        rows = list(csv.reader(listing, delimiter="\t", quoting=csv.QUOTE_NONE))
    text_of = {row[1]: row[2] for row in rows}
    chosen: dict[str, bytes] = {}
    with tarfile.open(file(f"data/{name}/audio/test.tar.gz")) as archive:
        for member in archive:
            audio = archive.extractfile(member) if Path(member.name).name in text_of else None
            if audio is not None:
                with audio:
                    chosen[Path(member.name).name] = audio.read()
    for wav in shuffled(list(chosen)):
        yield Clip(decoded(chosen[wav]), text_of[wav])


def speeches(language: str) -> Iterator[Clip]:
    """EuroSpeech: speeches in a parliament with its official record, which corrects what was
    said here and there. The corpus kept the clips a recognizer of its own mostly agreed with."""
    repository, revision, path = SPEECHES[language]
    rows = rows_of(repository, revision, path, ["key", "audio", "human_transcript"])
    for key in shuffled(list(rows)):
        yield Clip(decoded(rows[key]["audio"]["bytes"]), rows[key]["human_transcript"])


def meetings() -> Iterator[Clip]:
    """AMI: colleagues in a meeting, each with a headset, written down word for word."""
    repository, revision, path = AMI
    rows = rows_of(repository, revision, path, ["audio_id", "audio", "text"])
    for key in shuffled(list(rows)):
        if len(rows[key]["text"].split()) >= 5:
            yield Clip(decoded(rows[key]["audio"]["bytes"]), rows[key]["text"])


def rows_of(repository: str, revision: str, path: str, columns: list[str]) -> dict[str, dict]:
    file = hf_hub_download(repository, path, repo_type="dataset", revision=revision)
    return {row[columns[0]]: row for row in parquet.read_table(file, columns=columns).to_pylist()}


def shuffled(names: list[str]) -> list[str]:
    """In an order that has nothing to do with the names, and is the same on every run."""
    return sorted(names, key=lambda name: hashlib.sha256(name.encode()).digest())


def as_loud_as_the_others(samples: Samples) -> Samples:
    """Some of FLEURS is a hundred times quieter than the rest, and beside a loud clip Whisper
    does not hear it. In a meeting a track is one person at one microphone."""
    loudness = float(np.sqrt(np.mean(np.square(samples))))
    return (samples * (LOUDNESS / loudness)).astype(np.float32)


def prepare() -> None:
    """Writes the tracks: clips one after another, with a pause between them. A clip whose text
    has digits is left out: how a number was read aloud cannot be told from it. The results of
    the tracks before are deleted: they would be compared with the new texts."""
    DATA.mkdir(parents=True, exist_ok=True)
    for result in DATA.glob("*.json"):
        result.unlink()
    sources = [(language, "read", read_sentences(language)) for language in FLEURS_NAMES]
    sources += [(language, "speeches", speeches(language)) for language in SPEECHES]
    sources.append(("en", "meetings", meetings()))
    for language, kind, clips in sources:
        track: list[Samples] = []
        texts: list[str] = []
        seconds = 0.0
        for clip in clips:
            if re.search(r"\d", clip.text):
                continue
            track += [as_loud_as_the_others(clip.samples), PAUSE_BETWEEN_CLIPS]
            texts.append(clip.text)
            seconds += clip.samples.size / SAMPLE_RATE
            if seconds >= MINUTES_PER_TRACK * 60:
                break
        name = f"{language}-{kind}"
        (DATA / f"{name}.ogg").write_bytes(as_opus(np.concatenate(track)))
        (DATA / f"{name}.txt").write_text("\n".join(texts), encoding="utf-8")
        say(f"{name}: {len(texts)} clips, {seconds / 60:.1f} minutes of speech")


@dataclass(frozen=True)
class Heard:
    text: str
    taken_for: Language | None
    """None of a model that does not tell the language."""


type Recognize = Callable[[bytes], Heard]


def whisper(model: str, revision: str) -> Recognize:
    recognizer = WhisperSpeechRecognizer.loaded(
        model, revision=revision, models_dir=str(DATA / "models")
    )

    def recognize(audio: bytes) -> Heard:
        recognition = run(recognizer.recognize(audio, None))
        text = " ".join(phrase.text for phrase in recognition.phrases)
        return Heard(text, taken_for=recognition.language)

    return recognize


def parakeet(model: Path, *, part: ChunkLength) -> Recognize:
    """The model hears a track part by part, each cut at a pause by Transcript's own code."""
    asr = onnx_asr.load_model("nemo-conformer-tdt", model, quantization="int8")

    def recognize(audio: bytes) -> Heard:
        parts = chunks_of(audio, length=part, stopping=threading.Event())
        texts = [asr.recognize(heard.samples, sample_rate=SAMPLE_RATE) for heard in parts]
        return Heard(" ".join(texts), taken_for=None)

    return recognize


def parakeet_by_silence(model: Path) -> Recognize:
    """The model hears each stretch of speech by itself, as onnx-asr's own detector cuts it."""
    asr = onnx_asr.load_model("nemo-conformer-tdt", model, quantization="int8")
    by_silence = asr.with_vad(onnx_asr.load_vad("silero"))

    def recognize(audio: bytes) -> Heard:
        parts = chunks_of(audio, length=A_MINUTE, stopping=threading.Event())
        whole = np.concatenate([part.samples for part in parts])
        texts = [part.text for part in by_silence.recognize(whole, sample_rate=SAMPLE_RATE)]
        return Heard(" ".join(texts), taken_for=None)

    return recognize


def downloaded_parakeet_v3() -> Path:
    repository, revision = PARAKEET_V3
    files = ["config.json", "vocab.txt", "nemo128.onnx", "*.int8.onnx"]
    return Path(snapshot_download(repository, revision=revision, allow_patterns=files))


def downloaded_parakeet_ultra() -> Path:
    """Its files side by side, as onnx-asr looks for them."""
    repository, revision = PARAKEET_ULTRA
    files = ["config.json", "vocab.txt", "nemo128.onnx", "int8/*.onnx"]
    downloaded = Path(snapshot_download(repository, revision=revision, allow_patterns=files))
    together = DATA / "models" / "parakeet-ultra"
    together.mkdir(parents=True, exist_ok=True)
    for file in [*downloaded.glob("*.*"), *downloaded.glob("int8/*.onnx")]:
        link = together / file.name
        link.unlink(missing_ok=True)
        link.symlink_to(file.resolve())
    return together


CANDIDATES: dict[str, Callable[[], Recognize]] = {
    "whisper-small": lambda: whisper(*WHISPER["whisper-small"]),
    "whisper-large-v3-turbo": lambda: whisper(*WHISPER["whisper-large-v3-turbo"]),
    "parakeet-v3-by-silence": lambda: parakeet_by_silence(downloaded_parakeet_v3()),
    "parakeet-v3-by-half-minute": lambda: parakeet(downloaded_parakeet_v3(), part=HALF_A_MINUTE),
    "parakeet-v3-by-minute": lambda: parakeet(downloaded_parakeet_v3(), part=A_MINUTE),
    "parakeet-ultra-by-silence": lambda: parakeet_by_silence(downloaded_parakeet_ultra()),
    "parakeet-ultra-by-half-minute": lambda: parakeet(
        downloaded_parakeet_ultra(), part=HALF_A_MINUTE
    ),
    "parakeet-ultra-by-minute": lambda: parakeet(downloaded_parakeet_ultra(), part=A_MINUTE),
}


def measure(candidate: str) -> None:
    """Recognizes every track with one model, in a process of its own, so that its peak
    memory is the model's."""
    recognize = CANDIDATES[candidate]()
    for track in sorted(DATA.glob("*.ogg")):
        audio = track.read_bytes()
        began = time.perf_counter()
        heard = recognize(audio)
        took = time.perf_counter() - began
        measured = {
            "language": None if heard.taken_for is None else heard.taken_for.value,
            "text": heard.text,
            "minutes": decoded(audio).size / SAMPLE_RATE / 60,
            "seconds": took,
            "peak_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
        }
        (DATA / f"{track.stem}.{candidate}.json").write_text(
            json.dumps(measured, ensure_ascii=False), encoding="utf-8"
        )
        say(f"{track.stem} {candidate}: {took:.0f} s")


def words_of(text: str, language: str) -> list[str]:
    """Words as a reader compares them: no case, no punctuation, numbers in words, no "um"."""
    spelled = re.sub(r"\d+", lambda number: f" {num2words(int(number[0]), lang=language)} ", text)
    lowered = unicodedata.normalize("NFC", spelled).lower()
    lowered = re.sub(
        "[\N{RIGHT SINGLE QUOTATION MARK}\N{MODIFIER LETTER APOSTROPHE}`]", "'", lowered
    )
    words = re.sub(r"[^\w']+", " ", lowered).replace("_", " ").split()
    return [word.strip("'") for word in words if word.strip("'") not in {"", *FILLERS}]


@dataclass(frozen=True)
class Errors:
    wrong: int
    missing: int
    extra: int


def errors_between(said: list[str], heard: list[str]) -> Errors:
    """The fewest words to change, add and drop to turn what was said into what was heard."""
    row = [(extra, 0, 0, extra) for extra in range(len(heard) + 1)]
    for number, word in enumerate(said, start=1):
        above, row = row, [(number, 0, number, 0)]
        for place, other in enumerate(heard, start=1):
            cost, wrong, missing, extra = above[place - 1]
            differs = int(word != other)
            changed = (cost + differs, wrong + differs, missing, extra)
            cost, wrong, missing, extra = above[place]
            dropped = (cost + 1, wrong, missing + 1, extra)
            cost, wrong, missing, extra = row[place - 1]
            row.append(min(changed, dropped, (cost + 1, wrong, missing, extra + 1)))
    _, wrong, missing, extra = row[-1]
    return Errors(wrong, missing, extra)


def report() -> None:
    say("| Track | Model | WER % | Wrong | Missing | Extra | s/min | Peak MB | Language |")
    say("|---|---|---|---|---|---|---|---|---|")
    for reference in sorted(DATA.glob("*.txt")):
        track, language = reference.stem, reference.stem[:2]
        said = words_of(reference.read_text(encoding="utf-8"), language)
        for candidate in CANDIDATES:
            result = DATA / f"{track}.{candidate}.json"
            if not result.exists():
                continue
            measured = json.loads(result.read_text(encoding="utf-8"))
            heard = words_of(measured["text"], language)
            errors = errors_between(said, heard)
            wer = 100 * (errors.wrong + errors.missing + errors.extra) / len(said)
            russian = sum(bool(RUSSIAN_LETTERS.search(word)) for word in heard)
            taken_for = measured["language"] or (f"{russian} Russian" if language == "uk" else "")
            say(
                f"| {track} ({len(said)} words) | {candidate} | {wer:.1f} | {errors.wrong}"
                f" | {errors.missing} | {errors.extra}"
                f" | {measured['seconds'] / measured['minutes']:.1f} | {measured['peak_mb']}"
                f" | {taken_for} |"
            )


def say(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="download the recordings and write the tracks")
    measuring = commands.add_parser("measure", help="recognize every track with one model")
    measuring.add_argument("candidate", choices=CANDIDATES)
    commands.add_parser("report", help="print the errors, the time and the memory")
    asked = parser.parse_args()
    if asked.command == "prepare":
        prepare()
    elif asked.command == "measure":
        measure(asked.candidate)
    else:
        report()


if __name__ == "__main__":
    main()
