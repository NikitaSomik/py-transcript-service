from typing import Protocol
from uuid import UUID

from transcript.domain.access import Access, Permission
from transcript.domain.recording import UserId
from transcript.domain.transcript import Transcript


class TranscriptNotFoundError(Exception):
    """No transcript of the meeting is within the user's reach: there is none, the user is
    not a member of its workspace, or may not `view` it. All read the same to the user."""

    def __init__(self, meeting_id: UUID) -> None:
        super().__init__(f"no transcript of meeting {meeting_id} within the user's reach")
        self.meeting_id = meeting_id


class TranscriptsUnavailableError(Exception):
    """The transcripts did not answer within the time they are given."""

    def __init__(
        self, *, operation: str, meeting_id: UUID, waited_seconds: float, cause: str
    ) -> None:
        super().__init__(
            f"{operation} of meeting {meeting_id}, after {waited_seconds:.3f}s: {cause}"
        )
        self.operation = operation
        self.meeting_id = meeting_id
        self.waited_seconds = waited_seconds
        self.cause = cause


class Transcripts(Protocol):
    async def find_workspace_of_transcript(self, meeting_id: UUID) -> UUID | None:
        """The workspace of the meeting's transcript, if the meeting has one, read without
        its phrases; raise `TranscriptsUnavailableError` when the transcripts do not answer."""
        ...

    async def find_of_meeting(self, meeting_id: UUID) -> Transcript | None:
        """The transcript of the meeting, if it has one; raise `TranscriptsUnavailableError`
        when the transcripts do not answer."""
        ...


class ReadTranscript:
    """Give a meeting's transcript to a member of its workspace who may `view` it."""

    def __init__(self, *, transcripts: Transcripts, access: Access) -> None:
        self._transcripts = transcripts
        self._access = access

    async def handle(self, *, user_id: UserId, meeting_id: UUID) -> Transcript:
        # The phrases are read only for a user who may see them: one out of reach costs no
        # read of them, and cannot tell a meeting's transcript exists by a 503 on them.
        workspace_id = await self._transcripts.find_workspace_of_transcript(meeting_id)
        if workspace_id is None:
            raise TranscriptNotFoundError(meeting_id)
        access = await self._access.of_member(workspace_id, user_id)
        if not access.allows(Permission.VIEW):
            raise TranscriptNotFoundError(meeting_id)
        transcript = await self._transcripts.find_of_meeting(meeting_id)
        # A transcript deleted by hand (0003) between the two reads is one the meeting no
        # longer has.
        if transcript is None:
            raise TranscriptNotFoundError(meeting_id)
        return transcript
