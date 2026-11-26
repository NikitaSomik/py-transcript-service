import asyncio
import os
import signal
from http import HTTPStatus

import httpx
import pytest

from tests.running import Transcript
from transcript.config import ListenAddress, WorkerConfig
from transcript.metrics import new_registry
from transcript.worker import metrics_served, run_worker, run_worker_until_signalled


@pytest.mark.anyio
async def test_the_api_serves_its_metrics_in_prometheus_format(
    database_url: str, s3_up: str
) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        response = await client.get("/metrics")

    assert response.status_code == HTTPStatus.OK
    assert response.headers["content-type"].startswith("text/plain; version=")
    assert "python_info{" in response.text


@pytest.mark.anyio
async def test_the_api_counts_requests_by_route_and_status(database_url: str, s3_up: str) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        await client.get("/health")
        await client.get("/health")
        response = await client.get("/metrics")

    assert (
        'transcript_http_requests_total{method="GET",route="/health",status="200"} 2.0'
        in response.text
    )


@pytest.mark.anyio
async def test_the_api_counts_a_path_it_does_not_have_under_one_route(
    database_url: str, s3_up: str
) -> None:
    async with Transcript(database_url=database_url, s3_url=s3_up) as client:
        await client.get("/no-such-path")
        await client.get("/another/one")
        response = await client.get("/metrics")

    assert (
        'transcript_http_requests_total{method="GET",route="unmatched",status="404"} 2.0'
        in response.text
    )
    assert "no-such-path" not in response.text


def test_the_worker_serves_its_metrics_on_a_port_of_its_own() -> None:
    with metrics_served(ListenAddress(host="127.0.0.1", port=0), new_registry()) as port:
        response = httpx.get(f"http://127.0.0.1:{port}/metrics", trust_env=False)

    assert response.status_code == HTTPStatus.OK
    assert "python_info{" in response.text


def test_the_worker_stops_serving_its_metrics_once_stopped() -> None:
    with metrics_served(ListenAddress(host="127.0.0.1", port=0), new_registry()) as port:
        pass

    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{port}/metrics", trust_env=False)


@pytest.mark.anyio
async def test_the_worker_returns_once_told_to_stop() -> None:
    stop = asyncio.Event()
    stop.set()

    await run_worker(WorkerConfig(metrics_listen=ListenAddress(host="127.0.0.1", port=0)), stop)


@pytest.mark.anyio
async def test_the_worker_stops_on_sigterm(closed_port: int) -> None:
    config = WorkerConfig(metrics_listen=ListenAddress(host="127.0.0.1", port=closed_port))
    working = asyncio.create_task(run_worker_until_signalled(config))
    await asyncio.sleep(0)
    assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL, "the worker took no signal"

    os.kill(os.getpid(), signal.SIGTERM)

    async with asyncio.timeout(5):
        await working
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get(f"http://127.0.0.1:{closed_port}/metrics")
