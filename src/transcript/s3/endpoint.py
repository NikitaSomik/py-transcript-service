from http import HTTPStatus

import httpx

from transcript.readiness import DependencyUnavailableError


class S3Endpoint:
    """Answers whether the S3 storage is up, without credentials: an S3 server refuses an
    anonymous request, and a refusal is an answer. It asks with `GET`, since RustFS answers
    `HEAD /` with `501`."""

    name = "s3"

    def __init__(self, url: str, client: httpx.AsyncClient) -> None:
        self._url = url
        self._client = client

    async def check(self) -> None:
        try:
            response = await self._client.get(self._url)
        except httpx.HTTPError as error:
            raise DependencyUnavailableError(f"{type(error).__name__}: {error}") from error
        if response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
            raise DependencyUnavailableError(f"answered {response.status_code}")
