import asyncio
import socket
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import boto3
import pytest
from botocore.config import Config
from types_boto3_s3 import S3Client

from transcript.config import S3Credentials
from transcript.domain.transcribe_recording import (
    AudioMissingError,
    AudioStoreUnavailableError,
    AudioTooLargeError,
)
from transcript.s3.audio_store import S3AudioStore, new_s3_client

pytestmark = pytest.mark.anyio

# The access key and the secret the compose service of RustFS sets.
RUSTFS_KEYS = ("transcript", "transcript-secret")
CREDENTIALS = S3Credentials(access_key_id=RUSTFS_KEYS[0], secret_access_key=RUSTFS_KEYS[1])
REGION = "us-east-1"
ANY_SIZE = 1024


@dataclass(frozen=True, kw_only=True)
class Bucket:
    name: str
    url: str
    client: S3Client


@pytest.fixture
def bucket(rustfs_url: str) -> Iterator[Bucket]:
    name = f"recordings-{uuid.uuid4().hex[:12]}"
    client = boto3.client(
        "s3",
        endpoint_url=rustfs_url,
        region_name=REGION,
        aws_access_key_id=CREDENTIALS.access_key_id,
        aws_secret_access_key=CREDENTIALS.secret_access_key,
        config=Config(s3={"addressing_style": "path"}),
    )
    client.create_bucket(Bucket=name)
    try:
        yield Bucket(name=name, url=rustfs_url, client=client)
    finally:
        for listed in client.list_objects_v2(Bucket=name).get("Contents", []):
            client.delete_object(Bucket=name, Key=listed["Key"])
        client.delete_bucket(Bucket=name)


def store_of(url: str, bucket: str, *, credentials: S3Credentials = CREDENTIALS) -> S3AudioStore:
    return S3AudioStore(
        new_s3_client(url, region=REGION, credentials=credentials, answers_within=0.5),
        bucket=bucket,
    )


async def test_the_audio_under_a_key_is_read(bucket: Bucket) -> None:
    key = f"recordings/{uuid.uuid4()}/TR_AMkÖne.ogg"
    await asyncio.to_thread(
        bucket.client.put_object, Bucket=bucket.name, Key=key, Body=b"OggS audio"
    )

    assert (
        await store_of(bucket.url, bucket.name).read(key, at_most_bytes=ANY_SIZE) == b"OggS audio"
    )


async def test_audio_of_exactly_the_size_allowed_is_read(bucket: Bucket) -> None:
    key = f"recordings/{uuid.uuid4()}/TR_full.ogg"
    await asyncio.to_thread(
        bucket.client.put_object, Bucket=bucket.name, Key=key, Body=b"OggS audio"
    )

    content = await store_of(bucket.url, bucket.name).read(key, at_most_bytes=len(b"OggS audio"))

    assert content == b"OggS audio"


async def test_audio_larger_than_allowed_is_refused_with_its_size(bucket: Bucket) -> None:
    key = f"recordings/{uuid.uuid4()}/TR_huge.ogg"
    await asyncio.to_thread(
        bucket.client.put_object, Bucket=bucket.name, Key=key, Body=b"OggS audio"
    )

    with pytest.raises(AudioTooLargeError) as too_large:
        await store_of(bucket.url, bucket.name).read(key, at_most_bytes=len(b"OggS audio") - 1)

    assert (too_large.value.key, too_large.value.size) == (key, len(b"OggS audio"))


async def test_a_key_with_no_audio_is_missing(bucket: Bucket) -> None:
    key = f"recordings/{uuid.uuid4()}/TR_gone.ogg"

    with pytest.raises(AudioMissingError) as missing:
        await store_of(bucket.url, bucket.name).read(key, at_most_bytes=ANY_SIZE)

    assert missing.value.key == key


async def test_an_s3_storage_that_does_not_listen_is_unavailable(closed_port: int) -> None:
    with pytest.raises(AudioStoreUnavailableError):
        await store_of(f"http://127.0.0.1:{closed_port}", "recordings").read(
            "recordings/a.ogg", at_most_bytes=ANY_SIZE
        )


async def test_an_s3_storage_that_does_not_answer_in_time_is_unavailable(
    silent_port: int,
) -> None:
    with pytest.raises(AudioStoreUnavailableError):
        await store_of(f"http://127.0.0.1:{silent_port}", "recordings").read(
            "recordings/a.ogg", at_most_bytes=ANY_SIZE
        )


async def test_an_s3_storage_that_refuses_the_keys_is_unavailable(bucket: Bucket) -> None:
    wrong = S3Credentials(access_key_id="transcript", secret_access_key=f"{RUSTFS_KEYS[1]}-wrong")

    with pytest.raises(AudioStoreUnavailableError):
        await store_of(bucket.url, bucket.name, credentials=wrong).read(
            "recordings/a.ogg", at_most_bytes=ANY_SIZE
        )


async def test_a_read_cancelled_again_while_it_waits_for_its_thread_still_waits_for_it() -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(5)
        store = store_of(f"http://127.0.0.1:{silent.getsockname()[1]}", "recordings")
        reading = asyncio.create_task(store.read("recordings/a.ogg", at_most_bytes=ANY_SIZE))
        connection, _ = await asyncio.to_thread(silent.accept)
        with connection:
            cancelled_at = time.perf_counter()
            reading.cancel()
            await asyncio.sleep(0)
            reading.cancel()
            with pytest.raises(asyncio.CancelledError):
                async with asyncio.timeout(5):
                    await reading

    # The client tries twice, and its second try waits out a whole read timeout after the
    # cancellation: returning sooner means the thread was left reading.
    assert time.perf_counter() - cancelled_at >= 0.5


async def test_the_audio_is_read_past_a_proxy_named_in_the_environment(
    bucket: Bucket, closed_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = f"recordings/{uuid.uuid4()}/TR_direct.ogg"
    await asyncio.to_thread(
        bucket.client.put_object, Bucket=bucket.name, Key=key, Body=b"OggS audio"
    )
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{closed_port}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    assert (
        await store_of(bucket.url, bucket.name).read(key, at_most_bytes=ANY_SIZE) == b"OggS audio"
    )


async def test_a_cancelled_delete_waits_for_its_thread() -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(5)
        store = store_of(f"http://127.0.0.1:{silent.getsockname()[1]}", "recordings")
        deleting = asyncio.create_task(store.delete("recordings/a.ogg"))
        connection, _ = await asyncio.to_thread(silent.accept)
        with connection:
            cancelled_at = time.perf_counter()
            deleting.cancel()
            with pytest.raises(asyncio.CancelledError):
                async with asyncio.timeout(5):
                    await deleting

    # As for a read: returning sooner means the thread was left deleting.
    assert time.perf_counter() - cancelled_at >= 0.5


async def test_the_audio_under_a_key_is_deleted_and_no_other(bucket: Bucket) -> None:
    deleted, kept = f"recordings/{uuid.uuid4()}/TR_AMkÖne.ogg", f"recordings/{uuid.uuid4()}/b.ogg"
    for key in (deleted, kept):
        await asyncio.to_thread(
            bucket.client.put_object, Bucket=bucket.name, Key=key, Body=b"OggS audio"
        )

    await store_of(bucket.url, bucket.name).delete(deleted)

    listed = await asyncio.to_thread(bucket.client.list_objects_v2, Bucket=bucket.name)
    assert [content["Key"] for content in listed.get("Contents", [])] == [kept]


async def test_deleting_a_key_with_no_audio_is_no_error(bucket: Bucket) -> None:
    await store_of(bucket.url, bucket.name).delete(f"recordings/{uuid.uuid4()}/TR_gone.ogg")


async def test_a_delete_an_s3_storage_does_not_answer_is_unavailable(silent_port: int) -> None:
    with pytest.raises(AudioStoreUnavailableError) as unavailable:
        await store_of(f"http://127.0.0.1:{silent_port}", "recordings").delete("recordings/a.ogg")

    assert (unavailable.value.operation, unavailable.value.key) == ("delete", "recordings/a.ogg")


async def test_a_delete_from_a_bucket_that_is_not_there_is_unavailable(bucket: Bucket) -> None:
    with pytest.raises(AudioStoreUnavailableError):
        await store_of(bucket.url, f"{bucket.name}-other").delete("recordings/a.ogg")


async def test_a_delete_with_keys_the_s3_storage_refuses_is_unavailable(bucket: Bucket) -> None:
    wrong = S3Credentials(access_key_id="transcript", secret_access_key=f"{RUSTFS_KEYS[1]}-wrong")

    with pytest.raises(AudioStoreUnavailableError):
        await store_of(bucket.url, bucket.name, credentials=wrong).delete("recordings/a.ogg")


async def test_a_404_that_is_not_the_s3_storages_leaves_the_audio_undeleted() -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as proxy:
        port = proxy.sockets[0].getsockname()[1]

        with pytest.raises(AudioStoreUnavailableError):
            await store_of(f"http://127.0.0.1:{port}", "recordings").delete("recordings/a.ogg")
