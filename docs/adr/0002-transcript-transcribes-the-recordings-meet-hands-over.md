# 0002. Transcript transcribes the recordings of meetings that Meet hands over on an internal endpoint

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Transcript turns speech into text for the task tracker. The first thing worth transcribing
is a meeting: Meet runs the meetings and, by its own decision, records them when the
creator asks
([go-meet-service 0004](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0004-the-creator-may-record-a-meeting-and-meet-hands-the-recording-to-transcript.md)).
LiveKit writes each participant's audio as its own file in the S3 storage; Meet learns when each
file is finished and when the meeting has ended. Transcript has to learn which files make
up a meeting's recording without talking to LiveKit, which only Meet does
([go-meet-service 0001](https://github.com/NikitaSomik/go-meet-service/blob/main/docs/adr/0001-livekit-carries-the-media-behind-a-port.md)).

## Decision

- **In v1 the only source of audio is a meeting recorded by Meet.** Members do not upload
  files; another source is a decision of its own when it is needed.
- **Meet hands a recording over with `POST /internal/v1/recordings`**, once the meeting has
  ended and every file of it is finished. The body is plain JSON: the meeting's id, its
  workspace's id, the language the creator chose or none, the tracks, each with the
  participant's user id, the file's key in the S3 storage and when the track started, and the
  users whose track was lost. A recording with no track left is a transcription that is
  `failed` at once.
- **The endpoint is internal**: under `/internal`, reachable on the private network only;
  nginx does not route it from outside. Meet proves itself with a service token in a
  header, a secret held in both services' environments; a call without it, or with a wrong
  one, is `401`.
- **A hand-over is idempotent by meeting.** The first one creates the transcription and is
  answered `202`; the same meeting again changes nothing and is answered `202` too, so
  that Meet, which repeats a hand-over until it is answered, never makes two. A body that
  is not a recording (neither tracks nor lost ones, an empty key, a malformed id) is
  `422`.
- **A recording is bounded by its meeting.** A meeting lasts at most what its plan allows
  (240 minutes on Business, monolith 0036), so a track longer than 240 minutes is not a
  meeting's track: its transcription fails without being sent to the model.
- **There is no monthly quota of transcription minutes in v1.** The meeting's limit
  already bounds each recording.

## Alternatives considered

- **Members upload audio files.** It was the first idea; it needs size and format checks,
  an upload endpoint and a permission for it, for a source nobody asked for once
  recordings come from Meet.
- **Meet uploads the files' bytes to Transcript.** Every recording would travel through
  Meet twice, as a stream Meet has to hold, for files that are already in the S3 storage.
- **An event on RabbitMQ.** Neither service consumes RabbitMQ, and the monolith's messages
  are PHP-serialized (monolith 0036); a queue between two services for one message a
  meeting is more to run than an HTTP call that Meet repeats.
- **Transcript receives LiveKit's `egress_ended` webhook itself.** It would learn of the
  files without Meet, but LiveKit would be known in two services, and Transcript would
  have to work out on its own when a meeting is over.
- **A monthly quota of minutes per plan, asked from the monolith.** It bounds the cost of
  the model per workspace, but it needs a counter in Transcript, a new limit in the
  monolith's plans and an answer for the meeting that runs over it, before anyone has paid
  for a minute.

## Consequences

- Transcript depends on Meet for its input and has nothing to do while no meeting is
  recorded. A second source (an upload, a voice note on a task) adds a second way in, and
  the recording stops being the only shape of input.
- Meet has to keep a hand-over until it is answered; a Transcript that is down delays
  transcripts, it does not lose them.
- Revisit the quota when the model's cost per month shows in the bill, or a workspace
  records far more than the others.
