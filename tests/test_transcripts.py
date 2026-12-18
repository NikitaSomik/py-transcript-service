import base64
import hashlib
import hmac
import io
import json
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from http import HTTPStatus

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.fakes import FakeAudioStore, FakeClock, FakeSpeechRecognizer, Speech
from tests.monolith import FakeMonolith, SignalType, signal_body_of
from tests.running import (
    Transcript,
    WorkerPorts,
    access_token_of,
    monoliths_signing_key,
    worker_of,
)
from tests.test_recordings import (
    FIRST_TRACK,
    JSON_API,
    SECOND_TRACK,
    WORKSPACE_ID,
    Body,
    Json,
    a_recording,
    assert_refused,
    error_document,
    from_meet,
    logged,
)
from transcript.domain.recording import UserId
from transcript.postgres.database import new_pool

pytestmark = pytest.mark.anyio

USER = UserId(7)
UNAUTHORIZED = error_document(HTTPStatus.UNAUTHORIZED, "Unauthorized.")
NOT_FOUND = error_document(HTTPStatus.NOT_FOUND, "Not Found.")
SERVICE_UNAVAILABLE = error_document(HTTPStatus.SERVICE_UNAVAILABLE, "Service Unavailable.")


def path_of(meeting_id: uuid.UUID | str) -> str:
    return f"/api/v1/meetings/{meeting_id}/transcript"


def signed_in_as(user_id: UserId | str = USER) -> dict[str, str]:
    """Signed in with the token the monolith gives the user, whose `sub` is a string."""
    return {"Cookie": f"access_token={access_token_of(str(user_id))}"}


def with_token(token: str) -> dict[str, str]:
    return {"Cookie": f"access_token={token}"}


async def handed_over(
    client: httpx.AsyncClient, transcript: Transcript, meeting_id: uuid.UUID, **changes: Json
) -> None:
    response = await client.post(
        "/internal/v1/recordings",
        json=a_recording(meeting_id, **changes),
        headers=from_meet(transcript),
    )
    assert response.status_code == HTTPStatus.ACCEPTED


def transcription_of(database_url: str, meeting_id: uuid.UUID) -> tuple[uuid.UUID, datetime]:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT id, created_at FROM transcriptions WHERE meeting_id = %s", (meeting_id,)
        ).fetchone()
    assert row is not None
    transcription_id, created_at = row
    assert isinstance(transcription_id, uuid.UUID)
    assert isinstance(created_at, datetime)
    return transcription_id, created_at


def in_the_monoliths_format(moment: datetime) -> str:
    """As the monolith writes a time in its documents: in UTC, to the second, with its
    offset."""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def a_transcript_document(
    *,
    transcription_id: uuid.UUID,
    meeting_id: uuid.UUID,
    created_at: datetime,
    status: str,
    lost_user_ids: list[Json],
) -> Body:
    """The document of a transcription that no worker has taken yet: one failed at the
    hand-over finished then."""
    finished_at = None
    if status == "failed":
        finished_at = created_at
    return {
        "jsonapi": {"version": "1.1"},
        "data": {
            "type": "transcripts",
            "id": str(transcription_id),
            "attributes": {
                "status": status,
                "language": None,
                "lost_user_ids": lost_user_ids,
                "phrases": [],
                "created_at": in_the_monoliths_format(created_at),
                "finished_at": None
                if finished_at is None
                else in_the_monoliths_format(finished_at),
            },
            "relationships": {"meeting": {"data": {"type": "meetings", "id": str(meeting_id)}}},
            "links": {"self": path_of(meeting_id)},
        },
    }


def base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unsigned_token(header: Json, payload: Json, signature: bytes = b"") -> str:
    signing_input = (
        f"{base64url(json.dumps(header).encode())}.{base64url(json.dumps(payload).encode())}"
    )
    return f"{signing_input}.{base64url(signature)}"


def hs256_signed_with_the_public_key(user_id: int) -> str:
    """The forgery RS256 verifiers fall for when the token picks its algorithm: HMAC with
    the public key, which anyone has, as the secret."""
    public_key = (
        monoliths_signing_key()
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    header = base64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    exp = int(datetime.now(UTC).timestamp()) + 600
    payload = base64url(json.dumps({"sub": str(user_id), "exp": exp}).encode())
    signature = hmac.new(public_key, f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{base64url(signature)}"


def with_its_user_changed(token: str, user_id: str) -> str:
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["sub"] = user_id
    return f"{header}.{base64url(json.dumps(claims).encode())}.{signature}"


async def test_a_member_with_view_reads_the_transcript_of_a_meeting_queued_for_transcription(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    token = access_token_of(str(USER))
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id, lost_user_ids=[12, 9])
        response = await client.get(path_of(meeting_id), headers=with_token(token))

    transcription_id, created_at = transcription_of(migrated_database, meeting_id)
    assert response.status_code == HTTPStatus.OK
    assert response.headers["content-type"] == JSON_API
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == a_transcript_document(
        transcription_id=transcription_id,
        meeting_id=meeting_id,
        created_at=created_at,
        status="queued",
        lost_user_ids=[9, 12],
    )
    [asked] = monolith.asked
    assert asked.path == f"/internal/v1/workspaces/{WORKSPACE_ID}/meeting-access"
    assert asked.headers["Authorization"] == f"Bearer {transcript.service_token}"
    assert asked.headers["Member-Access-Token"] == token


async def test_a_member_with_view_reads_a_transcription_failed_at_the_hand_over_finished_then(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view", "host_meetings")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id, tracks=[], lost_user_ids=[7, 8])
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    transcription_id, created_at = transcription_of(migrated_database, meeting_id)
    assert response.status_code == HTTPStatus.OK
    assert response.json() == a_transcript_document(
        transcription_id=transcription_id,
        meeting_id=meeting_id,
        created_at=created_at,
        status="failed",
        lost_user_ids=[7, 8],
    )


async def test_a_meeting_without_a_transcript_is_answered_404_without_asking_the_monolith(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        response = await client.get(path_of(uuid.uuid4()), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert_refused(response, NOT_FOUND)
    assert monolith.asked == []


@pytest.mark.parametrize(
    "permissions",
    [
        pytest.param((), id="not a member, or no such workspace"),
        pytest.param(("host_meetings",), id="a member without view"),
    ],
)
async def test_a_transcript_outside_the_users_reach_is_answered_404(
    migrated_database: str, s3_up: str, monolith: FakeMonolith, permissions: tuple[str, ...]
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions(*permissions)
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert_refused(response, NOT_FOUND)


async def test_a_transcript_of_a_workspace_id_the_monolith_cannot_have_is_answered_404(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id, workspace_id=str(uuid.uuid4()))
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert_refused(response, NOT_FOUND)
    assert monolith.asked == []


@pytest.mark.parametrize(
    "meeting_id",
    [
        pytest.param("not-a-uuid", id="not a uuid"),
        pytest.param("0193A6C4-7F2E-7C3A-9B1D-2F4E6A8C0D1E", id="in capitals"),
        pytest.param("{0193a6c4-7f2e-7c3a-9b1d-2f4e6a8c0d1e}", id="in braces"),
        pytest.param("0193a6c47f2e7c3a9b1d2f4e6a8c0d1e", id="without hyphens"),
        pytest.param("urn:uuid:0193a6c4-7f2e-7c3a-9b1d-2f4e6a8c0d1e", id="as a urn"),
        pytest.param("{0193a6c47f2e-7c3a-9b1d2f4e6a8c0d1e}", id="braces in 36 characters"),
        pytest.param("0193a6c4-7f2e7c3a-9b1d-2f4e6a8c0d1e-", id="a hyphen out of place"),
    ],
)
async def test_a_meeting_id_that_is_not_one_is_answered_404(
    migrated_database: str, s3_up: str, monolith: FakeMonolith, meeting_id: str
) -> None:
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, uuid.UUID("0193a6c4-7f2e-7c3a-9b1d-2f4e6a8c0d1e"))
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert_refused(response, NOT_FOUND)
    assert monolith.asked == []


def _another_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param(dict, id="no cookie"),
        pytest.param(lambda: with_token(""), id="an empty cookie"),
        pytest.param(lambda: with_token("not-a-token"), id="not a token"),
        pytest.param(
            lambda: with_token(access_token_of("7", expires_in_seconds=-60)), id="expired"
        ),
        pytest.param(
            lambda: with_token(access_token_of("7", without_claims=("exp",))), id="no expiry"
        ),
        pytest.param(
            lambda: with_token(access_token_of("7", signed_with=_another_key())),
            id="signed with another key",
        ),
        pytest.param(
            lambda: with_token(with_its_user_changed(access_token_of("7"), "8")),
            id="its user changed after signing",
        ),
        pytest.param(lambda: with_token(hs256_signed_with_the_public_key(7)), id="hs256"),
        pytest.param(
            lambda: with_token(
                unsigned_token({"alg": "none", "typ": "JWT"}, {"sub": "7", "exp": 4102444800})
            ),
            id="alg none",
        ),
        pytest.param(
            lambda: with_token(access_token_of("7", without_claims=("sub",))), id="no user"
        ),
        pytest.param(
            lambda: with_token(access_token_of("7", without_claims=("jti",))),
            id="no token id, which a logout names",
        ),
        pytest.param(lambda: with_token(access_token_of(7)), id="a user id as a number"),
        pytest.param(lambda: signed_in_as("abc"), id="a user id not a number"),
        pytest.param(lambda: signed_in_as("0"), id="user id 0"),
        pytest.param(lambda: signed_in_as("-7"), id="a negative user id"),
        pytest.param(lambda: signed_in_as("7.5"), id="a fraction"),
        pytest.param(lambda: signed_in_as(" 7"), id="a user id with a space"),
        pytest.param(lambda: signed_in_as(chr(0x0667)), id="an arabic-indic digit"),
        pytest.param(lambda: signed_in_as(str(2**63)), id="past a 64-bit integer"),
        pytest.param(
            lambda: {"Authorization": f"Bearer {access_token_of('7')}"},
            id="in the authorization header",
        ),
    ],
)
async def test_a_request_without_a_valid_access_token_is_answered_401_before_its_meeting(
    migrated_database: str,
    s3_up: str,
    monolith: FakeMonolith,
    headers: Callable[[], dict[str, str]],
) -> None:
    sent = headers()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        response = await client.get(path_of("not-a-uuid"), headers=sent)

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert_refused(response, UNAUTHORIZED)
    assert monolith.asked == []


async def test_a_token_issued_by_a_monolith_whose_clock_is_ahead_is_taken(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        response = await client.get(
            path_of(meeting_id), headers=with_token(access_token_of("7", issued_ahead_seconds=5))
        )

    assert response.status_code == HTTPStatus.OK


async def test_the_largest_user_id_a_64_bit_integer_holds_is_taken(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        response = await client.get(path_of(meeting_id), headers=signed_in_as(str(2**63 - 1)))

    assert response.status_code == HTTPStatus.OK
    assert len(monolith.asked) == 1


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param((HTTPStatus.INTERNAL_SERVER_ERROR, {"permissions": ["view"]}), id="500"),
        pytest.param((HTTPStatus.OK, b"<html>"), id="not JSON"),
        pytest.param((HTTPStatus.OK, {"limits": None}), id="no permissions"),
    ],
)
async def test_a_monolith_that_does_not_say_what_the_member_may_do_is_answered_503(
    migrated_database: str,
    s3_up: str,
    monolith: FakeMonolith,
    logs: io.StringIO,
    answer: tuple[HTTPStatus, Json | bytes],
) -> None:
    meeting_id = uuid.uuid4()
    status, body = answer
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        monolith.answers(status, body)
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert_refused(response, SERVICE_UNAVAILABLE)
    [refused] = logged(logs, "transcript.http.jsonapi")
    assert (refused["level"], refused["message"]) == (
        "WARNING",
        "refused: the monolith did not say what the member may do",
    )
    assert (refused["workspace_id"], refused["user_id"]) == (WORKSPACE_ID, 7)
    assert isinstance(refused["duration_ms"], float)
    assert isinstance(refused["error"], str)


async def test_a_monolith_that_does_not_answer_in_time_is_answered_503(
    migrated_database: str, s3_up: str, silent_port: int
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(
        database_url=migrated_database,
        s3_url=s3_up,
        monolith_url=f"http://127.0.0.1:{silent_port}",
    )
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert_refused(response, SERVICE_UNAVAILABLE)


async def test_a_monolith_that_is_down_is_answered_503(
    migrated_database: str, s3_up: str, closed_port: int
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(
        database_url=migrated_database,
        s3_url=s3_up,
        monolith_url=f"http://127.0.0.1:{closed_port}",
    )
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_a_postgresql_that_is_down_is_answered_503(
    closed_port: int, s3_up: str, monolith: FakeMonolith, logs: io.StringIO
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(
        database_url=f"postgresql://transcript:secret@127.0.0.1:{closed_port}/transcript",
        s3_url=s3_up,
        monolith_url=monolith.url,
    )
    async with transcript as client:
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert_refused(response, SERVICE_UNAVAILABLE)
    [refused] = logged(logs, "transcript.http.jsonapi")
    assert (refused["level"], refused["message"], refused["meeting_id"]) == (
        "WARNING",
        "refused: PostgreSQL did not answer for the transcript",
        str(meeting_id),
    )
    assert refused["operation"] == "find the workspace of the transcript"
    assert monolith.asked == []


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_a_method_other_than_get_is_answered_405(
    migrated_database: str, s3_up: str, monolith: FakeMonolith, method: str
) -> None:
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        response = await client.request(method, path_of(uuid.uuid4()), headers=signed_in_as())

    assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED
    assert response.headers["allow"] == "GET"
    assert_refused(response, error_document(HTTPStatus.METHOD_NOT_ALLOWED, "Method Not Allowed."))


def key_of(track: Json) -> str:
    assert isinstance(track, dict)
    key = track["key"]
    assert isinstance(key, str)
    return key


def attributes_of(response: httpx.Response) -> dict[str, Json]:
    document = response.json()
    assert isinstance(document, dict)
    attributes = document["data"]["attributes"]
    assert isinstance(attributes, dict)
    return attributes


async def transcribed(
    database_url: str, *, speech_by_key: dict[str, Speech], finished_at: datetime
) -> None:
    """A worker runs the oldest queued transcription, with the S3 storage and the model as
    fakes that hold `speech_by_key`."""
    audio = FakeAudioStore()
    recognizer = FakeSpeechRecognizer()
    for key, speech in speech_by_key.items():
        audio.audio[key] = key.encode()
        recognizer.speech[key.encode()] = speech
    pool = new_pool(database_url)
    await pool.open()
    try:
        worker = worker_of(
            pool,
            WorkerPorts(audio_store=audio, recognizer=recognizer, clock=FakeClock(finished_at)),
        )
        assert await worker.claim_and_run_once()
    finally:
        await pool.close(timeout=1)


async def test_a_done_transcript_is_read_with_its_language_and_phrases_in_the_order_they_started(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        await transcribed(
            migrated_database,
            speech_by_key={
                key_of(FIRST_TRACK): Speech(
                    phrases=((0.2, 2.5, "Добрий день"), (5.0, 6.25, "Почнімо"))
                ),
                key_of(SECOND_TRACK): Speech(phrases=((0.5, 1.75, "Привіт"),)),
            },
            finished_at=datetime(2026, 12, 1, 10, 44, 52, 500_000, tzinfo=UTC),
        )
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.OK
    attributes = attributes_of(response)
    assert attributes["status"] == "done"
    assert attributes["language"] == "uk"
    assert attributes["lost_user_ids"] == [9]
    assert attributes["phrases"] == [
        {
            "user_id": 7,
            "started_at": "2026-12-01T10:00:03.320+00:00",
            "ended_at": "2026-12-01T10:00:05.620+00:00",
            "text": "Добрий день",
        },
        {
            "user_id": 8,
            "started_at": "2026-12-01T10:00:04.500+00:00",
            "ended_at": "2026-12-01T10:00:05.750+00:00",
            "text": "Привіт",
        },
        {
            "user_id": 7,
            "started_at": "2026-12-01T10:00:08.120+00:00",
            "ended_at": "2026-12-01T10:00:09.370+00:00",
            "text": "Почнімо",
        },
    ]
    assert attributes["finished_at"] == "2026-12-01T10:44:52+00:00"


async def test_a_done_transcript_without_speech_and_without_a_chosen_language_has_none(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id, language=None)
        await transcribed(
            migrated_database,
            speech_by_key={key_of(FIRST_TRACK): Speech(), key_of(SECOND_TRACK): Speech()},
            finished_at=datetime(2026, 12, 1, 10, 44, 52, tzinfo=UTC),
        )
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    attributes = attributes_of(response)
    assert (attributes["status"], attributes["language"], attributes["phrases"]) == (
        "done",
        None,
        [],
    )
    assert attributes["finished_at"] == "2026-12-01T10:44:52+00:00"


async def test_a_transcript_the_worker_failed_is_read_finished_when_it_failed(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        await transcribed(
            migrated_database,
            speech_by_key={key_of(FIRST_TRACK): Speech()},
            finished_at=datetime(2026, 12, 1, 10, 44, 52, tzinfo=UTC),
        )
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    attributes = attributes_of(response)
    assert (attributes["status"], attributes["phrases"]) == ("failed", [])
    assert attributes["finished_at"] == "2026-12-01T10:44:52+00:00"


async def a_done_transcript_with_its_phrases_locked(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> httpx.Response:
    """The answer to a GET of a done transcript while another transaction holds the table
    of phrases, so that a read of them does not answer."""
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        await transcribed(
            migrated_database,
            speech_by_key={
                key_of(FIRST_TRACK): Speech(phrases=((0.2, 2.5, "Grüß Gott"),)),
                key_of(SECOND_TRACK): Speech(),
            },
            finished_at=datetime(2026, 12, 1, 10, 44, 52, tzinfo=UTC),
        )
        with psycopg.connect(migrated_database) as holder:
            holder.execute("LOCK TABLE transcription_phrases IN ACCESS EXCLUSIVE MODE")
            return await client.get(path_of(meeting_id), headers=signed_in_as(USER))


async def test_a_user_out_of_reach_is_answered_404_without_the_phrases_being_read(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    monolith.answers_permissions()

    response = await a_done_transcript_with_its_phrases_locked(migrated_database, s3_up, monolith)

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert_refused(response, NOT_FOUND)
    assert len(monolith.asked) == 1


async def test_the_phrases_are_read_once_the_monolith_allows_view(
    migrated_database: str, s3_up: str, monolith: FakeMonolith, logs: io.StringIO
) -> None:
    monolith.answers_permissions("view")

    response = await a_done_transcript_with_its_phrases_locked(migrated_database, s3_up, monolith)

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert_refused(response, SERVICE_UNAVAILABLE)
    assert len(monolith.asked) == 1
    [refused] = logged(logs, "transcript.http.jsonapi")
    assert (refused["message"], refused["operation"]) == (
        "refused: PostgreSQL did not answer for the transcript",
        "read the transcript",
    )


async def test_two_reads_of_a_member_make_one_call_to_the_monolith(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    signed_in = signed_in_as(USER)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        first = await client.get(path_of(meeting_id), headers=signed_in)
        second = await client.get(path_of(meeting_id), headers=signed_in)
        metrics = await client.get("/metrics")

    assert (first.status_code, second.status_code) == (HTTPStatus.OK, HTTPStatus.OK)
    assert len(monolith.asked) == 1
    assert "transcript_access_hits_total 1.0" in metrics.text
    assert "transcript_access_misses_total 1.0" in metrics.text
    assert "transcript_access_misses_unanswered_total 0.0" in metrics.text


async def test_a_read_after_the_monolith_failed_on_a_miss_asks_it_again(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    signed_in = signed_in_as(USER)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        monolith.answers(HTTPStatus.INTERNAL_SERVER_ERROR, {"permissions": ["view"]})
        refused = await client.get(path_of(meeting_id), headers=signed_in)
        monolith.answers_permissions("view")
        read = await client.get(path_of(meeting_id), headers=signed_in)
        metrics = await client.get("/metrics")

    assert refused.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert read.status_code == HTTPStatus.OK
    assert len(monolith.asked) == 2
    assert "transcript_access_misses_unanswered_total 1.0" in metrics.text


async def test_a_kept_answer_lets_a_read_through_after_the_monolith_stops(
    migrated_database: str, s3_up: str
) -> None:
    meeting_id = uuid.uuid4()
    with ExitStack() as running_monolith:
        monolith = running_monolith.enter_context(FakeMonolith())
        monolith.answers_permissions("view")
        transcript = Transcript(
            database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url
        )
        signed_in = signed_in_as(USER)
        async with transcript as client:
            await handed_over(client, transcript, meeting_id)
            before = await client.get(path_of(meeting_id), headers=signed_in)
            running_monolith.close()
            after = await client.get(path_of(meeting_id), headers=signed_in)
            second_device = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
            another_user = await client.get(path_of(meeting_id), headers=signed_in_as(UserId(8)))

    assert (before.status_code, after.status_code) == (HTTPStatus.OK, HTTPStatus.OK)
    assert second_device.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert another_user.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_the_call_to_the_monolith_carries_the_reads_request_id(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        await client.get(
            path_of(meeting_id), headers={**signed_in_as(USER), "X-Request-Id": "8d0e5c1f"}
        )

    [asked] = monolith.asked
    assert asked.headers["X-Request-Id"] == "8d0e5c1f"


async def test_a_token_the_monolith_refuses_is_answered_401_and_asked_for_again(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    logged_out = signed_in_as(USER)
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        monolith.refuses_the_members_token()
        first = await client.get(path_of(meeting_id), headers=logged_out)
        second = await client.get(path_of(meeting_id), headers=logged_out)

    for response in (first, second):
        assert response.status_code == HTTPStatus.UNAUTHORIZED
        assert_refused(response, UNAUTHORIZED)
    assert len(monolith.asked) == 2


async def test_a_refusal_of_transcripts_own_service_token_is_answered_503(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        monolith.refuses_the_service_token()
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert_refused(response, SERVICE_UNAVAILABLE)


# A transcript is looked for before the monolith is asked, so a refused token is told 404 for
# a meeting without a transcript and 401 for one with it. Accepted, as Meet accepts it: the
# holder needs a token the monolith signed and that has not expired.
async def test_a_token_the_monolith_refuses_is_answered_404_for_a_meeting_without_a_transcript(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    monolith.refuses_the_members_token()
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        response = await client.get(path_of(uuid.uuid4()), headers=signed_in_as(USER))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert monolith.asked == []


async def test_a_member_whose_membership_ended_is_asked_for_again_and_refused(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    token = access_token_of(str(USER))
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        read = await client.get(path_of(meeting_id), headers=with_token(token))
        monolith.answers_permissions()
        kept = await client.get(path_of(meeting_id), headers=with_token(token))
        await transcript.signal_queue.deliver(
            str(SignalType.MEMBERSHIP_ENDED),
            signal_body_of(
                SignalType.MEMBERSHIP_ENDED, {"workspace_id": str(WORKSPACE_ID), "user_id": USER}
            ),
        )
        refused = await client.get(path_of(meeting_id), headers=with_token(token))

    assert [read.status_code, kept.status_code] == [HTTPStatus.OK, HTTPStatus.OK]
    assert refused.status_code == HTTPStatus.NOT_FOUND
    assert len(monolith.asked) == 2
    assert not transcript.signal_queue.open


async def test_a_token_logged_out_is_asked_for_again_and_answered_401(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    token = access_token_of(str(USER))
    jti = jwt.decode(token, options={"verify_signature": False})["jti"]
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        read = await client.get(path_of(meeting_id), headers=with_token(token))
        monolith.refuses_the_members_token()
        await transcript.signal_queue.deliver(
            str(SignalType.LOGGED_OUT), signal_body_of(SignalType.LOGGED_OUT, {"jti": jti})
        )
        refused = await client.get(path_of(meeting_id), headers=with_token(token))

    assert read.status_code == HTTPStatus.OK
    assert refused.status_code == HTTPStatus.UNAUTHORIZED
    assert_refused(refused, UNAUTHORIZED)
    assert len(monolith.asked) == 2
