# 0006. Audio is read from MinIO through the `AudioStore` port and deleted once its transcription is final

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

LiveKit writes the participants' tracks as OGG/Opus files into MinIO
([go-meet-service 0004](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0004-the-creator-may-record-a-meeting-and-meet-hands-the-recording-to-transcript.md)).
A voice is personal data, and an hour of a participant's audio is tens of megabytes. Once a
transcript exists, nobody has asked to listen to the meeting again.

## Decision

- **The worker reads a track's audio through a port in the domain, `AudioStore`**, by the
  key Meet handed over; the MinIO client is its adapter.
- **Transcript owns the files from the hand-over on**: once a transcription is `done` or
  `failed`, its files are deleted. A file that is already gone is not an error.
- **A failed transcription keeps no audio either.** It is not tried again by hand from the
  same files.

## Alternatives considered

- **Keeping the audio for listening back.** It would let a reader check a phrase against
  the voice, but it keeps every voice for good, with storage and an erasure duty, for a
  feature nobody asked for.
- **Keeping the audio of a failed transcription for a retry by hand.** It helps debugging,
  but a failure the worker could not recover from is usually a broken file, and the
  audio would need a deletion rule of its own.

## Consequences

- No audio outlives its transcription; the transcript is all that remains of a recording.
- Replaying a recording after a model change is impossible.
- Revisit when readers ask to hear a passage, or when a new model is worth running on old
  meetings.
