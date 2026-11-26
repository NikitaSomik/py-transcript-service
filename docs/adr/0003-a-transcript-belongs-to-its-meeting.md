# 0003. A transcript belongs to its meeting, and each phrase to the participant who said it

- Status: proposed
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

A recording is one audio file per participant ([0002](0002-transcript-transcribes-the-recordings-meet-hands-over.md)).
Readers open a transcript from its meeting's page, and anyone in the workspace may read it.
Transcript keeps no copy of users, workspaces or meetings; it refers to them by id
(`CLAUDE.md`). A transcript is a record of what people said, and nobody has asked for
deleting one yet.

## Decision

- **A meeting has at most one transcript**, found by the meeting's id. The transcript
  keeps the meeting's id and its workspace's id, the latter so that access is asked of the
  monolith without asking Meet.
- **Each participant's track is recognized on its own**, and every phrase keeps the user id
  of the participant whose track it came from, its start and its end in the meeting's
  time (the track's start plus the phrase's offset). The transcript is the phrases of all
  tracks in the order of their start.
- **A transcript is kept for as long as Transcript runs.** There is no way to delete one in
  v1; a request to delete one is carried out by hand. A meeting is never deleted in Meet
  either: it only ends.

## Alternatives considered

- **One mixed track for the whole meeting.** One file and one recognition, but the model
  does not know who speaks: naming speakers would take a diarization model, which guesses
  and fails where people talk over each other.
- **Meet keeps the transcript's id on its meeting.** Meet would have to know of Transcript
  and change its meeting for each transcript; the link would point from the owner of
  meetings to the owner of transcripts, against the direction of the hand-over.
- **A transcript keyed by the user who recorded it.** A meeting has many participants and
  one transcript, and access goes by workspace, not by person, so a user id does not find
  the transcript of a meeting.
- **A general source (`source_type`, `source_id`).** Room for an upload or a voice note,
  which do not exist; when one does, the key changes with it.
- **Deleting a transcript, by the creator or by `manage_workspace`.** It answers a right to
  erasure, but needs a permission rule and an endpoint before the first request.

## Consequences

- A phrase names who said it without a diarization model, at the cost of one recognition
  per track and a merge by time; overlapping speech stays two phrases.
- A participant who left and joined again has two tracks; both carry the same user id.
- Without deletion, an erasure request is a manual job in the database. Revisit it with the
  first such request, or when a customer asks for retention rules.
