import functools
import secrets
import time
from contextlib import AsyncExitStack

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from transcript.accesscache.cache import AccessCache, ticks_every
from transcript.accesstoken.verifier import AccessTokenVerifier
from transcript.domain.read_transcript import ReadTranscript
from transcript.domain.take_recording import TakeRecording
from transcript.http.app import create_app
from transcript.http.recordings import recordings_router
from transcript.http.transcripts import transcripts_router
from transcript.metrics import new_registry
from transcript.monolith.access import MonolithAccess
from transcript.postgres.database import PostgreSQL, new_pool
from transcript.postgres.transcriptions import PostgreSQLTranscriptions
from transcript.postgres.transcripts import PostgreSQLTranscripts
from transcript.s3.endpoint import S3Endpoint

ANSWERS_WITHIN_IN_TESTS = 0.5
# `.invalid` never resolves (RFC 6761): an app that is not meant to ask the monolith cannot.
UNREACHABLE_MONOLITH = "http://monolith.invalid"
ACCESS_TOKEN_LIVES_SECONDS = 15 * 60
SWEEP_EVERY_SECONDS = 60


@functools.cache
def monoliths_signing_key() -> RSAPrivateKey:
    """The key pair the monolith signs access tokens with, one for the whole test run:
    making an RSA key takes long enough to matter in every test."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def access_token_of(
    subject: str | int,
    *,
    signed_with: RSAPrivateKey | None = None,
    expires_in_seconds: int = ACCESS_TOKEN_LIVES_SECONDS,
    issued_ahead_seconds: int = 0,
    without_claims: tuple[str, ...] = (),
) -> str:
    """An access token as the monolith signs it, naming its user in `sub`; a monolith whose
    clock is ahead issues it `issued_ahead_seconds` from now."""
    now = int(time.time())
    payload: dict[str, object] = {
        "sub": subject,
        "iat": now + issued_ahead_seconds,
        "exp": now + expires_in_seconds,
    }
    for name in without_claims:
        del payload[name]
    key = signed_with or monoliths_signing_key()
    return jwt.encode(payload, key, algorithm="RS256")


class Transcript:
    """The real app with its real dependencies, reached through an HTTP client; Meet's token
    and Transcript's service token are made for each app."""

    def __init__(
        self, *, database_url: str, s3_url: str, monolith_url: str = UNREACHABLE_MONOLITH
    ) -> None:
        self.database_url = database_url
        self.s3_url = s3_url
        self.monolith_url = monolith_url
        self.recordings_token = secrets.token_urlsafe(32)
        self.service_token = secrets.token_urlsafe(32)

    async def __aenter__(self) -> httpx.AsyncClient:
        self._pool = new_pool(self.database_url)
        await self._pool.open()
        self._s3_client = httpx.AsyncClient(trust_env=False)
        self._monolith_client = httpx.AsyncClient(trust_env=False)
        registry = new_registry()
        access = AccessCache(
            MonolithAccess(
                self.monolith_url,
                service_token=self.service_token,
                answers_within=ANSWERS_WITHIN_IN_TESTS,
                client=self._monolith_client,
            ),
            now=time.monotonic,
            registry=registry,
        )
        self._running = AsyncExitStack()
        await self._running.enter_async_context(access.running(ticks_every(SWEEP_EVERY_SECONDS)))
        app = create_app(
            dependencies=[PostgreSQL(self._pool), S3Endpoint(self.s3_url, self._s3_client)],
            registry=registry,
            ready_within=ANSWERS_WITHIN_IN_TESTS,
            routers=[
                recordings_router(
                    take_recording=TakeRecording(
                        PostgreSQLTranscriptions(self._pool, answers_within=ANSWERS_WITHIN_IN_TESTS)
                    ),
                    recordings_token=self.recordings_token,
                ),
                transcripts_router(
                    read_transcript=ReadTranscript(
                        transcripts=PostgreSQLTranscripts(
                            self._pool, answers_within=ANSWERS_WITHIN_IN_TESTS
                        ),
                        access=access,
                    ),
                    access_tokens=AccessTokenVerifier(monoliths_signing_key().public_key()),
                ),
            ],
        )
        # An error the app has no answer for reaches the client as uvicorn would send it.
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://transcript",
        )
        return self._client

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()
        await self._running.aclose()
        await self._monolith_client.aclose()
        await self._s3_client.aclose()
        await self._pool.close(timeout=1)
