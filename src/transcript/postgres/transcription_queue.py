import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import psycopg
from psycopg import AsyncCursor, sql
from psycopg.rows import TupleRow, class_row

from transcript.domain.delete_audio import UndeletedAudio
from transcript.domain.recording import Language, Recording, Track, UserId
from transcript.domain.transcribe_recording import (
    ClaimLostError,
    TranscriptionQueueUnavailableError,
)
from transcript.domain.transcription import (
    Claim,
    Progress,
    Transcription,
    TranscriptionStatus,
)
from transcript.postgres.database import Pool


@dataclass(frozen=True, kw_only=True)
class _TranscriptionRow:
    id: UUID
    meeting_id: UUID
    workspace_id: UUID
    language: str | None
    status: str
    attempts: int
    claim_id: UUID | None
    lease_expires_at: datetime | None
    next_attempt_due_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class _TrackRow:
    user_id: int
    key: str
    started_at: datetime


class PostgreSQLRefusedError(Exception):
    """PostgreSQL refused a statement for a reason other than not answering. It names the
    refusal and where it struck, never the values: PostgreSQL's own message and its DETAIL
    can quote the row, a phrase's text among it."""

    def __init__(self, *, operation: str, refusal: psycopg.Error) -> None:
        diagnosis = refusal.diag
        struck = [
            f"{name} {value}"
            for name, value in (
                ("table", diagnosis.table_name),
                ("column", diagnosis.column_name),
                ("constraint", diagnosis.constraint_name),
            )
            if value is not None
        ]
        refused = f"{type(refusal).__name__} ({refusal.sqlstate})"
        if struck:
            refused = f"{refused} on {', '.join(struck)}"
        super().__init__(f"{operation}: PostgreSQL refused it with {refused}")


_SELECT_TRANSCRIPTIONS = sql.SQL(
    "SELECT id, meeting_id, workspace_id, language, status, attempts, claim_id,"
    " lease_expires_at, next_attempt_due_at, created_at FROM transcriptions"
)


class PostgreSQLTranscriptionQueue:
    """The transcriptions as the worker claims and stores them; every operation answers
    within `answers_within` seconds, connecting and waiting for a lock included, or raises
    `TranscriptionQueueUnavailableError`. A claimed transcription is written only while its
    claim still holds it, so that a worker whose lease ran out cannot overwrite the work of
    the next one."""

    def __init__(self, pool: Pool, *, answers_within: float) -> None:
        self._pool = pool
        self._answers_within = answers_within

    async def put_back_expired(self, *, now: datetime) -> tuple[Transcription, ...]:
        put_back: list[Transcription] = []
        async with self._transaction("put back the transcriptions whose lease ran out") as cursor:
            rows = await self._rows(
                cursor,
                sql.SQL(
                    "{} WHERE status = 'processing' AND lease_expires_at <= %s"
                    " ORDER BY lease_expires_at FOR UPDATE SKIP LOCKED"
                ).format(_SELECT_TRANSCRIPTIONS),
                (now,),
            )
            for row in rows:
                transcription = await self._transcription_of(cursor, row)
                transcription.lease_ran_out(now=now)
                await self._write_progress(cursor, transcription)
                put_back.append(transcription)
        return tuple(put_back)

    async def claim_oldest_queued(self, *, now: datetime, lease: timedelta) -> Transcription | None:
        async with self._transaction("claim the oldest queued transcription") as cursor:
            rows = await self._rows(
                cursor,
                sql.SQL(
                    "{} WHERE status = 'queued'"
                    " AND (next_attempt_due_at IS NULL OR next_attempt_due_at <= %s)"
                    " ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED"
                ).format(_SELECT_TRANSCRIPTIONS),
                (now,),
            )
            if not rows:
                return None
            transcription = await self._transcription_of(cursor, rows[0])
            transcription.claim_for(now=now, lease=lease)
            await self._write_progress(cursor, transcription)
        return transcription

    async def renew_lease(self, claim: Claim, *, now: datetime, lease: timedelta) -> None:
        async with self._transaction(f"renew the lease of claim {claim.id}") as cursor:
            transcription = await self._held_by(cursor, claim)
            transcription.renew_lease(now=now, lease=lease)
            await self._write_progress(cursor, transcription)

    async def release(self, claim: Claim) -> None:
        async with self._transaction(f"release claim {claim.id}") as cursor:
            transcription = await self._held_by(cursor, claim)
            transcription.release()
            await self._write_progress(cursor, transcription)

    async def fail_attempt(self, claim: Claim, *, now: datetime) -> Transcription:
        async with self._transaction(f"fail the attempt of claim {claim.id}") as cursor:
            transcription = await self._held_by(cursor, claim)
            transcription.fail_attempt(now=now)
            await self._write_progress(cursor, transcription)
        return transcription

    async def save(self, transcription: Transcription, *, claimed_as: Claim) -> None:
        async with self._transaction(f"save transcription {transcription.id}") as cursor:
            await self._held_by(cursor, claimed_as)
            await self._write_progress(cursor, transcription)
            await cursor.executemany(
                "INSERT INTO transcription_phrases"
                " (transcription_id, user_id, started_at, ended_at, text)"
                " VALUES (%s, %s, %s, %s, %s)",
                [
                    (
                        transcription.id,
                        phrase.user_id,
                        phrase.started_at,
                        phrase.ended_at,
                        phrase.text,
                    )
                    for phrase in transcription.phrases
                ],
            )

    async def undeleted_audio(
        self, *, begin_after: int | None, at_most: int
    ) -> tuple[UndeletedAudio, ...]:
        async with (
            self._transaction("find the audio of the final transcriptions") as cursor,
            cursor.connection.cursor(row_factory=class_row(UndeletedAudio)) as audio,
        ):
            await audio.execute(
                "SELECT k.id AS track_id, k.key, k.transcription_id, t.meeting_id"
                " FROM transcription_tracks k JOIN transcriptions t ON t.id = k.transcription_id"
                " WHERE NOT k.audio_gone AND t.status IN ('done', 'failed')"
                " ORDER BY coalesce(k.id <= %s::bigint, false), k.id LIMIT %s",
                (begin_after, at_most),
            )
            return tuple(await audio.fetchall())

    async def record_audio_gone(self, track_id: int) -> None:
        async with self._transaction(
            f"record that the audio of track {track_id} is gone"
        ) as cursor:
            await cursor.execute(
                "UPDATE transcription_tracks SET audio_gone = true WHERE id = %s", (track_id,)
            )

    async def count_queued(self) -> int:
        async with self._transaction("count the queued transcriptions") as cursor:
            await cursor.execute("SELECT count(*) FROM transcriptions WHERE status = 'queued'")
            [(count,)] = await cursor.fetchall()
        return int(count)

    @asynccontextmanager
    async def _transaction(self, operation: str) -> AsyncIterator[AsyncCursor[TupleRow]]:
        started = time.perf_counter()
        try:
            async with (
                asyncio.timeout(self._answers_within),
                self._pool.connection() as connection,
                connection.transaction(),
                connection.cursor() as cursor,
            ):
                yield cursor
        except TimeoutError as error:
            raise TranscriptionQueueUnavailableError(
                operation=operation,
                waited_seconds=time.perf_counter() - started,
                cause=f"no answer within {self._answers_within}s",
            ) from error
        except psycopg.OperationalError as error:
            raise TranscriptionQueueUnavailableError(
                operation=operation,
                waited_seconds=time.perf_counter() - started,
                cause=f"{type(error).__name__}: {error}",
            ) from error
        except psycopg.Error as refusal:
            # An error without a SQLSTATE is psycopg's own and quotes no row: kept whole.
            if refusal.sqlstate is None:
                raise
            # Not `from refusal`: the log would print its message and DETAIL, which can
            # quote a phrase's text.
            raise PostgreSQLRefusedError(operation=operation, refusal=refusal) from None

    async def _rows(
        self, cursor: AsyncCursor[TupleRow], query: sql.Composed, params: tuple[object, ...]
    ) -> list[_TranscriptionRow]:
        async with cursor.connection.cursor(row_factory=class_row(_TranscriptionRow)) as rows:
            await rows.execute(query, params)
            return await rows.fetchall()

    async def _held_by(self, cursor: AsyncCursor[TupleRow], claim: Claim) -> Transcription:
        """The transcription the claim holds, locked until the transaction ends; raise
        `ClaimLostError` when it holds none."""
        rows = await self._rows(
            cursor,
            sql.SQL("{} WHERE claim_id = %s AND status = 'processing' FOR UPDATE").format(
                _SELECT_TRANSCRIPTIONS
            ),
            (claim.id,),
        )
        if not rows:
            raise ClaimLostError(claim.id)
        return await self._transcription_of(cursor, rows[0])

    async def _transcription_of(
        self, cursor: AsyncCursor[TupleRow], row: _TranscriptionRow
    ) -> Transcription:
        async with cursor.connection.cursor(row_factory=class_row(_TrackRow)) as tracks:
            await tracks.execute(
                "SELECT user_id, key, started_at FROM transcription_tracks"
                " WHERE transcription_id = %s ORDER BY started_at, id",
                (row.id,),
            )
            track_rows = await tracks.fetchall()
        await cursor.execute(
            "SELECT user_id FROM transcription_lost_users WHERE transcription_id = %s",
            (row.id,),
        )
        lost_user_ids = frozenset(UserId(user_id) for (user_id,) in await cursor.fetchall())
        claim = None
        if row.claim_id is not None and row.lease_expires_at is not None:
            claim = Claim(id=row.claim_id, lease_expires_at=row.lease_expires_at)
        language = None
        if row.language is not None:
            language = Language(row.language)
        return Transcription(
            transcription_id=row.id,
            recording=Recording(
                meeting_id=row.meeting_id,
                workspace_id=row.workspace_id,
                language=language,
                tracks=tuple(
                    Track(user_id=UserId(track.user_id), key=track.key, started_at=track.started_at)
                    for track in track_rows
                ),
                lost_user_ids=lost_user_ids,
            ),
            progress=Progress(
                status=TranscriptionStatus(row.status),
                attempts=row.attempts,
                claim=claim,
                next_attempt_due_at=row.next_attempt_due_at,
            ),
            handed_over_at=row.created_at,
        )

    async def _write_progress(
        self, cursor: AsyncCursor[TupleRow], transcription: Transcription
    ) -> None:
        claim = transcription.claim
        claim_id = None
        lease_expires_at = None
        if claim is not None:
            claim_id = claim.id
            lease_expires_at = claim.lease_expires_at
        recognized_by_columns: tuple[str | None, str | None, str | None] = (None, None, None)
        recognized_by = transcription.recognized_by
        if recognized_by is not None:
            recognized_by_columns = (
                recognized_by.model,
                recognized_by.revision,
                recognized_by.engine,
            )
        await cursor.execute(
            "UPDATE transcriptions SET status = %s, attempts = %s, claim_id = %s,"
            " lease_expires_at = %s, next_attempt_due_at = %s, finished_at = %s,"
            " transcript_language = %s,"
            " recognized_by_model = %s, recognized_by_revision = %s, recognized_by_engine = %s"
            " WHERE id = %s",
            (
                transcription.status,
                transcription.attempts,
                claim_id,
                lease_expires_at,
                transcription.next_attempt_due_at,
                transcription.finished_at,
                transcription.transcript_language,
                *recognized_by_columns,
                transcription.id,
            ),
        )
