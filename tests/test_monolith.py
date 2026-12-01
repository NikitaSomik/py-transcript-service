import secrets
import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus

import httpx
import pytest

from tests.monolith import FakeMonolith, a_workspace_id
from transcript.domain.access import AccessUnknownError, MemberAccess, Permission
from transcript.domain.recording import UserId
from transcript.logs import REQUEST_ID
from transcript.monolith.access import MonolithAccess

pytestmark = pytest.mark.anyio

ANSWERS_WITHIN = 0.5
USER = UserId(7)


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


async def test_the_access_of_a_member_is_asked_with_the_service_token_and_read(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    workspace_id = a_workspace_id()
    token = secrets.token_urlsafe(32)
    monolith.answers(
        HTTPStatus.OK,
        {"permissions": ["view", "host_meetings"], "limits": {"participants": 10, "minutes": 60}},
    )

    access = await access_of(monolith.url, client, service_token=token).of_member(
        workspace_id, USER
    )

    assert access == MemberAccess(permissions=frozenset({"view", "host_meetings"}))
    assert access.allows(Permission.VIEW)
    [asked] = monolith.asked
    assert asked.path == f"/internal/v1/workspaces/{workspace_id}/members/7/meeting-access"
    assert (asked.headers["Authorization"], asked.headers["Accept"]) == (
        f"Bearer {token}",
        "application/json",
    )


async def test_the_monolith_is_asked_under_the_path_of_its_url(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    workspace_id = a_workspace_id()
    monolith.answers_permissions("view")

    await access_of(f"{monolith.url}/", client).of_member(workspace_id, USER)

    [asked] = monolith.asked
    assert asked.path == f"/internal/v1/workspaces/{workspace_id}/members/7/meeting-access"


async def test_a_member_without_view_does_not_have_it(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions("host_meetings")

    access = await access_of(monolith.url, client).of_member(a_workspace_id(), USER)

    assert not access.allows(Permission.VIEW)


async def test_someone_who_is_not_a_member_has_no_permissions(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions()

    access = await access_of(monolith.url, client).of_member(a_workspace_id(), USER)

    assert access == MemberAccess(permissions=frozenset())


async def test_a_workspace_id_no_workspace_can_have_has_no_permissions_without_asking(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    access = await access_of(monolith.url, client).of_member(uuid.uuid4(), USER)

    assert access == MemberAccess(permissions=frozenset())
    assert monolith.asked == []


@pytest.mark.parametrize(
    "status",
    [
        HTTPStatus.NOT_FOUND,
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.SERVICE_UNAVAILABLE,
    ],
)
async def test_an_answer_other_than_200_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient, status: HTTPStatus
) -> None:
    workspace_id = a_workspace_id()
    monolith.answers(status, {"permissions": ["view"], "limits": None})

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(workspace_id, USER)

    assert (unknown.value.workspace_id, unknown.value.user_id, unknown.value.cause) == (
        workspace_id,
        USER,
        f"answered {status.value}",
    )


async def test_a_redirect_is_not_followed_and_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers(HTTPStatus.FOUND, b"", headers={"Location": f"{monolith.url}/elsewhere"})

    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(monolith.url, client).of_member(a_workspace_id(), USER)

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
async def test_an_answer_transcript_cannot_read_leaves_the_access_unknown(
    monolith: FakeMonolith, client: httpx.AsyncClient, answer: bytes
) -> None:
    monolith.answers(HTTPStatus.OK, answer)

    with pytest.raises(AccessUnknownError):
        await access_of(monolith.url, client).of_member(a_workspace_id(), USER)


async def test_a_monolith_that_is_down_leaves_the_access_unknown(
    closed_port: int, client: httpx.AsyncClient
) -> None:
    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(f"http://127.0.0.1:{closed_port}", client).of_member(a_workspace_id(), USER)

    assert unknown.value.cause.startswith("ConnectError")


async def test_a_monolith_that_does_not_answer_in_time_leaves_the_access_unknown(
    silent_port: int, client: httpx.AsyncClient
) -> None:
    with pytest.raises(AccessUnknownError) as unknown:
        await access_of(f"http://127.0.0.1:{silent_port}", client).of_member(a_workspace_id(), USER)

    assert unknown.value.cause == f"no answer within {ANSWERS_WITHIN}s"
    assert unknown.value.waited_seconds >= ANSWERS_WITHIN


async def test_the_id_of_the_request_being_handled_is_sent_to_the_monolith(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions("view")

    bound = REQUEST_ID.set("8d0e5c1f")
    try:
        await access_of(monolith.url, client).of_member(a_workspace_id(), USER)
    finally:
        REQUEST_ID.reset(bound)

    [asked] = monolith.asked
    assert asked.headers["X-Request-Id"] == "8d0e5c1f"


async def test_no_request_id_is_sent_when_no_request_is_being_handled(
    monolith: FakeMonolith, client: httpx.AsyncClient
) -> None:
    monolith.answers_permissions("view")

    await access_of(monolith.url, client).of_member(a_workspace_id(), USER)

    [asked] = monolith.asked
    assert "X-Request-Id" not in asked.headers
