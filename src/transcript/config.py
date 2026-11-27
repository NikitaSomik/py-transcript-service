"""Transcript's configuration, read from the environment once, at start."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

HIGHEST_PORT = 65535


class ConfigurationError(Exception):
    """The process cannot start: its message names the variables, never their values."""


class MissingVariablesError(ConfigurationError):
    pass


class MalformedVariableError(ConfigurationError):
    def __init__(self, name: str, *, must_be: str) -> None:
        super().__init__(f"{name} must be {must_be}")


@dataclass(frozen=True, kw_only=True)
class ListenAddress:
    host: str
    port: int


@dataclass(frozen=True, kw_only=True)
class ApiConfig:
    listen: ListenAddress
    database_url: str = field(repr=False)
    s3_url: str
    recordings_token: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class WorkerConfig:
    metrics_listen: ListenAddress


def api_config(environ: Mapping[str, str]) -> ApiConfig:
    env = _Required(environ)
    listen = env.value("LISTEN_ADDR")
    database = env.value("DATABASE_URL")
    s3 = env.value("S3_URL")
    recordings_token = env.value("RECORDINGS_TOKEN")
    env.refuse_missing()
    return ApiConfig(
        listen=_listen_address("LISTEN_ADDR", listen),
        database_url=_postgresql_url("DATABASE_URL", database),
        s3_url=_s3_url("S3_URL", s3),
        recordings_token=recordings_token,
    )


def worker_config(environ: Mapping[str, str]) -> WorkerConfig:
    env = _Required(environ)
    metrics_listen = env.value("METRICS_LISTEN_ADDR")
    env.refuse_missing()
    return WorkerConfig(metrics_listen=_listen_address("METRICS_LISTEN_ADDR", metrics_listen))


def database_url(environ: Mapping[str, str]) -> str:
    """All that the migrations need of the environment."""
    env = _Required(environ)
    database = env.value("DATABASE_URL")
    env.refuse_missing()
    return _postgresql_url("DATABASE_URL", database)


class _Required:
    """Collects the variables that are not set, so that one start names them all."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = environ
        self._missing: list[str] = []

    def value(self, name: str) -> str:
        value = self._environ.get(name, "")
        if value == "":
            self._missing.append(name)
        return value

    def refuse_missing(self) -> None:
        if self._missing:
            names = ", ".join(self._missing)
            raise MissingVariablesError(f"missing required environment variables: {names}")


def _listen_address(name: str, text: str) -> ListenAddress:
    must_be = "a host and a port, such as 0.0.0.0:8080"
    host, _, port = text.rpartition(":")
    if host == "" or not port.isdigit() or not 0 < int(port) <= HIGHEST_PORT:
        raise MalformedVariableError(name, must_be=must_be)
    return ListenAddress(host=host, port=int(port))


def _postgresql_url(name: str, text: str) -> str:
    if urlsplit(text).scheme not in {"postgresql", "postgres"}:
        raise MalformedVariableError(name, must_be="a postgresql:// URL")
    return text


def _s3_url(name: str, text: str) -> str:
    must_be = "an http or https URL with a host and no credentials, such as http://rustfs:9000"
    try:
        url = urlsplit(text)
        host = url.hostname
        port = url.port
    except ValueError as malformed:
        raise MalformedVariableError(name, must_be=must_be) from malformed
    if url.scheme not in {"http", "https"} or not host or url.username or url.password:
        raise MalformedVariableError(name, must_be=must_be)
    if port == 0:
        raise MalformedVariableError(name, must_be=must_be)
    return text
