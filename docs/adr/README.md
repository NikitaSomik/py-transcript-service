# Architecture Decision Records

Each record captures one decision: the context that forced it, what was chosen, the
alternatives that lost and why, and what the choice costs.

The format is Michael Nygard's original ADR, extended with the "considered options" section
from [MADR](https://adr.github.io/madr/).

These are the decisions inside Transcript. A decision that changes the monolith or Meet, or
the contract between Transcript and either of them, is recorded in that service's
repository: [php-workspace-service](https://github.com/NikitaSomik/php-workspace-service/tree/main/docs/adr),
[go-meet-service](https://github.com/NikitaSomik/go-meet-service/tree/main/docs/adr).

A decision that was later revised is not deleted. It is marked as superseded and links to
the record that replaced it, so the history of how the design got here stays readable. A
decision withdrawn without a replacement is marked as deprecated.

Dates come from git history, and every record links the pull request that implemented it.
New records follow [the template](template.md), one decision each, and are written or
updated in the same pull request as the code. "Alternatives considered" lists only the
options that were really weighed. A new record gets a row in the table below.

A later change to a fact of an accepted record, which leaves its decision standing, is a
dated note in place: *Extended on 2026-12-01, in #12: …*. A changed decision is a new record
that supersedes the old one.

Statuses:

- **proposed** — written down, not implemented yet
- **accepted** — in force, matches the code
- **deprecated** — withdrawn, nothing replaced it
- **superseded** — replaced by the linked record

| # | Decision | Status | Date |
|---|---|---|---|
| [0001](0001-the-code-is-checked-by-ruff-mypy-and-an-architecture-test-through-uv.md) | The code is checked by ruff, `mypy --strict` and an architecture test, through uv, on the host and in CI alike | accepted | 2026-11-26 |
| [0002](0002-transcript-transcribes-the-recordings-meet-hands-over.md) | Transcript transcribes the recordings of meetings that Meet hands over on an internal endpoint | accepted | 2026-11-27 |
| [0003](0003-a-transcript-belongs-to-its-meeting.md) | A transcript belongs to its meeting, and each phrase to the participant who said it | accepted | 2026-11-26 |
| [0004](0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md) | Speech is recognized locally by faster-whisper, behind the `SpeechRecognizer` port | accepted | 2026-12-25 |
| [0005](0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md) | A transcription is a job in PostgreSQL, claimed by a separate worker with `FOR UPDATE SKIP LOCKED` | accepted | 2026-11-26 |
| [0006](0006-audio-is-read-through-audiostore-and-deleted-once-the-job-is-final.md) | Audio is read through the `AudioStore` port and deleted once its transcription is final | accepted | 2026-12-23 |
| [0007](0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md) | A transcript is read by whoever may `view` its workspace, asked of the monolith, and is read when its page loads | accepted, superseded in part by [0012](0012-transcript-keeps-a-members-access-in-memory-and-forgets-it-on-a-signal.md) | 2026-11-29 |
| [0008](0008-the-http-api-is-served-by-fastapi.md) | The HTTP API is served by FastAPI on uvicorn | accepted | 2026-11-26 |
| [0009](0009-transcript-exposes-prometheus-metrics-and-json-logs.md) | Transcript exposes Prometheus metrics and writes JSON logs, for the observability stack to collect | accepted | 2026-11-26 |
| [0010](0010-migrations-are-sql-files-applied-by-transcripts-own-command.md) | Migrations are SQL files applied in order by Transcript's own command | accepted | 2026-11-26 |
| [0011](0011-recordings-are-kept-in-s3-storage-run-by-rustfs-in-development.md) | Recordings are kept in storage reached through the S3 API, run by RustFS in development | accepted | 2026-11-26 |
| [0012](0012-transcript-keeps-a-members-access-in-memory-and-forgets-it-on-a-signal.md) | Transcript keeps a member's access in memory for minutes, and forgets it on the monolith's signal | accepted | 2026-12-01 |
