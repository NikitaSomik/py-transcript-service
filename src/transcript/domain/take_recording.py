import logging
from typing import Protocol
from uuid import UUID

from transcript.domain.recording import Recording
from transcript.domain.transcription import Transcription, TranscriptionStatus

logger = logging.getLogger(__name__)


class TranscriptionsUnavailableError(Exception):
    """The transcriptions did not answer within the time they are given; nothing was
    stored."""

    def __init__(self, *, meeting_id: UUID, waited_seconds: float, cause: str) -> None:
        super().__init__(
            f"store the transcription of meeting {meeting_id}, after {waited_seconds:.3f}s: {cause}"
        )
        self.meeting_id = meeting_id
        self.waited_seconds = waited_seconds
        self.cause = cause


class Transcriptions(Protocol):
    async def add_unless_the_meeting_has_one(self, transcription: Transcription) -> bool:
        """Store the transcription with its tracks and lost users in one transaction, unless
        a transcription of its meeting is already stored, and return whether it was stored;
        raise `TranscriptionsUnavailableError` when the transcriptions do not answer."""
        ...


class TakeRecording:
    """Queue the transcription of a recording Meet hands over, once per meeting, and log
    what became of it."""

    def __init__(self, transcriptions: Transcriptions) -> None:
        self._transcriptions = transcriptions

    async def handle(self, recording: Recording) -> None:
        transcription = Transcription.of(recording)
        added = await self._transcriptions.add_unless_the_meeting_has_one(transcription)
        if not added:
            logger.info(
                "meeting handed over before: nothing changed",
                extra={"meeting_id": recording.meeting_id},
            )
            return
        message = "transcription queued"
        if transcription.status is TranscriptionStatus.FAILED:
            message = "transcription failed at the hand-over: no track is left"
        logger.info(
            message,
            extra={"meeting_id": recording.meeting_id, "transcription_id": transcription.id},
        )
