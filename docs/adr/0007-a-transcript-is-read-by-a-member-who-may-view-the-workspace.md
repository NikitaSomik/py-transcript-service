# 0007. A transcript is read by whoever may `view` its workspace, asked of the monolith, and is read when its page loads

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Users sign in to the monolith, which sets the `access_token` cookie signed with RS256; Meet
verifies it with the public key (monolith 0035). What a user may do in a workspace is the
monolith's knowledge, which Meet asks on an internal endpoint (monolith 0036). A transcript
is ready minutes after its meeting has ended, and its reader is on the meeting's page.

## Decision

- **A transcript is read with `GET /api/v1/meetings/{id}/transcript`**, behind the same
  origin; nginx sends that path to Transcript and the rest of `/api/v1/meetings` to Meet
  (monolith 0039). The answer is a JSON:API document with the status, the users whose
  audio was lost and, once it is `done`, the language and the phrases. Until Meet has
  handed the recording over, the meeting has no transcript yet and the answer is `404`; the
  page knows from Meet that the meeting was recorded and has ended.
- **The access token is verified with the monolith's public key**, as in Meet; Transcript
  never holds the private key.
- **Every member of the workspace may read its transcripts**: Transcript asks the
  monolith's meeting-access endpoint with its own service token (monolith 0040) and needs
  `view`. A meeting without a transcript, a workspace the user is not a member of and a
  user without `view` are all `404`.
- **When the monolith does not answer, Transcript refuses with `503`**; it never guesses a
  permission.
- **The status is read when the page loads.** Transcript pushes nothing and the page does
  not poll: no server-sent events, no websocket, no notification in v1.

## Alternatives considered

- **A setting for who may read a workspace's transcripts.** Possible later; nobody needs
  a narrower circle yet.
- **A permission of its own, such as `read_transcripts`.** A new row in the monolith's
  role table for a rule that is the same as `view` today.
- **Polling, server-sent events or a websocket**, so that the page shows `done` by itself.
  Each is more to build and run for a wait of minutes after a meeting.
- **A notification through the monolith's Notification module.** The services share no
  event bus yet; it is a feature of its own.
- **Transcripts under a path of their own, `/api/v1/transcripts/{meetingId}`.** One prefix
  per service in nginx, but the transcript would be addressed apart from the meeting it
  belongs to.

## Consequences

- Reading a transcript costs one call to the monolith, like reading a meeting in Meet.
- A reader who stays on the page sees `processing` until they reload it.
- Revisit the push when readers say they miss that a transcript is ready, or when a second
  service consumes Transcript's facts.
