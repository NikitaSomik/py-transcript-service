# 0005. A transcription is a job in PostgreSQL, claimed by a separate worker with `FOR UPDATE SKIP LOCKED`

- Status: accepted
- Date: 2026-11-26
- Implemented in: #PR

## Context

Recognizing an hour of meeting takes minutes ([0004](0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md)),
far longer than a hand-over may wait ([0002](0002-transcript-transcribes-the-recordings-meet-hands-over.md)).
The work has to survive a restart, a worker killed halfway and a second worker started
beside the first. Transcript already keeps its data in PostgreSQL.

## Decision

- **A transcription is a row with a status: `queued`, then `processing`, then `done` or
  `failed`.** `done` and `failed` are final. The status changes only through the
  transcription's transitions in the domain.
- **The worker is a separate process, from the same image as the API**, started with
  another command. It takes one transcription at a time: in a short transaction,
  `SELECT … FOR UPDATE SKIP LOCKED` on the oldest `queued` one, marked `processing` with a
  lease.
- **A worker renews its lease while it works**, more often than twice a lease, so that a
  renewal PostgreSQL does not answer is tried again before the lease runs out, not at the
  instant it does; a lease lasts a day at most. A transcription whose lease has run out is `queued` again, so the work of a
  killed worker is picked up by the next one.
- **Each claim has an id, and every write of the claimed transcription names it**: the
  renewal, the final status with the phrases, the return to `queued`. A worker whose lease
  ran out while it still worked finds its claim gone, once the transcription was put back,
  and writes nothing, so the next worker's result stands alone. Until it is put back, the
  expired claim still holds it: no other worker can have claimed it. A fresh id rather than the number of the attempt: a
  transcription given back keeps its number, so the next claim would carry the same one.
- **A worker stopped by a signal gives its transcription back**: `queued`, without counting
  the attempt, since nothing failed. It stops recognizing after the segment it is on rather
  than finishing the track, which takes minutes.
  *Extended on 2026-12-24, in ticket 043: it also stops between the steps before the first
  segment, decoding and detecting the language, since a track is taken in chunks
  ([0004](0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md)).*
- **A transient failure (the S3 storage or the database not answering, the worker killed) is tried
  again, three times in all**; after the third the transcription is `failed`. A file that
  cannot be decoded, or a track longer than a meeting can be, is `failed` at once.
  *Extended on 2026-12-01, in ticket 042: a failed attempt before the last makes the next
  one wait, about 30 s after the first and 2 min after the second, each longer or shorter
  by up to a fifth, drawn from the transcription's id so that transcriptions that failed
  together do not come back together. A worker claims the oldest `queued` transcription
  whose next attempt is due; a newer one is claimed while an older one waits. Without the
  wait, a storage down for a minute spent all three attempts in seconds, and Meet hands a
  recording over once. A transcription given back by a stopped worker does not wait.*
- **An error nothing expects fails the attempt, not the worker**: the worker logs it with
  its traceback, counts the attempt as failed and goes on to the next transcription. A
  transcription that breaks the model every time is `failed` after three attempts, without
  restarting the worker or waiting out a lease each time; a bug in the worker's own loop,
  outside a transcription, still stops it, and the container is started again.
- **The phrases and the status `done` are written in one transaction.** A transcription
  that runs twice writes its phrases once.

## Alternatives considered

- **RabbitMQ, or Redis with a task library (Celery, RQ, Dramatiq).** Made for queues, but
  one more service to run and watch, and the job's state would live in two places, for a
  load of a few recordings a day.
- **Recognizing inside the API's process.** Nothing more to run, but a restart of the API
  loses the work, and the model's CPU competes with the requests.
- **Letting an unexpected error stop the worker, and the lease put the transcription back.**
  Nothing to catch, but each failure costs a restart with the model loaded again and a
  lease of waiting, and every transcription queued behind a broken one waits too.

## Consequences

- The table is the queue and the history of every transcription, readable with SQL.
- One worker means one transcription at a time; a second worker is another process of the
  same command, with nothing to change.
- A worker killed without its signal costs an attempt and a lease of waiting; one stopped by
  `SIGTERM` costs neither.
  *Extended on 2026-12-01, in ticket 042: the killed worker's transcription also waits
  before its next attempt, 30 s or 2 min from when it is put back.*
- Revisit when transcriptions wait in `queued` longer than they take to run, or when a
  second kind of job appears.
  *Extended on 2026-12-01, in ticket 042: a transcription waiting for its next attempt to
  be due is not counted in that wait. Revisit the waits when a transcription is `failed` on
  the S3 storage in the logs while the storage was back within minutes; each failed attempt
  logs when the next one is due.*
