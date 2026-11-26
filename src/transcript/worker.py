import logging
import threading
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


def run_worker(config: WorkerConfig, stop: threading.Event) -> None:
    """Serve the worker's metrics until `stop` is set; it claims no transcription yet."""
    with metrics_served(config.metrics_listen, new_registry()) as port:
        logger.info("the worker serves its metrics", extra={"port": port})
        stop.wait()
