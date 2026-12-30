# py-transcript-service

![CI](https://github.com/NikitaSomik/py-transcript-service/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white)
![mypy](https://img.shields.io/badge/mypy-strict-brightgreen)

Transcript: the speech-to-text service of a team workspace platform, a Python service beside
the Symfony monolith
[php-workspace-service](https://github.com/NikitaSomik/php-workspace-service) and the
meetings service [go-meet-service](https://github.com/NikitaSomik/go-meet-service).

Like its neighbours, the project is about the decisions behind it: each one is written
down with the alternatives that lost and what the choice costs.

## Decisions

Transcript's own records are in [docs/adr](docs/adr/README.md):

| Question | Answer | Record |
|---|---|---|
| How is the code checked? | ruff, `mypy --strict`, a test that keeps the domain free of I/O, pytest and pip-audit, run on the host through uv, the same in `make verify` and CI | [0001](docs/adr/0001-the-code-is-checked-by-ruff-mypy-and-an-architecture-test-through-uv.md) |
| Where does the audio come from? | From meetings only: Meet hands a recording over on `POST /internal/v1/recordings` with a token both hold, once the meeting has ended; the same meeting again changes nothing | [0002](docs/adr/0002-transcript-transcribes-the-recordings-meet-hands-over.md) |
| What is a transcript? | One per meeting; each participant's track recognized on its own, phrases named by who said them, with no way to delete one in v1: a request to delete is carried out by hand | [0003](docs/adr/0003-a-transcript-belongs-to-its-meeting.md) |
| What recognizes speech? | faster-whisper, locally, behind `SpeechRecognizer`; without a chosen language, the likeliest of English, German and Ukrainian; a track recognized in chunks of about 10 minutes, each cut at a pause, or at the quietest point where there is none; one over 240 minutes refused before it is decoded, a file over their size before it is read; the model Whisper `large-v3-turbo`, chosen by a [measurement](measurements/README.md), its weights pinned to a revision, and each transcript recording what recognized it | [0004](docs/adr/0004-speech-is-recognized-locally-by-faster-whisper-behind-a-port.md) |
| How does the work run? | A job in PostgreSQL, claimed by a separate worker with `FOR UPDATE SKIP LOCKED`, with a lease it renews and three tries, the next after about 30 s, then 2 min; a worker whose lease ran out writes nothing; a stopped worker gives its transcription back; an unexpected error fails the attempt, not the worker | [0005](docs/adr/0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md) |
| Where is the audio kept? | In storage reached through the S3 API only, in a bucket without versioning; beside the monolith the platform's shared storage, alone and in the tests a RustFS of its own; `/ready` checks it with an anonymous `GET /` | [0011](docs/adr/0011-recordings-are-kept-in-s3-storage-run-by-rustfs-in-development.md) |
| What happens to the audio? | Read through `AudioStore`, deleted once the transcription is final; a deletion that fails is done later by the worker | [0006](docs/adr/0006-audio-is-read-through-audiostore-and-deleted-once-the-job-is-final.md) |
| Who reads a transcript? | Whoever may `view` the workspace, asked of the monolith with Transcript's own token and the member's access token, and kept per token for up to 15 minutes while the monolith's signals are followed and 5 minutes while they are not, never past its expiry, forgotten when a signal names the member or the token; the access token verified with the monolith's public key, RS256 only; `401` for a token the monolith refuses, `404` out of reach, `503` when the monolith is down and nothing is kept; read when the page loads, and again by the page while it is awaited | [0007](docs/adr/0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md), [0012](docs/adr/0012-transcript-keeps-a-members-access-in-memory-and-forgets-it-on-a-signal.md) |
| How do the tests know what the monolith answers? | Its fake answers only with the monolith's samples of the meeting-access endpoint, and the fake broker delivers only its samples of the signals, checked against their schemas' required fields and bounds, all copied byte for byte into `docs/messages/`, a test replacing only the values of fields a sample holds; `bin/compare-monolith-messages` compares the copy with the monolith's `main` in CI on each pull request, on a push to `main` and daily | [monolith 0046](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0046-a-signal-for-the-services-leaves-as-json-under-a-type-name-of-ours.md), [monolith 0050](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0050-an-internal-endpoints-answers-have-samples-the-services-fakes-answer-with.md) |
| What serves the API? | FastAPI on uvicorn, with the monolith's JSON:API responses | [0008](docs/adr/0008-the-http-api-is-served-by-fastapi.md) |
| How is it watched? | `/metrics` pulled by Prometheus from the API and the worker, JSON logs on standard output that carry ids, never what people said, `/health` and `/ready` | [0009](docs/adr/0009-transcript-exposes-prometheus-metrics-and-json-logs.md) |
| How does the schema change? | SQL files shipped in the package, applied in order by `transcript migrate`, forward only | [0010](docs/adr/0010-migrations-are-sql-files-applied-by-transcripts-own-command.md) |

The words are in the [glossary](GLOSSARY.md).

## What is here now

The API and the worker as two commands of one image, PostgreSQL with its migrations, and
the S3 storage. The API answers `/health`, `/ready` and `/metrics`, takes the recordings
Meet hands over and gives a meeting's transcript to its readers; the worker transcribes
each queued recording with faster-whisper and serves its own `/metrics`.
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

### Transcribing a recording

The worker claims the oldest `queued` transcription whose next attempt is due with
`FOR UPDATE SKIP LOCKED`, so two workers take two transcriptions and neither waits on the
other. The claim marks it
`processing`, counts an attempt and holds it for a lease (`LEASE_SECONDS`), which the
worker renews every `LEASE_RENEWED_EVERY_SECONDS` while it works. For each track it reads
the file from the S3 storage, refuses one larger than 240 minutes at 128 kbit/s before
reading it and one longer than 240 minutes before decoding it, and
recognizes it in the meeting's language or, with none, in the likeliest of English, German
and Ukrainian. A phrase's start and end are the track's start plus their offsets; the
phrases of all tracks, in the order they started, and `done` are written in one
transaction. Without a chosen language the transcript takes the language of the track with
the most speech.

| What happens | What becomes of the transcription |
|---|---|
| Every track recognized, silent ones included | `done`; with every track silent, no phrases |
| A file missing, one that cannot be decoded, a track over 240 minutes or its size in bytes | `failed` at once |
| The S3 storage does not answer | `queued` again, its next attempt due after about 30 s, then 2 min; `failed` on the third attempt |
| An error nothing expects, such as a bug in the model | Logged with its traceback; `queued` again, its next attempt due after the same wait, `failed` on the third attempt; the worker goes on |
| PostgreSQL does not answer, or the worker is killed | Its lease runs out and the next round puts it back: `queued` again, its next attempt due after the same wait, or `failed` on the third attempt |
| The worker is stopped by `SIGTERM` | It stops after the segment it is on, or before the next step of a chunk of about 10 minutes (decoding, detecting the language, recognizing), and gives the transcription back: `queued`, claimed again at once, the attempt not counted |

A worker whose lease ran out while it still worked writes nothing: every write names its
claim, and a claim that no longer holds the transcription is refused, so the phrases are
written once.

Once a transcription is `done` or `failed`, the files of its tracks are deleted from the S3
storage: before each claim the worker deletes the audio that final transcriptions still
have, at most 100 files, and records each as gone. A file already gone is not an error.
When the S3 storage does not answer, the transcription stays final, new work is claimed, and
a later round deletes what is left.

The worker's `/metrics` counts transcriptions by final status, the time from
the hand-over to `done`, recognition seconds per minute of audio and the transcriptions
`queued`. The model is downloaded from Hugging Face, at the revision `WHISPER_MODEL_REVISION`
pins, into `WHISPER_MODELS_DIR` the first time the worker starts; compose keeps it in a
volume. `large-v3-turbo` is a download of 1.6 GB and takes about 2.6 GB of memory; for a
quick local run, start a smaller one, always with its own revision, given to compose by the shell and not
by `.env.local`:

```bash
WHISPER_MODEL=tiny WHISPER_MODEL_REVISION=d90ca5fe260221311c53c58e660288d3deb8d356 make up
```

Each transcript records the model, the revision and the engine that recognized it.

### Reading a transcript

The meeting's page sends `GET /api/v1/meetings/{id}/transcript` with the `access_token`
cookie the monolith set. Transcript verifies the token with the monolith's public key,
takes only RS256 and needs an expiry, a user id in `sub` and the token's id in `jti`, finds the transcript by its
meeting and asks the monolith what the user may do in the transcript's workspace:
`GET /internal/v1/workspaces/{id}/meeting-access`, with `TRANSCRIPT_SERVICE_TOKEN` in
`Authorization` and the member's access token in `Member-Access-Token`, so that the
monolith takes the user from the token and refuses one logged out
([0045](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0045-the-meeting-access-endpoint-is-asked-with-the-members-access-token.md)).
The answer is kept per access token and workspace: for a member with `view`, 15 minutes
while Transcript follows the monolith's signals and 5 minutes while it does not; 30
seconds for anyone else; and never past the token's expiry. A second device of the member
has a token of its own and gets an answer of its own; a failed call, or a token the
monolith refused, is not kept. A member with `view` gets a JSON:API document:

```json
{"jsonapi": {"version": "1.1"},
 "data": {"type": "transcripts", "id": "0194…",
  "attributes": {"status": "queued", "language": null, "lost_user_ids": [9], "phrases": [],
   "created_at": "2026-12-01T10:41:10+00:00", "finished_at": null},
  "relationships": {"meeting": {"data": {"type": "meetings", "id": "0193…"}}},
  "links": {"self": "/api/v1/meetings/0193…/transcript"}}}
```

The language, the phrases (each with its user id, start, end and text, in the order they
started) and `finished_at` come once the transcription is `done`. Times are in UTC, as the
monolith writes them; a phrase's times keep their milliseconds.

| Status | When |
|---|---|
| `401` | No cookie, or a token that is expired, forged, signed with another key or algorithm, names no user or has no `jti`, checked before anything else; or a token the monolith refuses, such as one logged out, which gets `404` for a meeting without a transcript, since Transcript looks for the transcript before it asks the monolith |
| `404` | The meeting has no transcript, the user is not a member of its workspace or may not `view` it, or the id is not a meeting's: the same answer for all |
| `503` | The monolith does not answer within two seconds or answers what Transcript cannot read, such as a refusal of Transcript's own service token, or PostgreSQL does not answer within two seconds: never a guess |

### Forgetting a member's access

The monolith publishes a signal when a member leaves a workspace or is removed from it
(`workspace.membership_ended`), when their role changes
(`workspace.member_permissions_changed`), and when an access token is logged out
(`auth.logged_out`), to the RabbitMQ fanout exchange `ACCESS_SIGNALS_EXCHANGE`
([monolith 0044](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0044-a-change-of-access-is-announced-to-the-services-as-a-signal-to-forget.md),
[0046](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0046-a-signal-for-the-services-leaves-as-json-under-a-type-name-of-ours.md)).
The API reads them through a queue of its own, named by the broker and deleted with its
connection, and forgets every answer kept for that member in that workspace, or for that
token in any workspace; the next read asks the monolith again. A signal while the monolith
is being asked lets the answer through to the reads waiting for it and keeps nothing. A
message of another type, or a body that is not the monolith's, is logged, acknowledged and
counted, and forgets nothing.

When the connection is lost, every answer kept is cut to 5 minutes from the loss, and the
API connects again after a random delay of up to 5 seconds, a range that doubles with each
refused attempt up to a minute; it empties what it keeps before it reads again. A broker
that is down never stops the API. `/metrics` counts the signals handled by type, the
messages not parsed, the connections and the emptyings. The samples and schemas of the
signals are copied from the monolith into `docs/messages/`, like those of the
meeting-access endpoint.

## Running it

Python and its tools come from [uv](https://docs.astral.sh/uv/getting-started/installation/),
which installs the version in `.python-version` by itself. PostgreSQL and RustFS run in
Docker; the API also needs the monolith's RabbitMQ for its signals.

```sh
uv sync --locked   # the virtual environment, from uv.lock
make up            # the API, the worker, PostgreSQL and RustFS, migrations applied
make verify        # everything CI runs; the tests use the database of `make up`
make help          # the other targets
```

The image has one entrypoint, `transcript`, with a command:

| Command | Does | Variables |
|---|---|---|
| `transcript api` | Serves the API | `LISTEN_ADDR` (`host:port`), `DATABASE_URL` (`postgresql://…`), `S3_URL` (`http://…`, no credentials), `RECORDINGS_TOKEN` (the token Meet presents, a secret), `ACCESS_TOKEN_PUBLIC_KEY` (the monolith's public key for access tokens, the key itself in PEM, not a path), `MONOLITH_URL` (where its internal endpoints answer, `http://…`, no credentials), `TRANSCRIPT_SERVICE_TOKEN` (what Transcript presents there, a secret the monolith holds under the same name), `RABBITMQ_URL` (the monolith's RabbitMQ, `amqp://…` or `amqps://…`, a secret since it holds the password), `ACCESS_SIGNALS_EXCHANGE` (the fanout exchange of the monolith's signals, `access_signals`) |
| `transcript worker` | Runs the worker and serves its `/metrics` | `METRICS_LISTEN_ADDR` (`host:port`), `DATABASE_URL`, `S3_URL`, `S3_BUCKET` (where Meet's Egress writes the tracks), `S3_REGION`, `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY` (the bucket's keys, the second a secret), `WHISPER_MODEL` (the model's size, such as `large-v3-turbo`), `WHISPER_MODEL_REVISION` (the commit of its weights on Hugging Face, 40 hex digits), `WHISPER_MODELS_DIR` (where the model is kept), `LEASE_SECONDS` and `LEASE_RENEWED_EVERY_SECONDS` (whole seconds, the lease a day at most, the renewal less than half the lease) |
| `transcript migrate` | Applies the SQL files of `src/transcript/postgres/migrations/` the database lacks, in order | `DATABASE_URL` |

Every variable is required; a missing or malformed one stops the process with its name.
Secrets go to `.env.local`, which compose reads and git ignores. Before the first `make up`,
give Transcript the token Meet will present, the same value Meet holds, and what it needs of
the monolith, from
[php-workspace-service](https://github.com/NikitaSomik/php-workspace-service) checked out
beside this repository:

```sh
{
  echo "RECORDINGS_TOKEN=$(openssl rand -hex 32)"
  echo "ACCESS_TOKEN_PUBLIC_KEY=\"$(cat ../php-workspace-service/config/jwt/public.pem)\""
  echo "TRANSCRIPT_SERVICE_TOKEN=$(grep '^TRANSCRIPT_SERVICE_TOKEN=' ../php-workspace-service/.env.local | cut -d= -f2-)"
  echo "MONOLITH_URL=http://nginx:8080"
  echo "RABBITMQ_URL=amqp://guest:guest@rabbitmq:5672/%2F"
  echo "S3_ACCESS_KEY_ID=transcript"
  echo "S3_SECRET_ACCESS_KEY=transcript-secret"
} >> .env.local
```

The S3 keys above are RustFS's in `compose.yaml`, for development only.

`MONOLITH_URL` is the port of the monolith's nginx that answers its internal endpoints, and
`RABBITMQ_URL` its RabbitMQ with the development user of its `docker-compose.yml`.
Plain `http://` is meant only for a network the services share and nobody else reaches,
as Docker's is, since the service token and the member's access token travel in headers;
across hosts, `https://`.
Without these variables the database and RustFS still run, which is all the tests need, and
the API keeps restarting with a log line that names the missing ones.

`make up` runs Transcript alone, on a RustFS of its own: a read of a transcript is answered
`503`, and the API keeps trying to connect to RabbitMQ. `make up-with-monolith` runs it
beside the monolith, whose stack is started first.

It adds `compose.monolith.yaml`, which joins the API to the monolith's network as
`transcript`, where Meet hands recordings over, and the worker as `transcript-worker`. Both
then use the platform's S3 storage, `s3` in the monolith's stack, where Meet's Egress writes
the recordings
([monolith 0054](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0054-one-s3-storage-serves-the-platform-from-the-monoliths-compose.md)),
with its development key in place of the one in `.env.local`, and Transcript's own RustFS does
not start. The tests need it: `docker compose up -d --wait rustfs` starts it alone and leaves
the API and the worker where they are.

The two ways share one database but not one storage. Change between them only when nothing is
`queued` or `processing`: a worker that finds no audio in its storage fails the transcription
for good.

## How a change is built

Design first, in rounds, then ADRs, tickets and one pull request per ticket:
[docs/workflow.md](docs/workflow.md). The rules for Claude Code are in
[CLAUDE.md](CLAUDE.md).
