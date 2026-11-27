"""Transcript's configuration, read from the environment once, at start."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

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
    access_token_public_key: RSAPublicKey
    monolith_url: str
    transcript_service_token: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class WorkerConfig:
    metrics_listen: ListenAddress


def api_config(environ: Mapping[str, str]) -> ApiConfig:
    env = _Required(environ)
    listen = env.value("LISTEN_ADDR")
    database = env.value("DATABASE_URL")
    s3 = env.value("S3_URL")
    recordings_token = env.value("RECORDINGS_TOKEN")
    public_key = env.value("ACCESS_TOKEN_PUBLIC_KEY")
    monolith = env.value("MONOLITH_URL")
    transcript_service_token = env.value("TRANSCRIPT_SERVICE_TOKEN")
    env.refuse_missing()
    return ApiConfig(
        listen=_listen_address("LISTEN_ADDR", listen),
        database_url=_postgresql_url("DATABASE_URL", database),
        s3_url=_http_url("S3_URL", s3, such_as="http://rustfs:9000"),
        recordings_token=recordings_token,
        access_token_public_key=_rsa_public_key("ACCESS_TOKEN_PUBLIC_KEY", public_key),
        monolith_url=_http_url("MONOLITH_URL", monolith, such_as="http://nginx"),
        transcript_service_token=transcript_service_token,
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


def _http_url(name: str, text: str, *, such_as: str) -> str:
    must_be = f"an http or https URL with a host and no credentials, such as {such_as}"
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


def _rsa_public_key(name: str, text: str) -> RSAPublicKey:
    in_pem = 'the key itself in PEM, beginning with "-----BEGIN PUBLIC KEY-----", not a path to it'
    if not text.lstrip().startswith("-----BEGIN PUBLIC KEY-----"):
        raise MalformedVariableError(name, must_be=in_pem)
    try:
        key = load_pem_public_key(text.encode())
    except ValueError as malformed:
        raise MalformedVariableError(name, must_be=in_pem) from malformed
    if not isinstance(key, RSAPublicKey):
        raise MalformedVariableError(
            name, must_be="an RSA key: access tokens are signed with RS256"
        )
    return key
