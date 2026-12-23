# 0011. Recordings are kept in storage reached through the S3 API, run by RustFS in development

- Status: accepted
- Date: 2026-11-26
- Implemented in: #2

## Context

LiveKit's Egress uploads each participant's track to storage that speaks the S3 API
([go-meet-service 0005](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0005-the-creator-may-record-a-meeting-and-meet-hands-the-recording-to-transcript.md)),
and Transcript reads and deletes them there
([0006](0006-audio-is-read-through-audiostore-and-deleted-once-the-job-is-final.md)).

MinIO was the S3 server first meant. Its community edition stopped shipping binaries and
images in October 2025, its repository was archived in April 2026, and its images left
Docker Hub in September 2026; the last one, of September 2025, is frozen on quay.io
([bex.co](https://bex.co/blog/2026/09/25/minio-docker-hub-removal-quay-repoint),
[Pinggy](https://pinggy.io/blog/minio_archived_self_hosted_s3_alternatives/)).

## Decision

- **The storage is reached through the S3 API only**, so that the server behind it can be
  changed without a line of Transcript or Meet.
- **Development and the tests run RustFS** (Apache-2.0, released, run the way MinIO was:
  one container, ports 9000 and 9001).
  *Extended on YYYY-MM-DD, in #PR: beside the monolith, Transcript uses the platform's
  shared storage in its compose
  ([monolith 0054](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0054-one-s3-storage-serves-the-platform-from-the-monoliths-compose.md));
  this RustFS serves the tests and Transcript run alone.*
- **The bucket is not versioned.** In a versioned one a delete by key leaves the audio there as
  an older version, while Transcript records it as gone.
  *Added on YYYY-MM-DD, in #PR.*
- **`/ready` asks the S3 endpoint over HTTP without credentials**: an S3 server refuses an
  anonymous request, and a refusal is an answer; a server error or no answer is not.
  *Extended on 2026-12-18, in #29: the request is `GET /`, not `HEAD /`. RustFS 1.0.7
  answers `HEAD /` with `501`, which read as a server error kept `/ready` at `503`; it
  refuses `GET /` with `403`, as S3 does. A test asks the RustFS of `make up`, since a fake
  answers only what it was told.*

## Alternatives considered

- **MinIO's last community image, from quay.io.** No change to anything written, but no
  fix will ever come, and the image may leave quay.io as it left Docker Hub.
- **SeaweedFS.** Mature and Apache-2.0, but run as several processes with a setup of its
  own, for a stack that needs one bucket.
- **Garage.** Small, but AGPL-3.0, and a cluster layout to set up before the first bucket.

## Consequences

- RustFS is younger than MinIO was; if it fails Egress's uploads or the S3 client, the
  server changes, not the code.
- `/ready` does not prove the bucket exists or the keys work; revisit when the S3 client
  arrives (ticket 024), with a `HEAD` on the bucket.
  *Extended on 2026-12-01, in ticket 024: the S3 client arrived in the worker only, which
  has no `/ready`; the API still reads no file, so its `/ready` stays anonymous. A worker
  with wrong keys tries each transcription three times and fails it, which its metrics
  show.*
