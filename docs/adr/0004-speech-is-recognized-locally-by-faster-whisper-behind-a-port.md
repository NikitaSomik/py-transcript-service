# 0004. Speech is recognized locally by faster-whisper, behind the `SpeechRecognizer` port

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Meetings are held in English, German and Ukrainian. Recordings are personal data; sending
them to a third party's API needs a processor agreement and costs per minute. Whisper's
models are published openly and run locally; faster-whisper runs them on the CPU or a GPU.
How accurate each size is in Ukrainian, and how fast it runs on our machine, has not been
measured here yet.

## Decision

- **Recognition runs inside Transcript's worker with faster-whisper**, behind a port in the
  domain, `SpeechRecognizer`: it takes one track's audio, which `AudioStore` read by its
  key, and the language or none, and returns the language and the phrases with their
  offsets; it also tells how long the audio lasts without decoding it, and what it is
  (model, revision, engine). faster-whisper is its adapter; no type of the library leaves
  it.
- **The model's size is chosen by a measurement**, not in advance: a sample of recordings
  in the three languages, run with each size on the machine Transcript runs on, compared
  on speed and on the errors a reader would notice. The result is a dated note here; the
  size is configuration.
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
  chunks of 20 take twice as long to their first segment.
- **A track longer than 240 minutes is refused before it is decoded**, by the length its
  container states: no meeting lasts that long. A file larger than 240 minutes at 128
  kbit/s (about 230 MB) is refused before it is read, by the size the S3 storage states.
- **Silence is skipped** by the model's voice activity filter, so a muted participant's
  track costs little.

## Alternatives considered

- **A hosted speech API (OpenAI, Deepgram, AssemblyAI).** No model to run and good
  accuracy, but every minute is paid, and every recording leaves our servers for a third
  party.
- **openai-whisper or whisper.cpp.** faster-whisper's own README reports it several times
  faster than the reference implementation at the same accuracy, which the measurement
  will check; whisper.cpp is reached from Python only through third-party bindings.
- **Chunks that overlap, with the phrases repeated at the border dropped.** No need to find
  a pause, but more code, and a phrase recognized differently in each of the two chunks is
  written twice.
- **A process for each transcription, killed on a stop.** It stops at any point, but every
  transcription loads the model again.
- **Choosing the model's size now.** Any size picked before measuring is a guess about
  speed on our hardware and about Ukrainian.

## Consequences

- The worker needs memory for the model and minutes of CPU per recording; one worker runs
  one transcription at a time ([0005](0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md)).
- The model does not see the text of the previous chunk, so a sentence cut in speech without
  a silence may lose or change a word at the cut.
- Another model or a hosted API is a second adapter of the same port.
- Revisit when transcripts take longer than readers wait, when Ukrainian errors show in
  use, or when a GPU is available.
