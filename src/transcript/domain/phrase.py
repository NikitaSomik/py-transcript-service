from dataclasses import dataclass
from datetime import datetime

from transcript.domain.recording import UserId


@dataclass(frozen=True, kw_only=True)
class Phrase:
    """A stretch of speech from one track: who said it, when in the meeting's time, and its
    text."""

    user_id: UserId
    started_at: datetime
    ended_at: datetime
    text: str
