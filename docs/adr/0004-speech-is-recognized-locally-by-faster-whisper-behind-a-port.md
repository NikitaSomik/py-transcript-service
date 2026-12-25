# 0004. Speech is recognized locally by faster-whisper, behind the `SpeechRecognizer` port

- Status: accepted
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Meetings are held in English, German and Ukrainian. Recordings are personal data; sending
them to a third party's API needs a processor agreement and costs per minute. Whisper's
models are published openly and run locally; faster-whisper runs them on the CPU or a GPU.
Their sizes differ in accuracy, in Ukrainian above all, and in speed, and other open models
know the three languages too.

## Decision

- **Recognition runs inside Transcript's worker with faster-whisper**, behind a port in the
  domain, `SpeechRecognizer`: it takes one track's audio, which `AudioStore` read by its
  key, and the language or none, and returns the language and the phrases with their
  offsets; it also tells how long the audio lasts without decoding it, and what it is
  (model, revision, engine). faster-whisper is its adapter; no type of the library leaves
  it.
- **The model is Whisper `large-v3-turbo`, chosen by a measurement**: 49 minutes of open
  recordings in the three languages, compared on the errors a reader would notice, on speed
  and on memory ([measurements](../../measurements/README.md), 2026-12-25). It gets 9.3% of
  the words wrong, 8.8% in Ukrainian, and takes about 10 minutes for an hour of audio and
  2.6 GB of memory on the 4 CPU cores of a cloud session, as there is no deploy
  target yet; `small` gets 17.7% wrong in Ukrainian and is no faster.
  The model comes from a publisher known for speech recognition: OpenAI's weights,
  converted by Mobius Labs (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, today in
  Dropbox's account on Hugging Face), the repository that faster-whisper itself downloads
  under this name. It is configuration, and
  `compose.yaml` holds it.
- **The model does not get its own earlier text** (`condition_on_previous_text=False`). With
  it, faster-whisper's default, the model ended four of the six measured tracks with words
  nobody said, which a transcript would credit to a participant; without it, none.
- **The model's weights are pinned to a revision** of their repository on Hugging Face, a
  commit hash in the configuration beside the size: a size alone names whatever weights
  the repository holds when the worker starts.
- **Each transcript records what recognized it**: the model, the revision of its weights
  and the engine (the versions of faster-whisper and CTranslate2, the device and the
  precision), written with `done`. The configuration chooses the model for what is
  recognized next; only the transcript remembers what recognized it, once the
  configuration has changed. The API does not show it: it is for comparing models and
  finding the transcripts to recognize again.
- **The language is the one the creator chose when starting the meeting**, for every
  track; with none chosen, it is detected on each track by itself, in its first 30
  seconds of speech, as the likeliest of English, German and Ukrainian, since on Ukrainian
  speech Whisper often finds Russian. The speech is gathered from as many chunks as it
  takes, before any is recognized: by one word said early in a silent track, Whisper takes
  Ukrainian for English. A track without speech has none.
- **A track is decoded and recognized in chunks of 10 to 10.5 minutes, each cut at a
  pause.** The cut is in the middle of the longest silence of the 30 seconds after the
  tenth minute, as faster-whisper's voice activity detector (Silero) hears it, or, in
  speech without a silence, at its quietest point. So the worker never holds a whole
  track in memory and, told to stop, stops after the step it is on: decoding, detecting
  the language, the voice activity filter with the model's first segment, or a segment.
  Each takes seconds, where the same steps on a whole track of 240 minutes outlast the
  30 seconds Docker gives a stop. Measured with the `tiny` model on 4 CPU cores, on a
  track of 240 minutes: whole, the worker was killed for want of memory past 13 GB; in
  chunks it peaks at 1.1 GB and ends about 4 seconds after a stop at the latest. Chunks
  of 5 minutes save no memory, since the detector hears over 5 minutes at once, and
  chunks of 20 take twice as long to their first segment. With `large-v3-turbo` the longest
  step, up to the first segment of a chunk, took 6.7 seconds.
- **A track longer than 240 minutes is refused before it is decoded**, by the length its
  container states: no meeting lasts that long. A file larger than 240 minutes at 128
  kbit/s (about 230 MB) is refused before it is read, by the size the S3 storage states.
- **Silence is skipped** by the model's voice activity filter, so a muted participant's
  track costs little.

## Alternatives considered

- **A hosted speech API (OpenAI, Deepgram, AssemblyAI).** No model to run and good
  accuracy, but every minute is paid, and every recording leaves our servers for a third
  party.
- **NVIDIA's Parakeet v3.** Seven times faster than `large-v3-turbo` and about as accurate,
  but it left whole English sentences out, takes no language, and runs without PyTorch only
  from a conversion made by one developer.
- **Parakeet Ultra**, Parakeet v3 trained further by Moondream. The best of the measurement:
  8.3% of the words wrong, almost four times faster than `large-v3-turbo`. But its conversion
  for the CPU is one enthusiast's, and it takes no language: of 80 Ukrainian clips of one
  second, it wrote 9 in Latin or Russian letters.
- **openai-whisper or whisper.cpp.** faster-whisper's own README reports it several times
  faster than the reference implementation at the same accuracy; whisper.cpp is reached
  from Python only through third-party bindings.
- **Chunks that overlap, with the phrases repeated at the border dropped.** No need to find
  a pause, but more code, and a phrase recognized differently in each of the two chunks is
  written twice.
- **A process for each transcription, killed on a stop.** It stops at any point, but every
  transcription loads the model again.

## Consequences

- The worker needs memory for the model and minutes of CPU per recording; one worker runs
  one transcription at a time ([0005](0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md)).
- In the English meetings the model left out 8% of the words, twice as many as Parakeet Ultra.
- The model does not see the text of the previous chunk, so a sentence cut in speech without
  a silence may lose or change a word at the cut.
- Another model or a hosted API is a second adapter of the same port.
- Revisit when transcripts take longer than readers wait, when Ukrainian errors show in
  use, when a GPU is available, or when a known publisher offers Parakeet Ultra, or a model
  as good, ready for the CPU.
