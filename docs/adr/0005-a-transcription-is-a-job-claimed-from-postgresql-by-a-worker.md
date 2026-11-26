# 0005. A transcription is a job in PostgreSQL, claimed by a separate worker with `FOR UPDATE SKIP LOCKED`

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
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
- **A worker renews its lease while it works**; a transcription whose lease has run out is
  `queued` again, so the work of a killed worker is picked up by the next one.
- **A transient failure (the S3 storage or the database not answering, the worker killed) is tried
  again, three times in all**; after the third the transcription is `failed`. A file that
  cannot be decoded, or a track longer than a meeting can be, is `failed` at once.
- **The phrases and the status `done` are written in one transaction.** A transcription
  that runs twice writes its phrases once.

## Alternatives considered

- **RabbitMQ, or Redis with a task library (Celery, RQ, Dramatiq).** Made for queues, but
  one more service to run and watch, and the job's state would live in two places, for a
  load of a few recordings a day.
- **Recognizing inside the API's process.** Nothing more to run, but a restart of the API
  loses the work, and the model's CPU competes with the requests.

## Consequences

- The table is the queue and the history of every transcription, readable with SQL.
- One worker means one transcription at a time; a second worker is another process of the
  same command, with nothing to change.
- Revisit when transcriptions wait in `queued` longer than they take to run, or when a
  second kind of job appears.
