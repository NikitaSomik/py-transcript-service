import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from http import HTTPStatus

import httpx
import pytest

from tests.monolith import (
    FakeMonolith,
    Json,
    MeetingAccessAnswer,
    a_workspace_id,
    sample_of,
)
from transcript.domain.access import (
    AccessToken,
    AccessTokenRefusedError,
    AccessUnknownError,
    MemberAccess,
    Permission,
)
from transcript.domain.recording import UserId
from transcript.logs import REQUEST_ID
from transcript.monolith.access import MonolithAccess

pytestmark = pytest.mark.anyio

ANSWERS_WITHIN = 0.5
USER = UserId(7)
TOKEN = AccessToken(
    raw="eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiI3In0.c2lnbmF0dXJl",
    user_id=USER,
    expires_at=datetime(2126, 11, 14, 10, 15, tzinfo=UTC),
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(trust_env=False) as client:
        yield client


def access_of(url: str, client: httpx.AsyncClient, *, service_token: str = "") -> MonolithAccess:
    return MonolithAccess(
        url,
        service_token=service_token or secrets.token_urlsafe(32),
        answers_within=ANSWERS_WITHIN,
        client=client,
    )


async def test_the_access_of_a_member_is_asked_with_the_service_token_and_their_token_and_read(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    workspace_id = a_workspace_id()
    token = secrets.token_urlsafe(32)
    monolith.answers_with(
        sample_of(MeetingAccessAnswer.MEMBER).replacing({"permissions": ["view", "host_meetings"]})
    )

    access = await access_of(monolith.url, client, service_token=token).of_member(
        workspace_id, TOKEN
    )

    assert access == MemberAccess(permissions=frozenset({"view", "host_meetings"}))
    assert access.allows(Permission.VIEW)
    [asked] = monolith.asked
    assert asked.path == f"/internal/v1/workspaces/{workspace_id}/meeting-access"
    assert (
        asked.headers["Authorization"],
        asked.headers["Member-Access-Token"],
        asked.headers["Accept"],
    ) == (f"Bearer {token}", TOKEN.raw, "application/json")
    assert "Cookie" not in asked.headers


async def test_the_monolith_is_asked_under_the_path_of_its_url(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    workspace_id = a_workspace_id()
    monolith.answers_permissions("view")

    await access_of(f"{monolith.url}/", client).of_member(workspace_id, TOKEN)

    [asked] = monolith.asked
    assert asked.path == f"/internal/v1/workspaces/{workspace_id}/meeting-access"


async def test_a_member_without_view_does_not_have_it(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions("host_meetings")

    access = await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    assert not access.allows(Permission.VIEW)


async def test_someone_who_is_not_a_member_has_no_permissions(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions()

    access = await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    assert access == MemberAccess(permissions=frozenset())


async def test_a_workspace_id_no_workspace_can_have_has_no_permissions_without_asking(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    access = await access_of(monolith.url, client).of_member(uuid.uuid4(), TOKEN)

    assert access == MemberAccess(permissions=frozenset())
    assert monolith.asked == []


async def test_a_members_token_the_monolith_refuses_is_refused(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    workspace_id = a_workspace_id()
    monolith.refuses_the_members_token()

    with pytest.raises(AccessTokenRefusedError) as refused:
        await access_of(monolith.url, client).of_member(workspace_id, TOKEN)

    assert str(refused.value) == (
        f"the monolith refused the access token of user 7 in workspace {workspace_id}"
    )


async def test_a_refusal_of_transcripts_service_token_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.refuses_the_service_token()

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    assert unknown.value.cause == "answered 401"


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(b"", id="no body"),
        pytest.param(b"<html>", id="not JSON"),
        pytest.param({"errors": {"code": "member_access_token_refused"}}, id="errors not a list"),
        pytest.param({"errors": ["member_access_token_refused"]}, id="an error not an object"),
        pytest.param({"code": "member_access_token_refused"}, id="the code outside errors"),
        pytest.param(
            {"errors": [{"status": "401", "code": "member_access_token_refuse"}]},
            id="another code",
        ),
        pytest.param(
            b'{"errors": [{"code": "member_access_token_refused"}' + b" " * (64 * 1024) + b"]}",
            id="too large",
        ),
    ],
)
async def test_a_401_of_a_misbehaving_monolith_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient, refusal: Json | bytes
) -> None:
    monolith.answers(HTTPStatus.UNAUTHORIZED, refusal)

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    assert unknown.value.cause == "answered 401"


async def test_a_403_refusing_the_members_token_of_a_misbehaving_monolith_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers(
        HTTPStatus.FORBIDDEN, sample_of(MeetingAccessAnswer.MEMBERS_TOKEN_REFUSED).body
    )

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    assert unknown.value.cause == "answered 403"


@pytest.mark.parametrize(
    "status",
    [
        HTTPStatus.NOT_FOUND,
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ],
)
async def test_a_misbehaving_monolith_answering_other_than_200_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient, status: HTTPStatus
) -> None:
    workspace_id = a_workspace_id()
    monolith.answers(status, {"permissions": ["view"], "limits": None})

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(workspace_id, TOKEN)

    assert (unknown.value.workspace_id, unknown.value.user_id, unknown.value.cause) == (
        workspace_id,
        USER,
        f"answered {status.value}",
    )
    assert TOKEN.raw not in str(unknown.value)


async def test_a_redirect_of_a_misbehaving_monolith_is_not_followed_and_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers(HTTPStatus.FOUND, b"", headers={"Location": f"{monolith.url}/elsewhere"})

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    assert unknown.value.cause == "answered 302"
    assert len(monolith.asked) == 1


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(b"<html>", id="not JSON"),
        pytest.param(b'["view"]', id="not an object"),
        pytest.param(b'{"limits": null}', id="no permissions"),
        pytest.param(b'{"permissions": null, "limits": null}', id="null permissions"),
        pytest.param(b'{"permissions": "view", "limits": null}', id="permissions not a list"),
        pytest.param(b'{"permissions": [1], "limits": null}', id="a permission not a string"),
        pytest.param(
            b'{"permissions": ["view"], "limits": null}' + b" " * (64 * 1024), id="too large"
        ),
        pytest.param(b"[" * 10_000 + b"]" * 10_000, id="nested deeper than json can read"),
    ],
)
async def test_an_answer_of_a_misbehaving_monolith_transcript_cannot_read_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient, answer: bytes
) -> None:
    monolith.answers(HTTPStatus.OK, answer)

    with pytest.raises(AccessUnknownError):
        await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)


async def test_a_monolith_that_is_down_leaves_the_access_unknown(
    closed_port: int, client: httpx.AsyncClient
) -> None:
    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(f"http://127.0.0.1:{closed_port}", client).of_member(
            a_workspace_id(), TOKEN
        )

    assert unknown.value.cause.startswith("ConnectError")


async def test_a_monolith_that_does_not_answer_in_time_leaves_the_access_unknown(
    silent_port: int, client: httpx.AsyncClient
) -> None:
    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(f"http://127.0.0.1:{silent_port}", client).of_member(
            a_workspace_id(), TOKEN
        )

    assert unknown.value.cause == f"no answer within {ANSWERS_WITHIN}s"
    assert unknown.value.waited_seconds >= ANSWERS_WITHIN


async def test_the_id_of_the_request_being_handled_is_sent_to_the_monolith(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions("view")

    bound = REQUEST_ID.set("8d0e5c1f")
    try:
        await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)
    finally:
        REQUEST_ID.reset(bound)

    [asked] = monolith.asked
    assert asked.headers["X-Request-Id"] == "8d0e5c1f"


async def test_no_request_id_is_sent_when_no_request_is_being_handled(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions("view")

    await access_of(monolith.url, client).of_member(a_workspace_id(), TOKEN)

    [asked] = monolith.asked
    assert "X-Request-Id" not in asked.headers
