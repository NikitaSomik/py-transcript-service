# py-transcript-service

![CI](https://github.com/NikitaSomik/py-transcript-service/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white)
![mypy](https://img.shields.io/badge/mypy-strict-brightgreen)

Transcript: the speech-to-text service of a task tracker, a Python service beside the
Symfony monolith [symfony-todo-app](https://github.com/NikitaSomik/symfony-todo-app) and
the meetings service [go-meet-service](https://github.com/NikitaSomik/go-meet-service).

Like its neighbours, the project is about the decisions behind it: each one is written
down with the alternatives that lost and what the choice costs.

## Decisions

Transcript's own records are in [docs/adr](docs/adr/README.md):

| Question | Answer | Record |
|---|---|---|
| How is the code checked? | ruff, `mypy --strict`, a test that keeps the domain free of I/O, pytest and pip-audit, run on the host through uv, the same in `make verify` and CI | [0001](docs/adr/0001-the-code-is-checked-by-ruff-mypy-and-an-architecture-test-through-uv.md) |
| Where does the audio come from? | From meetings only: Meet hands a recording over on `POST /internal/v1/recordings` with a token both hold, once the meeting has ended; the same meeting again changes nothing | [0002](docs/adr/0002-transcript-transcribes-the-recordings-meet-hands-over.md) |
| What is a transcript? | One per meeting; each participant's track recognized on its own, phrases named by who said them, with no way to delete one in v1: a request to delete is carried out by hand | [0003](docs/adr/0003-a-transcript-belongs-to-its-meeting.md) |
| What recognizes speech? | faster-whisper, locally, behind `SpeechRecognizer`; the model's size chosen by a measurement | [0004](docs/adr/0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md) |
| How does the work run? | A job in PostgreSQL, claimed by a separate worker with `FOR UPDATE SKIP LOCKED`, with a lease and three tries | [0005](docs/adr/0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md) |
| Where is the audio kept? | In storage reached through the S3 API only; RustFS in development; `/ready` checks it with an anonymous request | [0011](docs/adr/0011-recordings-are-kept-in-s3-storage-run-by-rustfs-in-development.md) |
| What happens to the audio? | Read through `AudioStore`, deleted once the transcription is final; a deletion that fails is done later by the worker | [0006](docs/adr/0006-audio-is-read-through-audiostore-and-deleted-once-the-job-is-final.md) |
| Who reads a transcript? | Whoever may `view` the workspace, asked of the monolith; `404` out of reach, `503` when the monolith is down; read when the page loads | [0007](docs/adr/0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md) |
| What serves the API? | FastAPI on uvicorn, with the monolith's JSON:API responses | [0008](docs/adr/0008-the-http-api-is-served-by-fastapi.md) |
| How is it watched? | `/metrics` pulled by Prometheus from the API and the worker, JSON logs on standard output, `/health` and `/ready` | [0009](docs/adr/0009-transcript-exposes-prometheus-metrics-and-json-logs.md) |
| How does the schema change? | SQL files shipped in the package, applied in order by `transcript migrate`, forward only | [0010](docs/adr/0010-migrations-are-sql-files-applied-by-transcripts-own-command.md) |

The words are in the [glossary](GLOSSARY.md).

## What is here now

The API and the worker as two commands of one image, PostgreSQL with its migrations, and
the S3 storage. The API answers `/health`, `/ready` and `/metrics`, and takes the
recordings Meet hands over; the worker serves its own `/metrics` and claims nothing yet.
Every log line is JSON on standard output, with the request's `X-Request-Id`.

### Taking a recording

Meet sends `POST /internal/v1/recordings` with `Authorization: Bearer <RECORDINGS_TOKEN>`
and the recording as plain JSON: the meeting's and the workspace's ids, the language
(`en`, `de`, `uk` or `null`), the tracks, each with the participant's user id, the file's
key in the S3 storage and when it started, and the ids of the users whose track was lost.
The first hand-over of a meeting queues its transcription and is answered `202`; the same
meeting again, with any valid recording, is answered `202` and changes nothing, two at once
included.
A recording with no track left is a transcription `failed` at once. nginx does not route
`/internal`.

The endpoint is described in [docs/openapi.json](docs/openapi.json), generated from the
code with `uv run python -m tests.openapi`; a test fails while the file is stale. It
refuses the way the monolith does, with a JSON:API error document:

| Status | When |
|---|---|
| `400` | The body is not a JSON object |
| `401` | No token, or not the one Transcript holds |
| `413` | The body is over 1 MiB |
| `415` | The body is not sent as `application/json` |
| `422` | A value is missing or malformed, each pointed at by `source.pointer`; or the recording has neither a track nor a lost user |
| `503` | PostgreSQL does not answer within two seconds; Meet hands the recording over again on its next round |

The body is read before the token is looked at, as FastAPI reads it before the checks of
an endpoint: a body over 1 MiB or not JSON is `413` or `400` with or without the token.
Its values are checked after the token.

## Running it

Python and its tools come from [uv](https://docs.astral.sh/uv/getting-started/installation/),
which installs the version in `.python-version` by itself. PostgreSQL and RustFS run in
Docker.

```sh
uv sync --locked   # the virtual environment, from uv.lock
make up            # the API, the worker, PostgreSQL and RustFS, migrations applied
make verify        # everything CI runs; the tests use the database of `make up`
make help          # the other targets
```

The image has one entrypoint, `transcript`, with a command:

| Command | Does | Variables |
|---|---|---|
| `transcript api` | Serves the API | `LISTEN_ADDR` (`host:port`), `DATABASE_URL` (`postgresql://…`), `S3_URL` (`http://…`, no credentials), `RECORDINGS_TOKEN` (the token Meet presents, a secret) |
| `transcript worker` | Runs the worker and serves its `/metrics` | `METRICS_LISTEN_ADDR` (`host:port`) |
| `transcript migrate` | Applies the SQL files of `src/transcript/postgres/migrations/` the database lacks, in order | `DATABASE_URL` |

Every variable is required; a missing or malformed one stops the process with its name.
Secrets go to `.env.local`, which compose reads and git ignores. Before the first
`make up`, give Transcript the token Meet will present, the same value Meet holds:

```sh
echo "RECORDINGS_TOKEN=$(openssl rand -hex 32)" >> .env.local
```

## How a change is built

Design first, in rounds, then ADRs, tickets and one pull request per ticket:
[docs/workflow.md](docs/workflow.md). The rules for Claude Code are in
[CLAUDE.md](CLAUDE.md).
