import asyncio
import contextlib
import time
from contextlib import closing
from typing import TYPE_CHECKING

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from transcript.config import S3Credentials
from transcript.domain.transcribe_recording import (
    AudioMissingError,
    AudioStoreUnavailableError,
    AudioTooLargeError,
)

if TYPE_CHECKING:
    # The client's types ship apart from boto3, for the type checker only.
    from types_boto3_s3 import S3Client

# A refusal that names the key, not the storage: the audio is not there.
_MISSING = frozenset({"NoSuchKey", "404"})


def new_s3_client(
    url: str, *, region: str, credentials: S3Credentials, answers_within: float
) -> "S3Client":
    """A client of the S3 storage at `url`, path-style as RustFS and Egress use it, that
    waits `answers_within` seconds to connect and for each read, and tries once more."""
    return boto3.client(
        "s3",
        endpoint_url=url,
        region_name=region,
        aws_access_key_id=credentials.access_key_id,
        aws_secret_access_key=credentials.secret_access_key,
        config=Config(
            s3={"addressing_style": "path"},
            connect_timeout=answers_within,
            read_timeout=answers_within,
            retries={"mode": "standard", "total_max_attempts": 2},
        ),
    )


class S3AudioStore:
    """The tracks' audio in a bucket of the S3 storage. The client blocks, so each read runs
    off the event loop."""

    def __init__(self, client: "S3Client", *, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    async def read(self, key: str, *, at_most_bytes: int) -> bytes:
        """Cancelled, even again while it waits, it waits for the thread's read to end,
        bounded by the client's timeouts, so that the client is never closed under it."""
        reading = asyncio.ensure_future(asyncio.to_thread(self._read, key, at_most_bytes))
        try:
            return await asyncio.shield(reading)
        except asyncio.CancelledError:
            await _until_done(reading)
            raise

    def _read(self, key: str, at_most_bytes: int) -> bytes:
        started = time.perf_counter()
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as refused:
            code = refused.response.get("Error", {}).get("Code", "")
            if code in _MISSING:
                raise AudioMissingError(key) from refused
            raise _unavailable(key, started=started, cause=f"answered {code}") from refused
        except BotoCoreError as unanswered:
            raise _unavailable(key, started=started, cause=_named(unanswered)) from unanswered
        with closing(response["Body"]) as body:
            size = response["ContentLength"]
            if size > at_most_bytes:
                raise AudioTooLargeError(key=key, size=size)
            try:
                content = body.read()
            except BotoCoreError as cut_off:
                raise _unavailable(key, started=started, cause=_named(cut_off)) from cut_off
        return content


def _unavailable(key: str, *, started: float, cause: str) -> AudioStoreUnavailableError:
    return AudioStoreUnavailableError(
        key=key, waited_seconds=time.perf_counter() - started, cause=cause
    )


def _named(error: BotoCoreError) -> str:
    return f"{type(error).__name__}: {error}"


async def _until_done(reading: "asyncio.Future[bytes]") -> None:
    """Wait for `reading` to end, however often the wait is cancelled, and drop its outcome:
    the caller was cancelled and takes none, and an outcome left unread is reported."""
    while not reading.done():
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({reading})
    if not reading.cancelled():
        reading.exception()
