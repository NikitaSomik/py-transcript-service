# 0006. Audio is read through the `AudioStore` port and deleted once its transcription is final

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

LiveKit's Egress writes the participants' tracks as OGG/Opus files into the S3 storage
([0011](0011-recordings-are-kept-in-s3-storage-run-by-rustfs-in-development.md),
[go-meet-service 0004](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0004-the-creator-may-record-a-meeting-and-meet-hands-the-recording-to-transcript.md)).
A voice is personal data, and an hour of a participant's audio is tens of megabytes. Once a
transcript exists, nobody has asked to listen to the meeting again.

## Decision

- **The worker reads a track's audio through a port in the domain, `AudioStore`**, by the
  key Meet handed over; an S3 client is its adapter.
- **Transcript owns the files from the hand-over on**: once a transcription is `done` or
  `failed`, its files are deleted. A file that is already gone is not an error.
- **A deletion that does not happen is done later.** The transcription records whether its
  audio is gone, in the same transaction as its final status; the worker deletes the audio
  of final transcriptions that still have it before it claims new work. A worker killed
  between the two, or the S3 storage down at that moment, leaves the audio until the next
  round, not for good.
- **A failed transcription keeps no audio either.** It is not tried again by hand from the
  same files.

## Alternatives considered

- **Keeping the audio for listening back.** It would let a reader check a phrase against
  the voice, but it keeps every voice for good, with storage and an erasure duty, for a
  feature nobody asked for.
- **Keeping the audio of a failed transcription for a retry by hand.** It helps debugging,
  but a failure the worker could not recover from is usually a broken file, and the
  audio would need a deletion rule of its own.
- **An expiry rule on the bucket.** Deletes whatever is left after a set time without any
  code, but either too early for a queued transcription or too late for a voice, and the
  rule lives in the storage's settings rather than in Transcript.

## Consequences

- No audio outlives its transcription longer than it takes the S3 storage to answer a
  delete again: the worker retries on each round while it is down. The transcript is all
  that remains of a recording.
- Replaying a recording after a model change is impossible.
- Revisit when readers ask to hear a passage, or when a new model is worth running on old
  meetings.
