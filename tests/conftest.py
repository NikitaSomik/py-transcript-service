import io
import logging
import os
import socket
import threading
import uuid
from collections.abc import Callable, Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql

from tests.monolith import FakeMonolith
from transcript.logs import json_log_handler
from transcript.postgres.migrate import apply_migrations, packaged_migrations

# The RustFS of `make up`, on the port its compose service publishes.
RUSTFS = "http://127.0.0.1:9002"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if url == "":
        pytest.fail("TEST_DATABASE_URL is not set: run `make up` and `make test`")
    return url


def the_url_of_another_database(database_url: str, name: str) -> str:
    """The same server and credentials with another database; a `dbname` in the query
    would win over the path, so it goes. The other options stay as written, since
    re-encoding them would turn a `%20` into a `+`, which libpq reads as a plus."""
    url = urlsplit(database_url)
    options = [option for option in url.query.split("&") if option.split("=")[0] != "dbname"]
    return url._replace(path=f"/{name}", query="&".join(options)).geturl()


@pytest.fixture
def empty_database(database_url: str) -> Iterator[str]:
    name = f"transcript_test_{uuid.uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield the_url_of_another_database(database_url, name)
    finally:
        with psycopg.connect(database_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def migrated_database(empty_database: str) -> str:
    apply_migrations(empty_database, packaged_migrations())
    return empty_database


@pytest.fixture
def closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port: int = listener.getsockname()[1]
    return port


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port that accepts connections and never says anything."""
    with socket.create_server(("127.0.0.1", 0), backlog=16) as listener:
        port: int = listener.getsockname()[1]
        yield port


@pytest.fixture
def monolith() -> Iterator[FakeMonolith]:
    with FakeMonolith() as fake:
        yield fake


@pytest.fixture
def s3_answering() -> Iterator[Callable[[HTTPStatus], str]]:
    """Start a fake S3 endpoint that answers an anonymous `GET /` with the given status and
    `HEAD /` with `501`, as RustFS 1.0.7 does."""
    servers: list[tuple[ThreadingHTTPServer, threading.Thread]] = []

    def start(status: HTTPStatus) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_HEAD(self) -> None:
                self.send_response(HTTPStatus.NOT_IMPLEMENTED)
                self.send_header("Content-Length", "0")
                self.end_headers()

            @override
            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture(scope="session")
def rustfs_url() -> str:
    """The RustFS of `make up` and of CI."""
    return os.environ.get("TEST_S3_URL", RUSTFS)


@pytest.fixture
def s3_up(s3_answering: Callable[[HTTPStatus], str]) -> str:
    """An S3 endpoint that answers an anonymous request, as one does: by refusing it."""
    return s3_answering(HTTPStatus.FORBIDDEN)


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = json_log_handler(stream)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    yield stream
    root.removeHandler(handler)
    root.setLevel(level)
