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
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.monolith import FakeMonolith
from tests.running import Transcript, access_token_of, monoliths_signing_key
from tests.test_recordings import (
    JSON_API,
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
                "finished_at": None,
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
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id, lost_user_ids=[12, 9])
        response = await client.get(path_of(meeting_id), headers=signed_in_as(USER))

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
    assert asked.path == f"/internal/v1/workspaces/{WORKSPACE_ID}/members/7/meeting-access"
    assert asked.headers["Authorization"] == f"Bearer {transcript.service_token}"


async def test_a_member_with_view_reads_a_transcription_failed_with_no_phrases(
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
    [asked] = monolith.asked
    assert asked.path.endswith(f"/members/{2**63 - 1}/meeting-access")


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


async def test_two_reads_of_a_member_make_one_call_to_the_monolith(
    migrated_database: str, s3_up: str, monolith: FakeMonolith
) -> None:
    meeting_id = uuid.uuid4()
    monolith.answers_permissions("view")
    transcript = Transcript(database_url=migrated_database, s3_url=s3_up, monolith_url=monolith.url)
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        first = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
        second = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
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
    async with transcript as client:
        await handed_over(client, transcript, meeting_id)
        monolith.answers(HTTPStatus.INTERNAL_SERVER_ERROR, {"permissions": ["view"]})
        refused = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
        monolith.answers_permissions("view")
        read = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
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
        async with transcript as client:
            await handed_over(client, transcript, meeting_id)
            before = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
            running_monolith.close()
            after = await client.get(path_of(meeting_id), headers=signed_in_as(USER))
            another_user = await client.get(path_of(meeting_id), headers=signed_in_as(UserId(8)))

    assert (before.status_code, after.status_code) == (HTTPStatus.OK, HTTPStatus.OK)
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
