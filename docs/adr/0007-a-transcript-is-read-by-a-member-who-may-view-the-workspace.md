# 0007. A transcript is read by whoever may `view` its workspace, asked of the monolith, and is read when its page loads

- Status: accepted, superseded in part by [0012](0012-transcript-keeps-a-members-access-in-memory-and-forgets-it-on-a-signal.md)
- Date: 2026-11-29
- Implemented in: #5

## Context

Users sign in to the monolith, which sets the `access_token` cookie signed with RS256; Meet
verifies it with the public key (monolith 0035). What a user may do in a workspace is the
monolith's knowledge, which Meet asks on an internal endpoint (monolith 0036). A transcript
is ready minutes after its meeting has ended, and its reader is on the meeting's page.

## Decision

- **A transcript is read with `GET /api/v1/meetings/{id}/transcript`**, behind the same
  origin; nginx sends that path to Transcript and the rest of `/api/v1/meetings` to Meet
  (monolith 0041). The answer is a JSON:API document with the status, the users whose
  audio was lost and, once it is `done`, the language and the phrases. Until Meet has
  handed the recording over, the meeting has no transcript yet and the answer is `404`; the
  page knows from Meet that the meeting was recorded and has ended.
- **The access token is verified with the monolith's public key**, as in Meet; Transcript
  never holds the private key. PyJWT checks it, with RS256 as the only algorithm it takes,
  an expiry and a user id in `sub` required.
- **Every member of the workspace may read its transcripts**: Transcript asks the
  monolith's meeting-access endpoint with its own service token (monolith 0042) and needs
  `view`. A meeting without a transcript, a workspace the user is not a member of and a
  user without `view` are all `404`.
  *Extended on 2026-12-05, in ticket 037: the endpoint is asked with the member's access
  token as well, without the user in its path (monolith 0045), and a token the monolith
  refuses, such as one logged out, is `401`.*
  *Extended on 2026-12-01, in ticket 024: the transcript's workspace is read first and the
  phrases only once the monolith allows `view`, so a user out of reach costs no read of
  them, and a slow read of them tells that user nothing. The leak through a monolith that
  is down stands, as the Consequences say.*
- **When the monolith does not answer, Transcript refuses with `503`**; it never guesses a
  permission.
- **The status is read when the page loads.** Transcript pushes nothing and the page does
  not poll: no server-sent events, no websocket, no notification in v1.
  *Superseded on 2026-12-30, in #42, as to the page: the web client asks again while the
  transcript is awaited, every 10 seconds at first and once a minute at most, for an hour
  ([its ADR 0021](https://github.com/NikitaSomik/ts-workspace-web/blob/main/docs/adr/0021-a-transcript-stands-on-its-meetings-page-and-shows-by-itself.md)).
  Transcript still pushes nothing.*

## Alternatives considered

- **A setting for who may read a workspace's transcripts.** Possible later; nobody needs
  a narrower circle yet.
- **A permission of its own, such as `read_transcripts`.** A new row in the monolith's
  role table for a rule that is the same as `view` today.
- **Polling, server-sent events or a websocket**, so that the page shows `done` by itself.
  Each is more to build and run for a wait of minutes after a meeting.
- **A notification through the monolith's Notification module.** The services share no
  event bus yet; it is a feature of its own.
- **The token parsed by hand with `cryptography` alone.** One dependency fewer, but some
  fifty lines of our own code that decide who is signed in, where a library with an
  allow-list of algorithms has been checked by many.
- **Transcripts under a path of their own, `/api/v1/transcripts/{meetingId}`.** One prefix
  per service in nginx, but the transcript would be addressed apart from the meeting it
  belongs to.

## Consequences

- Reading a transcript costs one call to the monolith, like reading a meeting in Meet.
  *Superseded in part by [0012](0012-transcript-keeps-a-members-access-in-memory-and-forgets-it-on-a-signal.md): an answer with permissions makes one call per member and workspace in five minutes, a refusal one in thirty seconds, and a failed call is not kept. Since ticket 037 (2026-12-05), one call per access token and workspace, never kept past the token's expiry. Since ticket 039 (2026-12-16), an answer with `view` is kept 15 minutes while the monolith's signals are followed, and one without `view` 30 seconds.*
- The transcript's workspace is found before the monolith is asked, since it names whom
  to ask: while the monolith is down, a meeting with a transcript answers `503` unless an
  answer for its reader is still kept, and one without answers `404`, and the two take
  different times. Meet reads a meeting the same
  way; what leaks is that a meeting id has a transcript, not what it says.
  *Extended on 2026-12-05, in ticket 037: for the same reason a token the monolith refuses,
  such as one logged out, is told `401` for a meeting with a transcript and `404` for one
  without. Accepted, as Meet accepts it: the holder needs a token the monolith signed that
  has not expired, and meeting ids are UUIDs. Closing it would take a monolith endpoint
  that checks a token without a workspace, and a second call on every miss.*
- A reader who stays on the page sees `processing` until they reload it.
  *Superseded on 2026-12-30, in #42: they see the transcript up to a minute after it is `done`.
  Each page that waits asks up to about 80 times in an hour, answered from the kept access for
  most of them.*
- Revisit the push when readers say they miss that a transcript is ready, or when a second
  service consumes Transcript's facts.
