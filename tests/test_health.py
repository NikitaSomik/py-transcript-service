import io
import json
from collections.abc import Callable
from http import HTTPStatus

import pytest

from tests.running import Transcript

pytestmark = pytest.mark.anyio


def database_at(port: int) -> str:
    return f"postgresql://transcript:secret@127.0.0.1:{port}/transcript"


async def test_health_answers_200_while_postgresql_and_s3_are_down(closed_port: int) -> None:
    transcript = Transcript(
        database_url=database_at(closed_port), s3_url=f"http://127.0.0.1:{closed_port}"
    )
    async with transcript as client:
        response = await client.get("/health")

    assert response.status_code == HTTPStatus.OK


async def test_ready_answers_200_when_postgresql_and_s3_answer(
    database_url: str, s3_up: str
) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.OK


async def test_ready_answers_200_when_the_s3_storage_is_rustfs(
    database_url: str, rustfs_url: str
) -> None:
    async with Transcript(database_url=database_url, s3_url=rustfs_url) as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.OK


async def test_ready_answers_503_when_postgresql_is_down(closed_port: int, s3_up: str) -> None:
    async with Transcript(database_url=database_at(closed_port), s3_url=s3_up) as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_ready_answers_503_when_postgresql_accepts_and_says_nothing(
    silent_port: int, s3_up: str
) -> None:
    async with Transcript(database_url=database_at(silent_port), s3_url=s3_up) as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_ready_answers_503_when_s3_is_down(database_url: str, closed_port: int) -> None:
    transcript = Transcript(database_url=database_url, s3_url=f"http://127.0.0.1:{closed_port}")
    async with transcript as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_ready_answers_503_when_s3_accepts_and_says_nothing(
    database_url: str, silent_port: int
) -> None:
    transcript = Transcript(database_url=database_url, s3_url=f"http://127.0.0.1:{silent_port}")
    async with transcript as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_ready_answers_503_when_s3_answers_with_a_server_error(
    database_url: str, s3_answering: Callable[[HTTPStatus], str]
) -> None:
    s3_url = s3_answering(HTTPStatus.SERVICE_UNAVAILABLE)
    async with Transcript(database_url=database_url, s3_url=s3_url) as client:
        response = await client.get("/ready")

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


async def test_ready_logs_which_dependency_does_not_answer(
    database_url: str, closed_port: int, logs: io.StringIO
) -> None:
    transcript = Transcript(database_url=database_url, s3_url=f"http://127.0.0.1:{closed_port}")
    async with transcript as client:
        await client.get("/ready")

    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    [not_ready] = [line for line in lines if "dependency" in line]
    assert not_ready["dependency"] == "s3"
    assert not_ready["error"] == "ConnectError: All connection attempts failed"
    assert isinstance(not_ready["duration_ms"], float)
