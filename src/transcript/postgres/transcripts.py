import asyncio
import time
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import class_row

from transcript.domain.read_transcript import TranscriptsUnavailableError
from transcript.domain.recording import UserId
from transcript.domain.transcript import Transcript
from transcript.domain.transcription import TranscriptionStatus
from transcript.postgres.database import Pool


@dataclass(frozen=True, kw_only=True)
class _TranscriptRow:
    id: UUID
    workspace_id: UUID
    status: str
    created_at: datetime
    lost_user_ids: list[int]


class PostgreSQLTranscripts:
    """The transcripts as PostgreSQL holds their transcriptions; every read answers within
    `answers_within` seconds, connecting included, or raises `TranscriptsUnavailableError`."""

    def __init__(self, pool: Pool, *, answers_within: float) -> None:
        self._pool = pool
        self._answers_within = answers_within

    async def find_of_meeting(self, meeting_id: UUID) -> Transcript | None:
        started = time.perf_counter()
        try:
            async with (
                asyncio.timeout(self._answers_within),
                self._pool.connection() as connection,
                connection.cursor(row_factory=class_row(_TranscriptRow)) as cursor,
            ):
                await cursor.execute(
                    "SELECT t.id, t.workspace_id, t.status, t.created_at,"
                    " array_remove(array_agg(l.user_id ORDER BY l.user_id), NULL)"
                    " AS lost_user_ids"
                    " FROM transcriptions t"
                    " LEFT JOIN transcription_lost_users l ON l.transcription_id = t.id"
                    " WHERE t.meeting_id = %s"
                    " GROUP BY t.id",
                    (meeting_id,),
                )
                row = await cursor.fetchone()
        except TimeoutError as error:
            raise TranscriptsUnavailableError(
                meeting_id=meeting_id,
                waited_seconds=time.perf_counter() - started,
                cause=f"no answer within {self._answers_within}s",
            ) from error
        except psycopg.OperationalError as error:
            raise TranscriptsUnavailableError(
                meeting_id=meeting_id,
                waited_seconds=time.perf_counter() - started,
                cause=f"{type(error).__name__}: {error}",
            ) from error
        if row is None:
            return None
        # No worker writes the language, the phrases or the end yet; until one does, a
        # transcript has none of them.
        return Transcript(
            id=row.id,
            meeting_id=meeting_id,
            workspace_id=row.workspace_id,
            status=TranscriptionStatus(row.status),
            language=None,
            lost_user_ids=frozenset(UserId(user_id) for user_id in row.lost_user_ids),
            phrases=(),
            created_at=row.created_at,
            finished_at=None,
        )
