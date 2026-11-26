import io
import json

import pytest

from tests.running import Transcript

pytestmark = pytest.mark.anyio


def request_lines(logs: io.StringIO) -> list[dict[str, object]]:
    lines: list[dict[str, object]] = []
    for text in logs.getvalue().splitlines():
        line = json.loads(text)
        assert isinstance(line, dict)
        if line["message"] == "request":
            lines.append(line)
    return lines


async def test_a_request_keeps_the_id_it_came_with_and_logs_it(
    database_url: str, s3_up: str, logs: io.StringIO
) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        response = await client.get("/health", headers={"X-Request-Id": "8d0e5c1f"})

    assert response.headers["X-Request-Id"] == "8d0e5c1f"
    [line] = request_lines(logs)
    assert line["request_id"] == "8d0e5c1f"
    assert line["method"] == "GET"
    assert line["path"] == "/health"
    assert line["status"] == 200
    assert isinstance(line["duration_ms"], float)
    assert line["level"] == "INFO"


async def test_a_request_without_an_id_gets_one_and_logs_it(
    database_url: str, s3_up: str, logs: io.StringIO
) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        response = await client.get("/health")

    made = response.headers["X-Request-Id"]
    assert len(made) >= 32
    [line] = request_lines(logs)
    assert line["request_id"] == made


@pytest.mark.parametrize(
    "sent",
    [
        pytest.param("x" * 129, id="too long"),
        pytest.param("one two", id="a space"),
        pytest.param("MÜLLER", id="not ascii"),
        pytest.param("", id="empty"),
    ],
)
async def test_a_request_with_an_id_unfit_for_a_log_gets_one_of_its_own(
    database_url: str, s3_up: str, logs: io.StringIO, sent: str
) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        response = await client.get("/health", headers={b"X-Request-Id": sent.encode()})

    made = response.headers["X-Request-Id"]
    assert made != sent
    assert len(made) >= 32
    [line] = request_lines(logs)
    assert line["request_id"] == made


async def test_a_line_logged_while_handling_a_request_carries_its_id(
    database_url: str, closed_port: int, logs: io.StringIO
) -> None:
    transcript = Transcript(database_url=database_url, s3_url=f"http://127.0.0.1:{closed_port}")
    async with transcript as client:
        await client.get("/ready", headers={"X-Request-Id": "ready-1"})

    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    [not_ready] = [line for line in lines if "dependency" in line]
    assert not_ready["request_id"] == "ready-1"
    assert not_ready["level"] == "WARNING"
