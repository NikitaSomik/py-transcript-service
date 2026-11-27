import secrets

import httpx

from transcript.domain.take_recording import TakeRecording
from transcript.http.app import create_app
from transcript.metrics import new_registry
from transcript.postgres.database import PostgreSQL, new_pool
from transcript.postgres.transcriptions import PostgreSQLTranscriptions
from transcript.s3.endpoint import S3Endpoint

ANSWERS_WITHIN_IN_TESTS = 0.5


class Transcript:
    """The real app with its real dependencies, reached through an HTTP client; Meet's token
    is made for each app."""

    def __init__(self, *, database_url: str, s3_url: str) -> None:
        self.database_url = database_url
        self.s3_url = s3_url
        self.recordings_token = secrets.token_urlsafe(32)

    async def __aenter__(self) -> httpx.AsyncClient:
        self._pool = new_pool(self.database_url)
        await self._pool.open()
        self._s3_client = httpx.AsyncClient(trust_env=False)
        app = create_app(
            dependencies=[PostgreSQL(self._pool), S3Endpoint(self.s3_url, self._s3_client)],
            registry=new_registry(),
            ready_within=ANSWERS_WITHIN_IN_TESTS,
            take_recording=TakeRecording(
                PostgreSQLTranscriptions(self._pool, answers_within=ANSWERS_WITHIN_IN_TESTS)
            ),
            recordings_token=self.recordings_token,
        )
        # An error the app has no answer for reaches the client as uvicorn would send it.
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://transcript",
        )
        return self._client

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()
        await self._s3_client.aclose()
        await self._pool.close(timeout=1)
