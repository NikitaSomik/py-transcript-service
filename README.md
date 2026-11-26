# py-transcript-service

![CI](https://github.com/NikitaSomik/py-transcript-service/actions/workflows/ci.yml/badge.svg)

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
| Where does the audio come from? | From meetings only: Meet hands a recording over on an internal endpoint once the meeting has ended | [0002](docs/adr/0002-transcript-transcribes-the-recordings-meet-hands-over.md) |
| What is a transcript? | One per meeting; each participant's track recognized on its own, phrases named by who said them, kept with no deletion in v1 | [0003](docs/adr/0003-a-transcript-belongs-to-its-meeting.md) |
| What recognizes speech? | faster-whisper, locally, behind `SpeechRecognizer`; the model's size chosen by a measurement | [0004](docs/adr/0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md) |
| How does the work run? | A job in PostgreSQL, claimed by a separate worker with `FOR UPDATE SKIP LOCKED`, with a lease and three tries | [0005](docs/adr/0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md) |
| What happens to the audio? | Read from MinIO through `AudioStore`, deleted once the transcription is final | [0006](docs/adr/0006-audio-is-read-from-minio-and-deleted-once-the-job-is-final.md) |
| Who reads a transcript? | Whoever may `view` the workspace, asked of the monolith; `404` out of reach, `503` when the monolith is down; read when the page loads | [0007](docs/adr/0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md) |
| What serves the API? | FastAPI on uvicorn, with the monolith's JSON:API responses | [0008](docs/adr/0008-the-http-api-is-served-by-fastapi.md) |
| How is it watched? | `/metrics` pulled by Prometheus from the API and the worker, JSON logs on standard output, `/health` and `/ready` | [0009](docs/adr/0009-transcript-exposes-prometheus-metrics-and-json-logs.md) |

The words are in the [glossary](GLOSSARY.md).

## What is here now

The rails only: the checks, CI and the setup for Claude Code. What Transcript does, and
how it talks to the monolith and Meet, is the next design.

## Running it

Python and its tools come from [uv](https://docs.astral.sh/uv/getting-started/installation/),
which installs the version in `.python-version` by itself.

```sh
uv sync --locked   # the virtual environment, from uv.lock
make verify        # everything CI runs
make help          # the other targets
```

## How a change is built

Design first, in rounds, then ADRs, tickets and one pull request per ticket:
[docs/workflow.md](docs/workflow.md). The rules for Claude Code are in
[CLAUDE.md](CLAUDE.md).
