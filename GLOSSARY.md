# Glossary

The words of Transcript, as code, ADRs, the API and conversations use them. A name in the
code takes its words from here; a word under _Avoid_ is not used for that thing. A new term
is added here when it is settled, in the same pull request.

The words Transcript shares with the monolith and Meet (user, workspace, member,
permission, plan, meeting) mean what the monolith's
[glossary](https://github.com/NikitaSomik/php-workspace-service/blob/main/GLOSSARY.md) and
Meet's [glossary](https://github.com/NikitaSomik/go-meet-service/blob/main/GLOSSARY.md) say
and are not redefined here.

## Transcripts

**Access**:
The monolith's answer about one member in one workspace, asked with the member's access
token: their permissions there. Transcript keeps it in memory per token, never past the
token's expiry: for up to 15 minutes while it follows the monolith's signals, 5 minutes
while it does not, 30 seconds without `view`; it forgets it on the monolith's signal.
_Avoid_: authorisation, rights, session

**Signal (to forget)**:
A message from the monolith that a member's access, or a token, changed; it carries no
permissions, and Transcript only forgets what it keeps.
_Avoid_: event (for this message), invalidation, sync

**Transcript**:
The text of what was said in a meeting's recording: its phrases, in the order they
started. One per meeting at most.
_Avoid_: transcription (for the result), text, protocol

**Recording**:
The audio of one meeting, as Meet hands it over: its tracks, each a file in the S3
storage; a participant who joined more than once has more than one.
_Avoid_: upload, audio file (for the whole), media

**Track**:
One participant's audio in a recording, from when their microphone joined the meeting
to when they left; a participant who joins again has a second track.
_Avoid_: channel, stream, file (for the track itself)

**Lost track**:
A track whose recording failed in LiveKit, so no file of it is left; the recording names
only its user, and nothing of it is transcribed.
_Avoid_: missing track, failed track

**Hand-over**:
Meet giving Transcript a meeting's recording, once the meeting has ended; the first one
queues the transcription, and the same meeting again changes nothing.
_Avoid_: upload, submission, import

**Phrase**:
A stretch of speech from one track, with the participant who said it, its start and its
end in the meeting's time, and its text.
_Avoid_: segment (outside the model's adapter), line, utterance

**Transcription**:
The job that turns a recording into a transcript: `queued`, `processing`, then `done` or
`failed`.
_Avoid_: task, job (in code), transcript (for the job)

**Attempt**:
One run of a transcription by a worker, counted when it is claimed; the third that fails
for a reason that may pass, or that nothing expects, leaves it `failed`. A transcription given back by a stopped
worker does not count the attempt.
_Avoid_: retry (for the count), try

**Claim**:
A worker's hold on a `processing` transcription, with an id every write of it names, and a
lease. A claim that no longer holds its transcription writes nothing.
_Avoid_: lock (for the claim), job

**Lease**:
How long a claim holds its transcription without being renewed; once it runs out, the
transcription is put back and the attempt counts as failed.
_Avoid_: timeout, heartbeat

**Next attempt due**:
When a `queued` transcription may be claimed again after a failed attempt: about 30 s after
the first, 2 min after the second, spread by the transcription's id. A new transcription
and one given back by a stopped worker may be claimed at once.
_Avoid_: backoff, retry delay, not before

**Recognized by**:
What recognized a transcript, recorded with it once it is `done`: the model, the revision
of its weights and the engine that ran it.
_Avoid_: model (for all three), version

**S3 storage**:
Where the recordings' files are written by LiveKit and read by Transcript, reached through
the S3 API only; RustFS in development.
_Avoid_: MinIO, bucket (for the server), file storage
