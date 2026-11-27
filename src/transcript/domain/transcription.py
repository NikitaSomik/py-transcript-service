from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from transcript.domain.recording import Recording


class TranscriptionStatus(StrEnum):
    QUEUED = "queued"
    FAILED = "failed"


class TranscriptionIsFinalError(Exception):
    def __init__(self, transcription_id: UUID, status: TranscriptionStatus) -> None:
        super().__init__(f"transcription {transcription_id} is already {status}")


class Transcription:
    """The job that turns a recording into a transcript; its status changes only through
    its transitions."""

    def __init__(
        self, *, transcription_id: UUID, recording: Recording, status: TranscriptionStatus
    ) -> None:
        self._id = transcription_id
        self._recording = recording
        self._status = status

    @classmethod
    def of(cls, recording: Recording) -> Self:
        """A new transcription of the recording: `queued`, or `failed` at once when no track
        is left to transcribe."""
        transcription = cls(
            transcription_id=uuid4(), recording=recording, status=TranscriptionStatus.QUEUED
        )
        if not recording.tracks:
            transcription.fail()
        return transcription

    @property
    def id(self) -> UUID:
        return self._id

    @property
    def recording(self) -> Recording:
        return self._recording

    @property
    def status(self) -> TranscriptionStatus:
        return self._status

    def fail(self) -> None:
        if self._status is TranscriptionStatus.FAILED:
            raise TranscriptionIsFinalError(self._id, self._status)
        self._status = TranscriptionStatus.FAILED
