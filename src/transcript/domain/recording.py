from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import NewType
from uuid import UUID

UserId = NewType("UserId", int)
"""A user of the monolith, by its id there."""

HIGHEST_USER_ID = 2**63 - 1
"""The monolith's ids are 64-bit integers, in PHP and in PostgreSQL alike."""


class Language(StrEnum):
    ENGLISH = "en"
    GERMAN = "de"
    UKRAINIAN = "uk"


@dataclass(frozen=True, kw_only=True)
class Track:
    user_id: UserId
    key: str
    started_at: datetime


class EmptyRecordingError(Exception):
    """A recording that names neither a track nor a user whose track was lost."""


@dataclass(frozen=True, kw_only=True)
class Recording:
    """A meeting's recording as Meet hands it over: the tracks left in the S3 storage and the
    users whose track was lost."""

    meeting_id: UUID
    workspace_id: UUID
    language: Language | None
    tracks: tuple[Track, ...]
    lost_user_ids: frozenset[UserId]

    def __post_init__(self) -> None:
        if not self.tracks and not self.lost_user_ids:
            raise EmptyRecordingError(f"the recording of meeting {self.meeting_id} is empty")
