import asyncio
import time

import psycopg

from transcript.domain.take_recording import TranscriptionsUnavailableError
from transcript.domain.transcription import Transcription
from transcript.postgres.database import Pool


class PostgreSQLTranscriptions:
    """The transcriptions in PostgreSQL; every operation answers within `answers_within`
    seconds, connecting included, or raises `TranscriptionsUnavailableError`."""

    def __init__(self, pool: Pool, *, answers_within: float) -> None:
        self._pool = pool
        self._answers_within = answers_within

    async def add_unless_the_meeting_has_one(self, transcription: Transcription) -> bool:
        recording = transcription.recording
        started = time.perf_counter()
        try:
            async with (
                asyncio.timeout(self._answers_within),
                self._pool.connection() as connection,
                connection.transaction(),
                connection.cursor() as cursor,
            ):
                # A second hand-over of the meeting waits here for the first one's commit,
                # then inserts nothing.
                # One failed at the hand-over finished then: `now()` is the time of the
                # transaction, the same as `created_at`.
                await cursor.execute(
                    "INSERT INTO transcriptions"
                    " (id, meeting_id, workspace_id, language, status, finished_at)"
                    " VALUES (%(id)s, %(meeting_id)s, %(workspace_id)s, %(language)s, %(status)s,"
                    " CASE WHEN %(status)s = 'failed' THEN now() END)"
                    " ON CONFLICT (meeting_id) DO NOTHING RETURNING id",
                    {
                        "id": transcription.id,
                        "meeting_id": recording.meeting_id,
                        "workspace_id": recording.workspace_id,
                        "language": recording.language,
                        "status": transcription.status,
                    },
                )
                if await cursor.fetchone() is None:
                    return False
                await cursor.executemany(
                    "INSERT INTO transcription_tracks (transcription_id, user_id, key, started_at)"
                    " VALUES (%s, %s, %s, %s)",
                    [
                        (transcription.id, track.user_id, track.key, track.started_at)
                        for track in recording.tracks
                    ],
                )
                await cursor.executemany(
                    "INSERT INTO transcription_lost_users (transcription_id, user_id)"
                    " VALUES (%s, %s)",
                    [(transcription.id, user_id) for user_id in sorted(recording.lost_user_ids)],
                )
        except TimeoutError as error:
            raise TranscriptionsUnavailableError(
                meeting_id=recording.meeting_id,
                waited_seconds=time.perf_counter() - started,
                cause=f"no answer within {self._answers_within}s",
            ) from error
        except psycopg.OperationalError as error:
            raise TranscriptionsUnavailableError(
                meeting_id=recording.meeting_id,
                waited_seconds=time.perf_counter() - started,
                cause=f"{type(error).__name__}: {error}",
            ) from error
        return True
