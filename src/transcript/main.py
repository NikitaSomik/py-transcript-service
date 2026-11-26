import asyncio
import logging
import os
import signal
import sys
import threading
from collections.abc import Mapping, Sequence

import httpx
import uvicorn

from transcript.config import ApiConfig, ConfigurationError, api_config, database_url, worker_config
from transcript.http.app import create_app
from transcript.logs import json_log_handler
from transcript.metrics import new_registry
from transcript.postgres.database import PostgreSQL, new_pool
from transcript.postgres.migrations import REPOSITORY_MIGRATIONS, apply_migrations
from transcript.s3.endpoint import S3Endpoint
from transcript.worker import run_worker

logger = logging.getLogger(__name__)

# Whoever asks for /ready has a timeout of its own: a dependency that accepts and then says
# nothing must not hold the answer past it.
READY_WITHIN_SECONDS = 2.0
S3_ANSWERS_WITHIN_SECONDS = 2.0

COMMANDS = "api, worker or migrate"


class UnknownCommandError(Exception):
    pass


def main() -> None:
    root = logging.getLogger()
    root.addHandler(json_log_handler(sys.stdout))
    root.setLevel(logging.INFO)
    try:
        run(sys.argv[1:], os.environ)
    except (ConfigurationError, UnknownCommandError) as refused:
        sys.stderr.write(f"transcript: {refused}\n")
        raise SystemExit(1) from refused


def run(command: Sequence[str], environ: Mapping[str, str]) -> None:
    """Serve the API, run the worker or apply the migrations, as `command` says."""
    match command:
        case ["api"]:
            asyncio.run(_serve_api(api_config(environ)))
        case ["worker"]:
            config = worker_config(environ)
            stop = threading.Event()
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
            signal.signal(signal.SIGINT, lambda *_: stop.set())
            run_worker(config, stop)
        case ["migrate"]:
            applied = apply_migrations(database_url(environ), REPOSITORY_MIGRATIONS)
            logger.info("the database is at the newest migration", extra={"applied": applied})
        case _:
            raise UnknownCommandError(f"transcript takes one command: {COMMANDS}")


async def _serve_api(config: ApiConfig) -> None:
    async with (
        new_pool(config.database_url) as pool,
        httpx.AsyncClient(timeout=S3_ANSWERS_WITHIN_SECONDS, trust_env=False) as s3_client,
    ):
        app = create_app(
            dependencies=[PostgreSQL(pool), S3Endpoint(config.s3_url, s3_client)],
            registry=new_registry(),
            ready_within=READY_WITHIN_SECONDS,
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=config.listen.host,
                port=config.listen.port,
                log_config=None,
                access_log=False,
                server_header=False,
            )
        )
        await server.serve()
