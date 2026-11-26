# 0006. Audio is read from the S3 storage through the `AudioStore` port and deleted once its transcription is final

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

LiveKit's Egress writes the participants' tracks as OGG/Opus files into storage that speaks
the S3 API ([go-meet-service 0004](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0004-the-creator-may-record-a-meeting-and-meet-hands-the-recording-to-transcript.md)).
A voice is personal data, and an hour of a participant's audio is tens of megabytes. Once a
transcript exists, nobody has asked to listen to the meeting again.

MinIO was the S3 server first meant. Its community edition stopped shipping binaries and
images in October 2025, its repository was archived in April 2026, and its images left
Docker Hub in September 2026; the last one, of September 2025, is frozen on quay.io
([bex.co](https://bex.co/blog/2026/09/25/minio-docker-hub-removal-quay-repoint),
[Pinggy](https://pinggy.io/blog/minio_archived_self_hosted_s3_alternatives/)).

## Decision

- **The storage is reached through the S3 API only**, so that the server behind it can be
  changed without a line of Transcript or Meet. Development and the tests run **RustFS**
  (Apache-2.0, released, run the way MinIO was: one container, ports 9000 and 9001).
- **The worker reads a track's audio through a port in the domain, `AudioStore`**, by the
  key Meet handed over; an S3 client is its adapter.
- **Transcript owns the files from the hand-over on**: once a transcription is `done` or
  `failed`, its files are deleted. A file that is already gone is not an error.
- **A failed transcription keeps no audio either.** It is not tried again by hand from the
  same files.

## Alternatives considered

- **MinIO's last community image, from quay.io.** No change to anything written, but no
  fix will ever come, and the image may leave quay.io as it left Docker Hub.
- **SeaweedFS.** Mature and Apache-2.0, but run as several processes with a setup of its
  own, for a stack that needs one bucket.
- **Garage.** Small, but AGPL-3.0, and a cluster layout to set up before the first bucket.
- **Keeping the audio for listening back.** It would let a reader check a phrase against
  the voice, but it keeps every voice for good, with storage and an erasure duty, for a
  feature nobody asked for.
- **Keeping the audio of a failed transcription for a retry by hand.** It helps debugging,
  but a failure the worker could not recover from is usually a broken file, and the
  audio would need a deletion rule of its own.

## Consequences

- No audio outlives its transcription; the transcript is all that remains of a recording.
- Replaying a recording after a model change is impossible.
- RustFS is younger than MinIO was; if it fails Egress's uploads or the S3 client, the
  server changes, not the code.
- Revisit when readers ask to hear a passage, or when a new model is worth running on old
  meetings.
