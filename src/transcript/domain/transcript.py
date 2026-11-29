from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from transcript.domain.recording import Language, UserId
from transcript.domain.transcription import TranscriptionStatus


@dataclass(frozen=True, kw_only=True)
class Phrase:
    user_id: UserId
    started_at: datetime
    ended_at: datetime
    text: str


@dataclass(frozen=True, kw_only=True)
class Transcript:
    """A meeting's transcript as its readers see it: the status of its transcription and,
    once that is `done`, its language and its phrases in the order they started."""

    id: UUID
    meeting_id: UUID
    workspace_id: UUID
    status: TranscriptionStatus
    language: Language | None
    lost_user_ids: frozenset[UserId]
    phrases: tuple[Phrase, ...]
    created_at: datetime
    finished_at: datetime | None
