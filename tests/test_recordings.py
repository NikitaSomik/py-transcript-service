import asyncio
import copy
import io
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus

import httpx
import psycopg
import pytest

from tests.running import Transcript

pytestmark = pytest.mark.anyio

PATH = "/internal/v1/recordings"
ONE_MIB = 1024 * 1024
JSON_API = "application/vnd.api+json"

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None
type Body = dict[str, Json]
type Rows = list[tuple[object, ...]]

WORKSPACE_ID = "0192f4d0-6f6e-7c3a-9a51-3c1f0e2b4a10"
FIRST_TRACK: Json = {
    "user_id": 7,
    "key": "recordings/meeting/TR_AMkÖne.ogg",
    "started_at": "2026-12-01T10:00:03.120Z",
}
SECOND_TRACK: Json = {
    "user_id": 8,
    "key": "recordings/meeting/TR_AMkTwo.ogg",
    "started_at": "2026-12-01T12:00:04+02:00",
}


def a_recording(meeting_id: uuid.UUID, **changes: Json) -> Body:
    """A recording of the meeting with two tracks and one lost user, or with `changes`."""
    recording: Body = {
        "meeting_id": str(meeting_id),
        "workspace_id": WORKSPACE_ID,
        "language": "uk",
        "tracks": [FIRST_TRACK, SECOND_TRACK],
        "lost_user_ids": [9],
    }
    return recording | changes


def logged(logs: io.StringIO, logger: str) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    return [line for line in lines if line["logger"] == logger]


def from_meet(transcript: Transcript) -> dict[str, str]:
    return {"Authorization": f"Bearer {transcript.recordings_token}"}


def stored(database_url: str) -> dict[str, Rows]:
    """Every transcription with its tracks and lost users, as PostgreSQL holds them."""
    with psycopg.connect(database_url) as connection:
        return {
            "transcriptions": connection.execute(
                "SELECT meeting_id, workspace_id, language, status FROM transcriptions"
                " ORDER BY created_at"
            ).fetchall(),
            "tracks": connection.execute(
                "SELECT user_id, key, started_at FROM transcription_tracks ORDER BY started_at"
            ).fetchall(),
            "lost_users": connection.execute(
                "SELECT user_id FROM transcription_lost_users ORDER BY user_id"
            ).fetchall(),
        }


NOTHING_STORED: dict[str, Rows] = {
    "transcriptions": [],
    "tracks": [],
    "lost_users": [],
}


def error_document(status: HTTPStatus, detail: str, **source: Json) -> Body:
    error: Body = {"status": str(status.value), "detail": detail}
    if source:
        error["source"] = source
    return {"jsonapi": {"version": "1.1"}, "errors": [error]}


def assert_refused(response: httpx.Response, document: Body) -> None:
    assert response.json() == document
    assert response.headers["content-type"] == JSON_API


def parent_of(body: Body, path: tuple[str | int, ...]) -> dict[str, Json] | list[Json]:
    parent: Json = body
    for step in path[:-1]:
        match parent, step:
            case dict(), str():
                parent = parent[step]
            case list(), int():
                parent = parent[step]
            case _:
                raise TypeError(f"{step!r} is not a step into {parent!r}")
    assert isinstance(parent, dict | list)
    return parent


def changed(body: Body, *path: str | int, to: Json) -> Body:
    """The body with the value at `path` changed `to` another."""
    copied = copy.deepcopy(body)
    parent = parent_of(copied, path)
    if isinstance(parent, dict):
        assert isinstance(path[-1], str)
        parent[path[-1]] = to
    else:
        assert isinstance(path[-1], int)
        parent[path[-1]] = to
    return copied


def without(body: Body, *path: str | int) -> Body:
    """The body without the value at `path`."""
    copied = copy.deepcopy(body)
    parent = parent_of(copied, path)
    if isinstance(parent, dict):
        assert isinstance(path[-1], str)
        del parent[path[-1]]
    else:
        assert isinstance(path[-1], int)
        del parent[path[-1]]
    return copied


async def test_a_recording_handed_over_is_answered_202_and_its_transcription_queued(
    migrated_database: str, s3_up: str
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH, json=a_recording(meeting_id), headers=from_meet(transcript)
        )

    assert response.status_code == HTTPStatus.ACCEPTED
    assert response.content == b""
    assert stored(migrated_database) == {
        "transcriptions": [
            (
                meeting_id,
                uuid.UUID(WORKSPACE_ID),
                "uk",
                "queued",
            )
        ],
        "tracks": [
            (7, "recordings/meeting/TR_AMkÖne.ogg", datetime(2026, 12, 1, 10, 0, 3, 120000, UTC)),
            (8, "recordings/meeting/TR_AMkTwo.ogg", datetime(2026, 12, 1, 10, 0, 4, tzinfo=UTC)),
        ],
        "lost_users": [(9,)],
    }


@pytest.mark.parametrize(
    "without_a_language",
    [
        pytest.param(a_recording(uuid.uuid4(), language=None), id="null"),
        pytest.param(without(a_recording(uuid.uuid4()), "language"), id="absent"),
    ],
)
async def test_a_recording_without_a_language_is_queued_with_none(
    migrated_database: str, s3_up: str, without_a_language: Body
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=without_a_language, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.ACCEPTED
    [(_, _, language, status)] = stored(migrated_database)["transcriptions"]
    assert (language, status) == (None, "queued")


async def test_the_same_meeting_handed_over_again_is_answered_202_and_changes_nothing(
    migrated_database: str, s3_up: str
) -> None:
    meeting_id = uuid.uuid4()
    first = a_recording(meeting_id)
    again = a_recording(meeting_id, language="de", tracks=[], lost_user_ids=[7, 8])
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        await client.post(PATH, json=first, headers=from_meet(transcript))
        before = stored(migrated_database)
        response = await client.post(PATH, json=again, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.ACCEPTED
    assert stored(migrated_database) == before


async def a_hand_over_waiting_on_a_lock(database_url: str) -> int:
    """The process id of the backend that waits on a lock another holds, once one does."""
    async with (
        asyncio.timeout(5),
        await psycopg.AsyncConnection.connect(database_url, autocommit=True) as watcher,
    ):
        waiting = None
        while waiting is None:
            cursor = await watcher.execute(
                "SELECT pid FROM pg_stat_activity"
                " WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            waiting = await cursor.fetchone()
    pid = waiting[0]
    assert isinstance(pid, int)
    return pid


async def hold_the_meeting(
    holder: psycopg.AsyncConnection[tuple[object, ...]], meeting_id: uuid.UUID
) -> None:
    """Insert a transcription of the meeting in the holder's open transaction, as a first
    hand-over does before its commit."""
    await holder.execute(
        "INSERT INTO transcriptions (id, meeting_id, workspace_id, language, status, finished_at)"
        " VALUES (%s, %s, %s, 'de', 'failed', now())",
        (uuid.uuid4(), meeting_id, uuid.UUID(WORKSPACE_ID)),
    )


async def test_a_hand_over_while_another_of_its_meeting_commits_changes_nothing(
    migrated_database: str, s3_up: str
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with (
        transcript as client,
        await psycopg.AsyncConnection.connect(migrated_database) as holder,
    ):
        await hold_the_meeting(holder, meeting_id)
        async with asyncio.TaskGroup() as requests:
            second = requests.create_task(
                client.post(PATH, json=a_recording(meeting_id), headers=from_meet(transcript))
            )
            await a_hand_over_waiting_on_a_lock(migrated_database)
            await holder.commit()
        response = second.result()

    assert response.status_code == HTTPStatus.ACCEPTED
    held = stored(migrated_database)
    assert held["transcriptions"] == [(meeting_id, uuid.UUID(WORKSPACE_ID), "de", "failed")]
    assert (held["tracks"], held["lost_users"]) == ([], [])


async def test_a_hand_over_while_another_of_its_meeting_rolls_back_stores_its_own(
    migrated_database: str, s3_up: str
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with (
        transcript as client,
        await psycopg.AsyncConnection.connect(migrated_database) as holder,
    ):
        await hold_the_meeting(holder, meeting_id)
        async with asyncio.TaskGroup() as requests:
            second = requests.create_task(
                client.post(PATH, json=a_recording(meeting_id), headers=from_meet(transcript))
            )
            await a_hand_over_waiting_on_a_lock(migrated_database)
            await holder.rollback()
        response = second.result()

    assert response.status_code == HTTPStatus.ACCEPTED
    held = stored(migrated_database)
    assert held["transcriptions"] == [(meeting_id, uuid.UUID(WORKSPACE_ID), "uk", "queued")]
    assert (len(held["tracks"]), held["lost_users"]) == (2, [(9,)])


async def test_two_hand_overs_of_one_meeting_sent_together_make_one_transcription(
    migrated_database: str, s3_up: str
) -> None:
    meeting_id = uuid.uuid4()
    one = a_recording(meeting_id)
    other = a_recording(meeting_id, tracks=[FIRST_TRACK], lost_user_ids=[8, 9])
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        responses = await asyncio.gather(
            client.post(PATH, json=one, headers=from_meet(transcript)),
            client.post(PATH, json=other, headers=from_meet(transcript)),
        )

    assert [response.status_code for response in responses] == [HTTPStatus.ACCEPTED] * 2
    held = stored(migrated_database)
    assert len(held["transcriptions"]) == 1
    assert (len(held["tracks"]), held["lost_users"]) in [(2, [(9,)]), (1, [(8,), (9,)])]


async def test_a_recording_whose_every_track_was_lost_is_answered_202_and_failed_at_once(
    migrated_database: str, s3_up: str
) -> None:
    body = a_recording(uuid.uuid4(), tracks=[], lost_user_ids=[7, 8])
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=body, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.ACCEPTED
    held = stored(migrated_database)
    [(_, _, _, status)] = held["transcriptions"]
    assert status == "failed"
    assert (held["tracks"], held["lost_users"]) == ([], [(7,), (8,)])
    with psycopg.connect(migrated_database) as connection:
        row = connection.execute("SELECT created_at, finished_at FROM transcriptions").fetchone()
    assert row is not None
    created_at, finished_at = row
    assert finished_at == created_at


async def test_a_user_lost_twice_is_stored_once(migrated_database: str, s3_up: str) -> None:
    body = a_recording(uuid.uuid4(), lost_user_ids=[9, 9])
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=body, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.ACCEPTED
    assert stored(migrated_database)["lost_users"] == [(9,)]


async def test_a_hand_over_without_an_authorization_header_is_answered_401(
    migrated_database: str, s3_up: str
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=a_recording(uuid.uuid4()))

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert_refused(response, error_document(HTTPStatus.UNAUTHORIZED, "Unauthorized."))
    assert response.headers["www-authenticate"] == "Bearer"
    assert stored(migrated_database) == NOTHING_STORED


@pytest.mark.parametrize(
    "authorization",
    [
        pytest.param("Bearer another-token", id="wrong token"),
        pytest.param("Bearer {token}x", id="token and more"),
        pytest.param("Bearer {cut}", id="token cut"),
        pytest.param("Basic {token}", id="not bearer"),
        pytest.param("Bearer", id="bearer alone"),
        pytest.param("Bearer Ünïcode", id="non-ascii token"),
    ],
)
async def test_a_hand_over_without_meets_token_is_answered_401(
    migrated_database: str, s3_up: str, authorization: str
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    token = transcript.recordings_token
    async with transcript as client:
        response = await client.post(
            PATH,
            content=json.dumps(a_recording(uuid.uuid4())).encode(),
            headers={
                b"Content-Type": b"application/json",
                b"Authorization": authorization.format(token=token, cut=token[:-1]).encode(),
            },
        )

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert_refused(response, error_document(HTTPStatus.UNAUTHORIZED, "Unauthorized."))
    assert response.headers["www-authenticate"] == "Bearer"
    assert stored(migrated_database) == NOTHING_STORED


@pytest.mark.parametrize(
    ("content", "status"),
    [
        pytest.param(b"k" * (ONE_MIB + 1), HTTPStatus.CONTENT_TOO_LARGE, id="too large"),
        pytest.param(b'{"meeting_id": ', HTTPStatus.BAD_REQUEST, id="not json"),
        pytest.param(b'{"meeting_id": ""}', HTTPStatus.UNAUTHORIZED, id="not a recording"),
    ],
)
async def test_a_body_is_read_before_the_token_is_looked_at_and_its_values_after(
    migrated_database: str, s3_up: str, content: bytes, status: HTTPStatus
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH, content=content, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == status


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b'{"meeting_id": ', id="cut JSON"),
        pytest.param(b"meeting", id="not JSON"),
        pytest.param(b"", id="empty"),
        pytest.param(b"[]", id="a list"),
        pytest.param(b'"a recording"', id="a string"),
        pytest.param(b"null", id="null"),
    ],
)
async def test_a_body_that_is_not_a_json_object_is_answered_400(
    migrated_database: str, s3_up: str, content: bytes
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH,
            content=content,
            headers={"Content-Type": "application/json"} | from_meet(transcript),
        )

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert_refused(response, error_document(HTTPStatus.BAD_REQUEST, "Bad Request."))
    assert stored(migrated_database) == NOTHING_STORED


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"Content-Type": "text/plain"}, id="text"),
        pytest.param({}, id="no content type"),
    ],
)
async def test_a_body_not_sent_as_json_is_answered_415(
    migrated_database: str, s3_up: str, headers: dict[str, str]
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH,
            content=json.dumps(a_recording(uuid.uuid4())).encode(),
            headers=headers | from_meet(transcript),
        )

    assert response.status_code == HTTPStatus.UNSUPPORTED_MEDIA_TYPE
    assert_refused(
        response,
        error_document(
            HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            "The request body must be sent as application/json.",
            header="Content-Type",
        ),
    )
    assert stored(migrated_database) == NOTHING_STORED


async def test_a_body_over_one_mib_is_answered_413(migrated_database: str, s3_up: str) -> None:
    body = changed(a_recording(uuid.uuid4()), "tracks", 0, "key", to="k" * ONE_MIB)
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=body, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.CONTENT_TOO_LARGE
    assert_refused(response, error_document(HTTPStatus.CONTENT_TOO_LARGE, "Content Too Large."))
    assert stored(migrated_database) == NOTHING_STORED


async def test_a_body_over_one_mib_sent_without_its_length_is_answered_413(
    migrated_database: str, s3_up: str
) -> None:
    body = changed(a_recording(uuid.uuid4()), "tracks", 0, "key", to="k" * ONE_MIB)
    content = json.dumps(body).encode()

    async def in_chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(content), 64 * 1024):
            yield content[start : start + 64 * 1024]

    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH,
            content=in_chunks(),
            headers={"Content-Type": "application/json"} | from_meet(transcript),
        )

    assert response.status_code == HTTPStatus.CONTENT_TOO_LARGE
    assert_refused(response, error_document(HTTPStatus.CONTENT_TOO_LARGE, "Content Too Large."))
    assert stored(migrated_database) == NOTHING_STORED


async def test_a_body_of_one_mib_is_taken(migrated_database: str, s3_up: str) -> None:
    without_a_key = changed(a_recording(uuid.uuid4()), "tracks", 0, "key", to="")
    size = len(json.dumps(without_a_key).encode())
    of_one_mib = changed(without_a_key, "tracks", 0, "key", to="k" * (ONE_MIB - size))
    content = json.dumps(of_one_mib).encode()
    assert len(content) == ONE_MIB
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH,
            content=content,
            headers={"Content-Type": "application/json"} | from_meet(transcript),
        )

    assert response.status_code == HTTPStatus.ACCEPTED


BLANK = "This value should not be blank."
NOT_A_STRING = "This value should be of type string."
NOT_A_UUID = "This value is not a valid UUID."
NOT_AN_INT = "This value should be of type int."
NOT_POSITIVE = "This value should be positive."
NOT_A_DATETIME = "This value is not a valid datetime."
NOT_A_CHOICE = "The value you selected is not a valid choice."
NOT_AN_ARRAY = "This value should be of type array."
NOT_AN_OBJECT = "This value should be of type object."
NOT_VALID = "This value is not valid."

VALID = a_recording(uuid.uuid4())


@pytest.mark.parametrize(
    ("body", "pointer", "detail"),
    [
        pytest.param(without(VALID, "meeting_id"), "/meeting_id", BLANK, id="no meeting id"),
        pytest.param(changed(VALID, "meeting_id", to=None), "/meeting_id", BLANK, id="null id"),
        pytest.param(changed(VALID, "meeting_id", to=""), "/meeting_id", BLANK, id="empty id"),
        pytest.param(changed(VALID, "meeting_id", to=7), "/meeting_id", NOT_A_STRING, id="int id"),
        pytest.param(
            changed(VALID, "meeting_id", to="meeting"), "/meeting_id", NOT_A_UUID, id="not uuid"
        ),
        pytest.param(
            changed(VALID, "meeting_id", to="0193f4d06f6e7c3a9a513c1f0e2b4a10"),
            "/meeting_id",
            NOT_A_UUID,
            id="uuid without dashes",
        ),
        pytest.param(
            changed(VALID, "meeting_id", to="{0193f4d0-6f6e-7c3a-9a51-3c1f0e2b4a10}"),
            "/meeting_id",
            NOT_A_UUID,
            id="uuid in braces",
        ),
        pytest.param(
            changed(VALID, "workspace_id", to="workspace"),
            "/workspace_id",
            NOT_A_UUID,
            id="workspace id not uuid",
        ),
        pytest.param(without(VALID, "workspace_id"), "/workspace_id", BLANK, id="no workspace"),
        pytest.param(
            without(VALID, "tracks", 0, "user_id"), "/tracks/0/user_id", BLANK, id="no user id"
        ),
        pytest.param(
            changed(VALID, "tracks", 1, "user_id", to="7"),
            "/tracks/1/user_id",
            NOT_AN_INT,
            id="user id as string",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "user_id", to=7.5),
            "/tracks/0/user_id",
            NOT_AN_INT,
            id="user id as float",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "user_id", to=True),
            "/tracks/0/user_id",
            NOT_AN_INT,
            id="user id as bool",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "user_id", to=2**63),
            "/tracks/0/user_id",
            NOT_AN_INT,
            id="user id beyond int64",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "user_id", to=0),
            "/tracks/0/user_id",
            NOT_POSITIVE,
            id="user id zero",
        ),
        pytest.param(
            changed(VALID, "lost_user_ids", to=["9"]),
            "/lost_user_ids/0",
            NOT_AN_INT,
            id="lost user id as string",
        ),
        pytest.param(
            changed(VALID, "lost_user_ids", to=[-9]),
            "/lost_user_ids/0",
            NOT_POSITIVE,
            id="lost user id negative",
        ),
        pytest.param(without(VALID, "tracks", 0, "key"), "/tracks/0/key", BLANK, id="no key"),
        pytest.param(
            changed(VALID, "tracks", 0, "key", to=""), "/tracks/0/key", BLANK, id="empty key"
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "key", to=7), "/tracks/0/key", NOT_A_STRING, id="int key"
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "key", to="recordings/a\u0000b.ogg"),
            "/tracks/0/key",
            NOT_VALID,
            id="key with a nul character",
        ),
        pytest.param(
            without(VALID, "tracks", 0, "started_at"),
            "/tracks/0/started_at",
            BLANK,
            id="no start",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "started_at", to="yesterday"),
            "/tracks/0/started_at",
            NOT_A_DATETIME,
            id="start not a datetime",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "started_at", to="2026-12-01T10:00:03"),
            "/tracks/0/started_at",
            NOT_A_DATETIME,
            id="start without an offset",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "started_at", to="1764583203"),
            "/tracks/0/started_at",
            NOT_A_DATETIME,
            id="start as digits",
        ),
        pytest.param(
            changed(VALID, "tracks", 0, "started_at", to=1764583203),
            "/tracks/0/started_at",
            NOT_A_STRING,
            id="start as a number",
        ),
        pytest.param(changed(VALID, "language", to="fr"), "/language", NOT_A_CHOICE, id="fr"),
        pytest.param(changed(VALID, "language", to="UK"), "/language", NOT_A_CHOICE, id="UK"),
        pytest.param(without(VALID, "tracks"), "/tracks", BLANK, id="no tracks"),
        pytest.param(changed(VALID, "tracks", to=None), "/tracks", BLANK, id="null tracks"),
        pytest.param(changed(VALID, "tracks", to="t"), "/tracks", NOT_AN_ARRAY, id="tracks text"),
        pytest.param(
            changed(VALID, "tracks", to=["t"]), "/tracks/0", NOT_AN_OBJECT, id="track as text"
        ),
        pytest.param(without(VALID, "lost_user_ids"), "/lost_user_ids", BLANK, id="no lost"),
    ],
)
async def test_a_body_that_is_not_a_recording_is_answered_422_with_what_is_wrong(
    migrated_database: str, s3_up: str, body: Body, pointer: str, detail: str
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=body, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert_refused(
        response, error_document(HTTPStatus.UNPROCESSABLE_CONTENT, detail, pointer=pointer)
    )
    assert stored(migrated_database) == NOTHING_STORED


async def test_every_value_that_is_wrong_is_named_at_once(
    migrated_database: str, s3_up: str
) -> None:
    body = changed(without(VALID, "meeting_id"), "tracks", 1, "key", to="")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=body, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert response.json()["errors"] == [
        {"status": "422", "detail": BLANK, "source": {"pointer": "/meeting_id"}},
        {"status": "422", "detail": BLANK, "source": {"pointer": "/tracks/1/key"}},
    ]


async def test_a_recording_with_neither_a_track_nor_a_lost_user_is_answered_422(
    migrated_database: str, s3_up: str
) -> None:
    body = a_recording(uuid.uuid4(), tracks=[], lost_user_ids=[])
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(PATH, json=body, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT
    assert_refused(
        response,
        error_document(
            HTTPStatus.UNPROCESSABLE_CONTENT,
            "A recording names at least one track or one user whose track was lost.",
        ),
    )
    assert stored(migrated_database) == NOTHING_STORED


async def test_a_hand_over_while_postgresql_is_down_is_answered_503_and_logged(
    closed_port: int, s3_up: str, logs: io.StringIO
) -> None:
    database_url = f"postgresql://transcript:secret@127.0.0.1:{closed_port}/transcript"
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=database_url, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH, json=a_recording(meeting_id), headers=from_meet(transcript)
        )

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert_refused(response, error_document(HTTPStatus.SERVICE_UNAVAILABLE, "Service Unavailable."))
    [refused] = logged(logs, "transcript.http.jsonapi")
    assert (refused["level"], refused["message"], refused["meeting_id"]) == (
        "WARNING",
        "refused: PostgreSQL did not store the transcription",
        str(meeting_id),
    )
    assert isinstance(refused["duration_ms"], float)
    assert refused["error"] == "no answer within 0.5s"


async def test_a_hand_over_while_postgresql_accepts_and_says_nothing_is_answered_503(
    silent_port: int, s3_up: str
) -> None:
    database_url = f"postgresql://transcript:secret@127.0.0.1:{silent_port}/transcript"
    transcript = Transcript(database_url=database_url, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH, json=a_recording(uuid.uuid4()), headers=from_meet(transcript)
        )

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_a_recording_stored_in_part_is_not_stored_and_answered_500(
    migrated_database: str, s3_up: str
) -> None:
    with psycopg.connect(migrated_database) as connection:
        connection.execute("DROP TABLE transcription_lost_users")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post(
            PATH, json=a_recording(uuid.uuid4()), headers=from_meet(transcript)
        )

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert_refused(response, error_document(HTTPStatus.INTERNAL_SERVER_ERROR, "Server Error."))
    with psycopg.connect(migrated_database) as connection:
        assert connection.execute("SELECT count(*) FROM transcriptions").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM transcription_tracks").fetchone() == (0,)


async def test_the_recordings_path_answers_405_to_another_method(
    migrated_database: str, s3_up: str
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.get(PATH, headers=from_meet(transcript))

    assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED
    assert_refused(response, error_document(HTTPStatus.METHOD_NOT_ALLOWED, "Method Not Allowed."))
    assert response.headers["allow"] == "POST"


async def test_a_path_transcript_does_not_serve_answers_404(
    migrated_database: str, s3_up: str
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        response = await client.post("/internal/v1/recording", json=a_recording(uuid.uuid4()))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert_refused(response, error_document(HTTPStatus.NOT_FOUND, "Not Found."))


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param({}, "transcription queued", id="queued"),
        pytest.param(
            {"tracks": [], "lost_user_ids": [7]},
            "transcription failed at the hand-over: no track is left",
            id="failed",
        ),
    ],
)
async def test_a_hand_over_logs_the_transcription_it_made(
    migrated_database: str, s3_up: str, logs: io.StringIO, body: Body, message: str
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        await client.post(PATH, json=a_recording(meeting_id, **body), headers=from_meet(transcript))

    [line] = logged(logs, "transcript.domain.take_recording")
    assert (line["level"], line["message"], line["meeting_id"]) == (
        "INFO",
        message,
        str(meeting_id),
    )
    with psycopg.connect(migrated_database) as connection:
        stored_id = connection.execute("SELECT id FROM transcriptions").fetchone()
    assert stored_id == (uuid.UUID(str(line["transcription_id"])),)


async def test_a_hand_over_of_a_meeting_handed_over_before_logs_that_nothing_changed(
    migrated_database: str, s3_up: str, logs: io.StringIO
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with transcript as client:
        await client.post(PATH, json=a_recording(meeting_id), headers=from_meet(transcript))
        await client.post(PATH, json=a_recording(meeting_id), headers=from_meet(transcript))

    [_, again] = logged(logs, "transcript.domain.take_recording")
    assert (again["level"], again["message"], again["meeting_id"]) == (
        "INFO",
        "meeting handed over before: nothing changed",
        str(meeting_id),
    )


async def test_a_hand_over_whose_connection_postgresql_ends_is_answered_503_and_logged(
    migrated_database: str, s3_up: str, logs: io.StringIO
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up)
    async with (
        transcript as client,
        await psycopg.AsyncConnection.connect(migrated_database) as holder,
    ):
        await hold_the_meeting(holder, meeting_id)
        async with asyncio.TaskGroup() as requests:
            hand_over = requests.create_task(
                client.post(PATH, json=a_recording(meeting_id), headers=from_meet(transcript))
            )
            pid = await a_hand_over_waiting_on_a_lock(migrated_database)
            await holder.execute("SELECT pg_terminate_backend(%s)", (pid,))
        response = hand_over.result()

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    [refused] = logged(logs, "transcript.http.jsonapi")
    assert str(refused["error"]).startswith("AdminShutdown: ")
