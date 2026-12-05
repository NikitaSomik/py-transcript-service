import asyncio
import json
import time
from http import HTTPStatus
from uuid import UUID

import httpx

from transcript.domain.access import (
    AccessToken,
    AccessTokenRefusedError,
    AccessUnknownError,
    MemberAccess,
)
from transcript.logs import REQUEST_ID

# The answer is a few hundred bytes; anything far larger is not the answer.
ANSWER_AT_MOST = 64 * 1024

_VERSION_7 = 7
# What the monolith's refusal of a member's token carries, and its refusal of Transcript's
# own service token does not (monolith 0045).
_MEMBERS_REFUSAL_CODE = "member_access_token_refused"


class _UnreadableAnswerError(Exception):
    pass


def can_be_a_workspace(workspace_id: UUID) -> bool:
    """The monolith gives its workspaces UUIDv7 ids, and its route takes no other."""
    return workspace_id.version == _VERSION_7


class MonolithAccess:
    """The monolith's internal endpoint of a member's meeting access, asked with
    Transcript's own service token and the member's access token."""

    def __init__(
        self,
        monolith_url: str,
        *,
        service_token: str,
        answers_within: float,
        client: httpx.AsyncClient,
    ) -> None:
        self._monolith_url = monolith_url.rstrip("/")
        self._service_token = service_token
        self._answers_within = answers_within
        self._client = client

    async def of_member(self, workspace_id: UUID, token: AccessToken) -> MemberAccess:
        """An id that no workspace of the monolith can have is answered here, as a workspace
        that does not exist: the monolith's route takes only UUIDv7 and says `404` to the
        rest, which would read as the monolith failing."""
        if not can_be_a_workspace(workspace_id):
            return MemberAccess(permissions=frozenset())

        asked = time.monotonic()
        try:
            async with asyncio.timeout(self._answers_within):
                return await self._ask_for(workspace_id, token)
        except TimeoutError as error:
            cause = f"no answer within {self._answers_within}s"
            raise self._unknown(workspace_id, token, asked, cause) from error
        except httpx.HTTPError as error:
            cause = f"{type(error).__name__}: {error}"
            raise self._unknown(workspace_id, token, asked, cause) from error
        except _UnreadableAnswerError as error:
            raise self._unknown(workspace_id, token, asked, str(error)) from error

    async def _ask_for(self, workspace_id: UUID, token: AccessToken) -> MemberAccess:
        endpoint = f"{self._monolith_url}/internal/v1/workspaces/{workspace_id}/meeting-access"
        headers = {
            "Authorization": f"Bearer {self._service_token}",
            "Member-Access-Token": token.raw,
            "Accept": "application/json",
        }
        request_id = REQUEST_ID.get()
        if request_id is not None:
            headers["X-Request-Id"] = request_id
        # The endpoint does not redirect. Whatever does is not the monolith's answer, and
        # following it would carry both tokens along.
        async with self._client.stream(
            "GET", endpoint, headers=headers, follow_redirects=False
        ) as response:
            if response.status_code == HTTPStatus.UNAUTHORIZED:
                if await _refuses_the_members_token(response):
                    raise AccessTokenRefusedError(workspace_id=workspace_id, user_id=token.user_id)
                raise _UnreadableAnswerError(f"answered {response.status_code}")
            if response.status_code != HTTPStatus.OK:
                raise _UnreadableAnswerError(f"answered {response.status_code}")
            body = await _body_of(response)
        return _access_from(body)

    def _unknown(
        self, workspace_id: UUID, token: AccessToken, asked: float, cause: str
    ) -> AccessUnknownError:
        return AccessUnknownError(
            workspace_id=workspace_id,
            user_id=token.user_id,
            waited_seconds=time.monotonic() - asked,
            cause=cause,
        )


async def _body_of(response: httpx.Response) -> bytes:
    """The body, read no further than past what any answer of the endpoint can be."""
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > ANSWER_AT_MOST:
            raise _UnreadableAnswerError(f"answered more than {ANSWER_AT_MOST} bytes")
    return bytes(body)


async def _refuses_the_members_token(response: httpx.Response) -> bool:
    """Tells the monolith refusing the member's token, which the member is told, from it
    refusing Transcript's own service token, which answers 401 without the code and is
    Transcript's misconfiguration."""
    try:
        refusal: object = json.loads(await _body_of(response))
    except (_UnreadableAnswerError, ValueError, RecursionError):
        return False
    if not isinstance(refusal, dict):
        return False
    errors: object = refusal.get("errors")
    if not isinstance(errors, list):
        return False
    return any(
        isinstance(error, dict) and error.get("code") == _MEMBERS_REFUSAL_CODE for error in errors
    )


def _access_from(body: bytes) -> MemberAccess:
    """Only the permissions are read: the limits of the plan are Meet's concern."""
    try:
        answer: object = json.loads(body)
    # Nesting deeper than the decoder's recursion limit fits well under the size cap.
    except (ValueError, RecursionError) as error:
        raise _UnreadableAnswerError(f"the answer is not JSON: {error}") from error
    if not isinstance(answer, dict):
        raise _UnreadableAnswerError("the answer is not a JSON object")
    permissions: object = answer.get("permissions")
    if not isinstance(permissions, list):
        raise _UnreadableAnswerError("the answer has no list of permissions")
    if not all(isinstance(permission, str) for permission in permissions):
        raise _UnreadableAnswerError("the answer has a permission that is not a string")
    return MemberAccess(permissions=frozenset(str(permission) for permission in permissions))
