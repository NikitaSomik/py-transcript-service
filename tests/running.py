import httpx

from transcript.http.app import create_app
from transcript.metrics import new_registry
from transcript.postgres.database import PostgreSQL, new_pool
from transcript.s3.endpoint import S3Endpoint

READY_WITHIN_IN_TESTS = 0.5


class Transcript:
    """The real app with its real dependencies, reached through an HTTP client."""

    def __init__(self, *, database_url: str, s3_url: str) -> None:
        self.database_url = database_url
        self.s3_url = s3_url

    async def __aenter__(self) -> httpx.AsyncClient:
        self._pool = new_pool(self.database_url)
        await self._pool.open()
        self._s3_client = httpx.AsyncClient(trust_env=False)
        app = create_app(
            dependencies=[PostgreSQL(self._pool), S3Endpoint(self.s3_url, self._s3_client)],
            registry=new_registry(),
            ready_within=READY_WITHIN_IN_TESTS,
        )
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://transcript"
        )
        return self._client

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()
        await self._s3_client.aclose()
        await self._pool.close(timeout=1)
