import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import TupleRow, class_row

from transcript.domain.phrase import Phrase
from transcript.domain.read_transcript import TranscriptsUnavailableError
from transcript.domain.recording import Language, UserId
from transcript.domain.transcript import Transcript
from transcript.domain.transcription import TranscriptionStatus
from transcript.postgres.database import Pool


@dataclass(frozen=True, kw_only=True)
class _WorkspaceRow:
    workspace_id: UUID


@dataclass(frozen=True, kw_only=True)
class _TranscriptRow:
    id: UUID
    workspace_id: UUID
    status: str
    transcript_language: str | None
    created_at: datetime
    finished_at: datetime | None
    lost_user_ids: list[int]


@dataclass(frozen=True, kw_only=True)
class _PhraseRow:
    user_id: int
    started_at: datetime
    ended_at: datetime
    text: str


class PostgreSQLTranscripts:
    """The transcripts as PostgreSQL holds their transcriptions; every read answers within
    `answers_within` seconds, connecting included, or raises `TranscriptsUnavailableError`."""

    def __init__(self, pool: Pool, *, answers_within: float) -> None:
        self._pool = pool
        self._answers_within = answers_within

    async def find_workspace_of_transcript(self, meeting_id: UUID) -> UUID | None:
        async with (
            self._connection_answering_in_time(
                operation="find the workspace of the transcript", meeting_id=meeting_id
            ) as connection,
            connection.cursor(row_factory=class_row(_WorkspaceRow)) as cursor,
        ):
            await cursor.execute(
                "SELECT workspace_id FROM transcriptions WHERE meeting_id = %s", (meeting_id,)
            )
            row = await cursor.fetchone()
        if row is None:
            return None
        return row.workspace_id

    async def find_of_meeting(self, meeting_id: UUID) -> Transcript | None:
        async with (
            self._connection_answering_in_time(
                operation="read the transcript", meeting_id=meeting_id
            ) as connection,
            connection.cursor(row_factory=class_row(_TranscriptRow)) as cursor,
        ):
            await cursor.execute(
                "SELECT t.id, t.workspace_id, t.status, t.transcript_language,"
                " t.created_at, t.finished_at,"
                " array_remove(array_agg(l.user_id ORDER BY l.user_id), NULL)"
                " AS lost_user_ids"
                " FROM transcriptions t"
                " LEFT JOIN transcription_lost_users l ON l.transcription_id = t.id"
                " WHERE t.meeting_id = %s"
                " GROUP BY t.id",
                (meeting_id,),
            )
            row = await cursor.fetchone()
            phrases: list[_PhraseRow] = []
            # Phrases are read only of a transcription read as `done`: they are committed
            # with it, so a `processing` one read here never shows phrases written since.
            if row is not None and row.status == "done":
                async with connection.cursor(row_factory=class_row(_PhraseRow)) as phrase_rows:
                    await phrase_rows.execute(
                        "SELECT user_id, started_at, ended_at, text FROM transcription_phrases"
                        " WHERE transcription_id = %s ORDER BY started_at, id",
                        (row.id,),
                    )
                    phrases = await phrase_rows.fetchall()
        if row is None:
            return None
        language = None
        if row.transcript_language is not None:
            language = Language(row.transcript_language)
        return Transcript(
            id=row.id,
            meeting_id=meeting_id,
            workspace_id=row.workspace_id,
            status=TranscriptionStatus(row.status),
            language=language,
            lost_user_ids=frozenset(UserId(user_id) for user_id in row.lost_user_ids),
            phrases=tuple(
                Phrase(
                    user_id=UserId(phrase.user_id),
                    started_at=phrase.started_at,
                    ended_at=phrase.ended_at,
                    text=phrase.text,
                )
                for phrase in phrases
            ),
            created_at=row.created_at,
            finished_at=row.finished_at,
        )

    @asynccontextmanager
    async def _connection_answering_in_time(
        self, *, operation: str, meeting_id: UUID
    ) -> AsyncIterator[AsyncConnection[TupleRow]]:
        """A connection whose work ends within `answers_within`, connecting included, or
        raises `TranscriptsUnavailableError` naming `operation`."""
        started = time.perf_counter()
        try:
            async with (
                asyncio.timeout(self._answers_within),
                self._pool.connection() as connection,
            ):
                yield connection
        except TimeoutError as error:
            raise TranscriptsUnavailableError(
                operation=operation,
                meeting_id=meeting_id,
                waited_seconds=time.perf_counter() - started,
                cause=f"no answer within {self._answers_within}s",
            ) from error
        except psycopg.OperationalError as error:
            raise TranscriptsUnavailableError(
                operation=operation,
                meeting_id=meeting_id,
                waited_seconds=time.perf_counter() - started,
                cause=f"{type(error).__name__}: {error}",
            ) from error
