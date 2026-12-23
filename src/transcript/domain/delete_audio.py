import logging
import time
from dataclasses import dataclass
from typing import Final, Protocol
from uuid import UUID

from transcript.domain.transcribe_recording import AudioStore, AudioStoreUnavailableError

# A round that deletes a backlog keeps the queued transcriptions waiting no longer than this
# many deletes take.
MOST_DELETED_IN_A_ROUND: Final = 100

logger = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class UndeletedAudio:
    """The audio of one track of a final transcription, not known to be gone."""

    track_id: int
    key: str
    transcription_id: UUID
    meeting_id: UUID


class FinalTranscriptions(Protocol):
    async def undeleted_audio(
        self, *, begin_after: int | None, at_most: int
    ) -> tuple[UndeletedAudio, ...]:
        """The audio that `done` and `failed` transcriptions still have, in the order of its
        tracks: from the one after the track `begin_after`, then from the first on. Raise
        `TranscriptionQueueUnavailableError` when the transcriptions do not answer."""
        ...

    async def record_audio_gone(self, track_id: int) -> None:
        """Raise `TranscriptionQueueUnavailableError` when the transcriptions do not
        answer."""
        ...


class DeleteAudio:
    """Delete the audio that final transcriptions still have, a round at a time. The S3
    storage not answering ends the round; the next one begins after the track it ended at,
    so that audio that can never be deleted does not keep the rest. Two workers may delete
    the same audio at once: a file already gone is not an error, and it is recorded as gone
    twice."""

    def __init__(self, *, transcriptions: FinalTranscriptions, audio_store: AudioStore) -> None:
        self._transcriptions = transcriptions
        self._audio_store = audio_store
        self._last_tried_track_id: int | None = None

    async def handle(self) -> None:
        for audio in await self._transcriptions.undeleted_audio(
            begin_after=self._last_tried_track_id, at_most=MOST_DELETED_IN_A_ROUND
        ):
            self._last_tried_track_id = audio.track_id
            log = {"transcription_id": audio.transcription_id, "meeting_id": audio.meeting_id}
            started = time.perf_counter()
            try:
                await self._audio_store.delete(audio.key)
            except AudioStoreUnavailableError as unavailable:
                logger.warning(
                    "the audio was not deleted: a later round tries again",
                    extra={**log, "cause": str(unavailable)},
                )
                return
            await self._transcriptions.record_audio_gone(audio.track_id)
            logger.info(
                "audio deleted",
                extra={
                    **log,
                    "key": audio.key,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                },
            )
