---
name: run-transcript
description: Start Transcript beside the monolith and drive it over HTTP - a recording handed over as Meet does, the transcript read by a member and refused to a stranger - locally or in a Claude Code cloud session. Use to see a change working in the running service, for /run and /verify.
---

# Run Transcript

Transcript answers on `http://localhost:8082` (the API) and `127.0.0.1:9100` (the
worker's metrics). Reading a transcript needs the monolith's access token and its internal
endpoint, and the API follows the monolith's RabbitMQ. So Transcript runs beside the
monolith, from [php-workspace-service](https://github.com/NikitaSomik/php-workspace-service)
checked out in `../php-workspace-service`, on the monolith's network and on its S3 storage. Meet is
not needed: the smoke script hands a recording over as Meet would.

## Start

The monolith first, as its run skill says
(`../php-workspace-service/.claude/skills/run-workspace/SKILL.md`), with
`TRANSCRIPT_SERVICE_TOKEN` in its `.env.local`.

Locally, write `.env.local` as the README's "Running it" says, then:

```sh
make build
make up-with-monolith
```

The image holds a copy of the code, so `make build` comes first after each change. `make up`
alone starts Transcript without the monolith, on its own RustFS; the README says what to mind
when changing between the two. The tests use that RustFS: beside the monolith, start it with
`docker compose up -d --wait rustfs`.

In a cloud session (`CLAUDE_CODE_REMOTE=true`) the image cannot be built as it is: Docker
is not started, Docker Hub limits the session's address, GitHub's container registry is
out of reach, and the build reaches the network only through the session's proxy. Run
instead, from the repository root:

```sh
.claude/skills/run-transcript/cloud-up.sh
```

It starts Docker with `mirror.gcr.io` as its registry mirror, makes uv's image from the uv
on the host, builds Transcript's image from its own Dockerfile with the proxy and its
certificate added in front, writes `.env.local` from the monolith's, starts the API and the
worker beside the monolith, and Transcript's own RustFS for the tests. It stops with a message when the
monolith is not running, and refuses to run outside a cloud session, where it would
overwrite a local `.env.local` and Docker's settings.

Ready means `curl -i http://localhost:8082/health` answers `200` and `docker compose ps`
shows `api` and `worker` up, not restarting. A restarting one names its missing variables
in `docker compose logs`.

## Drive it

```sh
.claude/skills/run-transcript/smoke.sh
```

It logs in two users of the monolith, `smoke-member@example.com` and
`smoke-stranger@example.com`, registering them on the first run, and creates a workspace.
Then it hands over a recording of a new meeting with the API's `RECORDINGS_TOKEN`, after
a wrong token is refused with `401`, reads the transcript as the member, and checks that
the stranger gets `404`. The recording has no tracks, only a lost participant, so its
transcript is `failed` at once, with no recognition. The worker still loads the Whisper
model when it starts, and downloads it from Hugging Face into its volume the first time;
in a cloud session it is `tiny`, since nothing is recognized.
Each step prints its status; the script exits `1` at the first unexpected one, with the
body.

For the change at hand, add the requests that reach it, in the same way: a member's cookie
jar from the monolith's login on `http://localhost`, sent to `http://localhost:8082` (the
cookie is for `localhost`, so `127.0.0.1` gets `401`). A recording with tracks needs their
audio in the `recordings` bucket of the monolith's S3 storage, `http://127.0.0.1:9000`.

## Stop

```sh
make down
```

Stop Transcript before the monolith: the monolith's network cannot be removed while
Transcript is on it.

Never `docker compose down -v`: it deletes the database and the recordings.

## When it fails

- `503` on a read: the API is not on `workspace-network`, started with `make up`, or its
  `TRANSCRIPT_SERVICE_TOKEN` differs from the monolith's.
- `401` on a read with a valid login: the request went to `127.0.0.1`, or
  `ACCESS_TOKEN_PUBLIC_KEY` is not the monolith's current `config/jwt/public.pem`.
- `429` on registration: the monolith's limit of ten an hour; its run skill says how to
  clear it.
