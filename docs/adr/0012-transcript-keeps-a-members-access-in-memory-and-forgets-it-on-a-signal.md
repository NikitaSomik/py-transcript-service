# 0012. Transcript keeps a member's access in memory for minutes, and forgets it on the monolith's signal

- Status: proposed — supersedes in part [0007](0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md)
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #6 (step 1), #12 (keys)

## Context

Every read of a transcript asks the monolith's meeting-access endpoint whether the reader
may `view` the workspace ([0007](0007-a-transcript-is-read-by-a-member-who-may-view-the-workspace.md)),
so the monolith's load and latency follow every read. The monolith's records
[0043](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0043-the-services-keep-a-members-access-for-minutes-instead-of-asking-on-every-request.md),
[0044](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0044-a-change-of-access-is-announced-to-the-services-as-a-signal-to-forget.md)
and
[0045](https://github.com/NikitaSomik/php-workspace-service/blob/main/docs/adr/0045-the-meeting-access-endpoint-is-asked-with-the-members-access-token.md)
decide what the services may keep, for how long, and which signals make them forget it.
This record decides how Transcript does it. The domain asks through the `Access` protocol,
and `MonolithAccess` answers it over HTTP with a timeout.

## Decision

- **A package of its own, `transcript.accesscache`, implements `Access` around another
  `Access`**, the monolith's adapter. The domain, the protocol and `transcript.http` do not
  change; `transcript.main` wires the cache in front of the adapter.
- **Answers live in a `dict` owned by the event loop**: 5 minutes for an answer with
  permissions and 30 seconds for one without, and, once keys are tokens (step 2), never
  past the token's expiry. The clock is passed in, so tests move time instead of sleeping.
- **Concurrent misses for the same key await one call**: the first miss starts the call as
  an `asyncio.Task` stored for the key, and every miss awaits it through `asyncio.shield`,
  so that a reader who leaves does not cancel the call for the others. No dependency is
  added for it.
- **A failed call is not kept.** `AccessUnknownError` reaches the domain as today, and the
  read is refused with `503`.
- **Expired answers are swept once a minute** by a task that the API's process starts
  around its server, and stops and awaits, with the calls still in flight, when the server
  ends.
- **Signals (step 2).** A consumer in `transcript.accesssignals` reads Transcript's own
  queue on the monolith's fanout exchange and tells the cache to forget a member in a
  workspace, or a token. Each forget raises a generation counter, so that an answer asked
  before the signal and returned after it is not stored. While the consumer is
  disconnected, no answer lives more than 5 minutes; it reconnects after a random delay and
  empties the cache before it reads. RabbitMQ is reached with `aio-pika`, a new dependency agreed with this
  record and pinned in `uv.lock`. With signals, an answer with permissions lives 15
  minutes.
- **Keys (step 2).** Once the endpoint is asked with the member's access token (monolith
  0045), the protocol takes the token instead of the user id, and answers are kept per
  token and workspace. An answer's lifetime runs on the monotonic clock; the wall clock is
  read once, when the answer is kept, to cap it by the token's expiry, which is a moment on
  it. Setting the wall clock back neither lengthens an answer nor brings back one that
  expired, and an answer found expired is forgotten at once. A token the monolith refuses is
  `AccessTokenRefusedError`, answered `401` and not kept.
- **"Keeps no copy" means no copy in the database.** Transcript still stores no members,
  roles or plans; an answer kept in memory, for minutes, is a cache of the monolith's
  decision.

## Alternatives considered

- **The cache inside `MonolithAccess`.** One package fewer, but the HTTP adapter would mix
  transport with keeping time, and its tests would need a fake clock and a fake server at
  once.
- **A cache in `transcript.domain`.** The domain would learn about expiry and signals;
  `tests/test_architecture.py` would also refuse the RabbitMQ import there.
- **`cachetools` or `aiocache`.** A dependency for a dictionary with expiry and one future
  per key, which the standard library already gives.
- **Redis owned by Transcript, shared by its instances.** Misses would not multiply with
  instances, at the price of a container on the request path. Revisit at more than five
  instances, as monolith 0043 says.

## Consequences

- A read whose answer is kept costs no call to the monolith. 0007's consequence, "reading a
  transcript costs one call to the monolith", becomes one call per member and workspace in
  five minutes. 0007's status line says so.
- A removed member keeps reading transcripts for up to 5 minutes until signals exist. With
  signals, for seconds after, or for up to 5 minutes while the consumer is disconnected.
- The API process runs a sweeping task, and with step 2 a RabbitMQ connection, each owned
  by the API's process around its server.
- Reads that share one call send the monolith the `request_id` of the read that started it;
  the others' ids do not reach the monolith's logs.
- Tests cover: a hit and a miss; two concurrent misses making one call; a refusal kept 30
  seconds and an answer kept 5 minutes; a failure not kept; with step 2, a signal while a
  call is in flight, a disconnect that shortens answers to 5 minutes, and a reconnect
  that empties the cache.
