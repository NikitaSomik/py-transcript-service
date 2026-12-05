import json
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Self, override

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None


# The monolith's two refusals with 401, as its `MeetingAccessOfMemberTokenTest` pins them.
MEMBERS_TOKEN_REFUSED: Json = {
    "jsonapi": {"version": "1.1"},
    "errors": [
        {
            "status": "401",
            "detail": "Member access token refused.",
            "code": "member_access_token_refused",
            "title": "Member access token refused",
        }
    ],
}
SERVICE_TOKEN_REFUSED: Json = {
    "jsonapi": {"version": "1.1"},
    "errors": [{"status": "401", "detail": "Unauthorized."}],
}


def a_workspace_id() -> uuid.UUID:
    """A UUIDv7, as the monolith gives its workspaces: the standard library of Python 3.13
    makes none."""
    random = secrets.randbits(128)
    version_7 = (random & ~(0xF << 76)) | (0x7 << 76)
    rfc_9562_variant = (version_7 & ~(0b11 << 62)) | (0b10 << 62)
    return uuid.UUID(int=rfc_9562_variant)


@dataclass(frozen=True, kw_only=True)
class Asked:
    path: str
    headers: dict[str, str]


@dataclass(kw_only=True)
class _Answer:
    status: HTTPStatus
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


class FakeMonolith:
    """The monolith's meeting-access endpoint as a real HTTP server: it answers every GET
    with what it was told to, and keeps what it was asked."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._asked: list[Asked] = []
        self._answer = _Answer(status=HTTPStatus.OK, body=b'{"permissions": [], "limits": null}')

    def answers(
        self,
        status: HTTPStatus,
        body: Json | bytes,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        sent = body if isinstance(body, bytes) else json.dumps(body).encode()
        with self._lock:
            self._answer = _Answer(status=status, body=sent, headers=headers or {})

    def answers_permissions(self, *permissions: str) -> None:
        self.answers(HTTPStatus.OK, {"permissions": list(permissions), "limits": None})

    def refuses_the_members_token(self) -> None:
        """As the monolith answers for a member's token it refuses, such as one logged out."""
        self.answers(HTTPStatus.UNAUTHORIZED, MEMBERS_TOKEN_REFUSED)

    def refuses_the_service_token(self) -> None:
        """As the monolith answers for a service token it does not hold, whatever the
        member's token."""
        self.answers(HTTPStatus.UNAUTHORIZED, SERVICE_TOKEN_REFUSED)

    @property
    def asked(self) -> list[Asked]:
        with self._lock:
            return list(self._asked)

    def __enter__(self) -> Self:
        monolith = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                with monolith._lock:
                    monolith._asked.append(Asked(path=self.path, headers=dict(self.headers)))
                    answer = monolith._answer
                self.send_response(answer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer.body)))
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(answer.body)

            @override
            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # Shutting down waits for the server's next poll: a short one keeps each test short.
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.01,))
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
