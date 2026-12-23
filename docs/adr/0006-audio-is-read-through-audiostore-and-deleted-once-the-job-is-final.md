# 0006. Audio is read through the `AudioStore` port and deleted once its transcription is final

- Status: accepted
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

LiveKit's Egress writes the participants' tracks as OGG/Opus files into the S3 storage
([0011](0011-recordings-are-kept-in-s3-storage-run-by-rustfs-in-development.md),
[go-meet-service 0005](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0005-the-creator-may-record-a-meeting-and-meet-hands-the-recording-to-transcript.md)).
A voice is personal data, and an hour of a participant's audio is tens of megabytes. Once a
transcript exists, nobody has asked to listen to the meeting again.

## Decision

- **The worker reads a track's audio through a port in the domain, `AudioStore`**, by the
  key Meet handed over; an S3 client is its adapter.
- **Transcript owns the files from the hand-over on**: once a transcription is `done` or
  `failed`, its files are deleted. A file that is already gone is not an error.
- **There is one way to delete: a round of the worker.** Each track records whether its
  audio is gone. Before it claims new work, the worker deletes the audio that final
  transcriptions still have, at most 100 files in a round so that a backlog does not keep
  the queue waiting; a round follows a finished transcription at once. A worker killed
  after the final status, or the S3 storage down at that moment, leaves the audio until a
  later round, not for good.
- **The S3 storage not answering ends the round's deletions, not the round**: new work is
  claimed, and the next deletions begin after the track they ended at, so that a file that
  can never be deleted does not keep the others, of its meeting or of another.
- **Workers do not take turns to delete.** Two may delete the same file at once; the second
  finds it gone, and both record so.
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
- **Deleting right after the final status as well as in a round.** While the worker
  runs it deletes no sooner, since the round follows at once, and it is a second path to
  keep right.

## Consequences

- No audio outlives its transcription longer than it takes the S3 storage to answer a
  delete again: the worker retries on each round while it is down. The transcript is all
  that remains of a recording.
- A deletion waits its turn with the transcriptions of its worker, and while the S3 storage
  is silent each round first waits out one delete, tried twice.
- A file that can never be deleted is seen only as a warning repeated in the logs. A count
  of final transcriptions that still have audio, among the worker's metrics, is needed once
  alerts are raised from them.
- Replaying a recording after a model change is impossible.
- Revisit when readers ask to hear a passage, or when a new model is worth running on old
  meetings.
