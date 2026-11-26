import asyncio
import logging
import signal
from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import CollectorRegistry, start_http_server

from transcript.config import ListenAddress, WorkerConfig
from transcript.metrics import new_registry

logger = logging.getLogger(__name__)


@contextmanager
def metrics_served(listen: ListenAddress, registry: CollectorRegistry) -> Iterator[int]:
    """Serve `/metrics` while the block runs; yield the port it listens on."""
    server, thread = start_http_server(listen.port, addr=listen.host, registry=registry)
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def run_worker(config: WorkerConfig, stop: asyncio.Event) -> None:
    """Serve the worker's metrics until `stop` is set; it claims no transcription yet."""
    with metrics_served(config.metrics_listen, new_registry()) as port:
        logger.info("the worker serves its metrics", extra={"port": port})
        await stop.wait()
    logger.info("the worker stopped")


async def run_worker_until_signalled(config: WorkerConfig) -> None:
    """Run the worker until SIGTERM or SIGINT. The event loop takes the signal, so that its
    handler never runs inside a lock the worker holds."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stopping in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(stopping, stop.set)
    await run_worker(config, stop)
