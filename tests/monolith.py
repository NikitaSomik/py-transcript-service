import json
import secrets
import threading
import uuid
from dataclasses import dataclass, field, replace
from enum import StrEnum, auto
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Self, override

type Json = dict[str, Json] | list[Json] | str | int | float | bool | None

# A byte-for-byte copy of the monolith's, compared with it by `bin/compare-monolith-messages`.
MESSAGES = Path(__file__).resolve().parent.parent / "docs" / "messages"

# By the exact type, so that a boolean is not an integer, and an integer stands apart from a
# fraction, as JSON Schema tells them.
_JSON_TYPES: dict[type, str] = {
    type(None): "null",
    bool: "a boolean",
    int: "an integer",
    float: "a number",
    str: "a string",
    list: "an array",
    dict: "an object",
}


class MeetingAccessAnswer(StrEnum):
    """An answer of the monolith's meeting-access endpoint, of which it keeps a sample."""

    MEMBER = auto()
    MEMBER_WITHOUT_LIMITS = auto()
    NOT_A_MEMBER = auto()
    MEMBERS_TOKEN_REFUSED = auto()
    SERVICE_TOKEN_REFUSED = auto()


class NotAnAnswerOfTheMonolithError(Exception):
    """A test asked a sample for a field it does not hold, or for a value of another type."""


@dataclass(frozen=True, kw_only=True)
class Sample:
    status: HTTPStatus
    body: Json

    def replacing(self, values: dict[str, Json]) -> Self:
        """The sample with the values of fields it holds replaced, each by one of its type;
        an object among the values replaces only the fields it names."""
        return replace(self, body=_replaced(self.body, values, at=()))


def sample_of(answer: MeetingAccessAnswer) -> Sample:
    file: dict[str, Json] = json.loads(
        (MESSAGES / f"workspace.meeting_access.{answer}.sample.json").read_bytes()
    )
    status = file["status"]
    if not isinstance(status, int):
        raise TypeError(f"the sample of {answer} holds no status")
    return Sample(status=HTTPStatus(status), body=file["body"])


def _replaced(sample: Json, value: Json, *, at: tuple[str, ...]) -> Json:
    where = f"{'.'.join(at)}: " if at else ""
    if _type_of(sample) != _type_of(value):
        raise NotAnAnswerOfTheMonolithError(
            f"{where}the sample holds {_type_of(sample)}, not {_type_of(value)}"
        )
    if isinstance(sample, dict) and isinstance(value, dict):
        unknown = sorted(value.keys() - sample.keys())
        if unknown:
            raise NotAnAnswerOfTheMonolithError(
                f"{where}the sample holds no field {', '.join(unknown)}"
            )
        return {
            name: _replaced(held, value[name], at=(*at, name)) if name in value else held
            for name, held in sample.items()
        }
    if isinstance(sample, list) and isinstance(value, list):
        if not sample and value:
            raise NotAnAnswerOfTheMonolithError(
                f"{where}the sample's list is empty, so the type of its elements is unknown"
            )
        if sample and not value:
            raise NotAnAnswerOfTheMonolithError(
                f"{where}the sample's list holds elements; an empty one is another sample's"
            )
        return [
            _replaced(sample[0], element, at=(*at, str(index)))
            for index, element in enumerate(value)
        ]
    return value


def _type_of(value: Json) -> str:
    return _JSON_TYPES[type(value)]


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


def _answer_of(sample: Sample) -> _Answer:
    return _Answer(status=sample.status, body=json.dumps(sample.body).encode())


class FakeMonolith:
    """The monolith's meeting-access endpoint as a real HTTP server: it answers every GET
    with what it was told to, and keeps what it was asked."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._asked: list[Asked] = []
        self._answer = _answer_of(sample_of(MeetingAccessAnswer.NOT_A_MEMBER))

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

    def _answers_with(self, sample: Sample) -> None:
        with self._lock:
            self._answer = _answer_of(sample)

    def answers_permissions(self, *permissions: str) -> None:
        """As the monolith answers a member, with the sample's limits; with no permissions,
        as it answers someone who is not a member."""
        if not permissions:
            self._answers_with(sample_of(MeetingAccessAnswer.NOT_A_MEMBER))
            return
        member = sample_of(MeetingAccessAnswer.MEMBER)
        self._answers_with(member.replacing({"permissions": list(permissions)}))

    def refuses_the_members_token(self) -> None:
        """As the monolith answers for a member's token it refuses, such as one logged out."""
        self._answers_with(sample_of(MeetingAccessAnswer.MEMBERS_TOKEN_REFUSED))

    def refuses_the_service_token(self) -> None:
        """As the monolith answers for a service token it does not hold, whatever the
        member's token."""
        self._answers_with(sample_of(MeetingAccessAnswer.SERVICE_TOKEN_REFUSED))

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


class SignalType(StrEnum):
    """A signal of the monolith to forget a member's access, by its type name, of which it
    keeps a sample and a schema (monolith 0046)."""

    MEMBERSHIP_ENDED = "workspace.membership_ended"
    MEMBER_PERMISSIONS_CHANGED = "workspace.member_permissions_changed"
    LOGGED_OUT = "auth.logged_out"


def signal_sample_of(signal: SignalType) -> dict[str, Json]:
    sample: dict[str, Json] = json.loads((MESSAGES / f"{signal}.sample.json").read_bytes())
    return sample


def signal_schema_of(signal: SignalType) -> dict[str, Json]:
    schema: dict[str, Json] = json.loads((MESSAGES / f"{signal}.schema.json").read_bytes())
    return schema


def signal_body_of(signal: SignalType, values: dict[str, Json] | None = None) -> bytes:
    """The body of the monolith's sample of the signal, with the values of fields it holds
    replaced, each by one of its type."""
    return json.dumps(_replaced(signal_sample_of(signal), values or {}, at=())).encode()
