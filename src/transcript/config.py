"""Transcript's configuration, read from the environment once, at start."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

HIGHEST_PORT = 65535
_COMMIT_HASH = re.compile(r"[0-9a-f]{40}")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_MOST_DIGITS = 18
# AMQP 0-9-1's short string; RabbitMQ keeps names beginning with "amq." for itself.
_EXCHANGE = re.compile(r"(?!amq\.)[A-Za-z0-9_.:-]{1,255}")
LONGEST_LEASE = timedelta(days=1)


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
class S3Credentials:
    access_key_id: str
    secret_access_key: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class ApiConfig:
    listen: ListenAddress
    database_url: str = field(repr=False)
    s3_url: str
    recordings_token: str = field(repr=False)
    access_token_public_key: RSAPublicKey
    monolith_url: str
    transcript_service_token: str = field(repr=False)
    rabbitmq_url: str = field(repr=False)
    access_signals_exchange: str


@dataclass(frozen=True, kw_only=True)
class WorkerConfig:
    metrics_listen: ListenAddress
    database_url: str = field(repr=False)
    s3_url: str
    s3_bucket: str
    s3_region: str
    s3_credentials: S3Credentials
    whisper_model: str
    whisper_model_revision: str
    whisper_models_dir: str
    lease: timedelta
    lease_renewed_every: timedelta


def api_config(environ: Mapping[str, str]) -> ApiConfig:
    env = _Required(environ)
    listen = env.value("LISTEN_ADDR")
    database = env.value("DATABASE_URL")
    s3 = env.value("S3_URL")
    recordings_token = env.value("RECORDINGS_TOKEN")
    public_key = env.value("ACCESS_TOKEN_PUBLIC_KEY")
    monolith = env.value("MONOLITH_URL")
    transcript_service_token = env.value("TRANSCRIPT_SERVICE_TOKEN")
    rabbitmq = env.value("RABBITMQ_URL")
    exchange = env.value("ACCESS_SIGNALS_EXCHANGE")
    env.refuse_missing()
    return ApiConfig(
        listen=_listen_address("LISTEN_ADDR", listen),
        database_url=_postgresql_url("DATABASE_URL", database),
        s3_url=_s3_url("S3_URL", s3),
        recordings_token=recordings_token,
        access_token_public_key=_rsa_public_key("ACCESS_TOKEN_PUBLIC_KEY", public_key),
        monolith_url=_http_url("MONOLITH_URL", monolith, such_as="http://nginx"),
        transcript_service_token=transcript_service_token,
        rabbitmq_url=_amqp_url("RABBITMQ_URL", rabbitmq),
        access_signals_exchange=_exchange("ACCESS_SIGNALS_EXCHANGE", exchange),
    )


def worker_config(environ: Mapping[str, str]) -> WorkerConfig:
    env = _Required(environ)
    metrics_listen = env.value("METRICS_LISTEN_ADDR")
    database = env.value("DATABASE_URL")
    s3 = env.value("S3_URL")
    bucket = env.value("S3_BUCKET")
    region = env.value("S3_REGION")
    access_key_id = env.value("S3_ACCESS_KEY_ID")
    secret_access_key = env.value("S3_SECRET_ACCESS_KEY")
    whisper_model = env.value("WHISPER_MODEL")
    whisper_model_revision = env.value("WHISPER_MODEL_REVISION")
    whisper_models_dir = env.value("WHISPER_MODELS_DIR")
    lease = env.value("LEASE_SECONDS")
    renewed_every = env.value("LEASE_RENEWED_EVERY_SECONDS")
    env.refuse_missing()
    lease_lasts = _seconds("LEASE_SECONDS", lease)
    if lease_lasts > LONGEST_LEASE:
        raise MalformedVariableError("LEASE_SECONDS", must_be="a day at most")
    lease_renewed_every = _seconds("LEASE_RENEWED_EVERY_SECONDS", renewed_every)
    # More than twice a lease: a renewal PostgreSQL does not answer is tried again before the
    # lease runs out, not at the instant it does.
    if lease_renewed_every >= lease_lasts / 2:
        raise MalformedVariableError(
            "LEASE_RENEWED_EVERY_SECONDS", must_be="less than half of LEASE_SECONDS"
        )
    return WorkerConfig(
        metrics_listen=_listen_address("METRICS_LISTEN_ADDR", metrics_listen),
        database_url=_postgresql_url("DATABASE_URL", database),
        s3_url=_s3_url("S3_URL", s3),
        s3_bucket=_bucket("S3_BUCKET", bucket),
        s3_region=region,
        s3_credentials=S3Credentials(
            access_key_id=access_key_id, secret_access_key=secret_access_key
        ),
        whisper_model=whisper_model,
        whisper_model_revision=_commit_hash("WHISPER_MODEL_REVISION", whisper_model_revision),
        whisper_models_dir=whisper_models_dir,
        lease=lease_lasts,
        lease_renewed_every=lease_renewed_every,
    )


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
    if host == "" or not _is_whole_number(port) or not 0 < int(port) <= HIGHEST_PORT:
        raise MalformedVariableError(name, must_be=must_be)
    return ListenAddress(host=host, port=int(port))


def _seconds(name: str, text: str) -> timedelta:
    must_be = "a whole number of seconds above zero"
    if not _is_whole_number(text) or int(text) == 0:
        raise MalformedVariableError(name, must_be=must_be)
    try:
        return timedelta(seconds=int(text))
    except OverflowError as too_long:
        raise MalformedVariableError(name, must_be=must_be) from too_long


def _is_whole_number(text: str) -> bool:
    """Digits 0 to 9 only: `isdigit` alone also takes "²", which `int` refuses. At most
    `_MOST_DIGITS`, far past any port or duration, so that `int` never meets a text longer
    than it reads."""
    return text.isascii() and text.isdigit() and len(text) <= _MOST_DIGITS


def _commit_hash(name: str, text: str) -> str:
    if _COMMIT_HASH.fullmatch(text) is None:
        raise MalformedVariableError(name, must_be="a commit hash of 40 lowercase hex digits")
    return text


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


def _amqp_url(name: str, text: str) -> str:
    must_be = "an amqp or amqps URL with a host, such as amqp://transcript:secret@rabbitmq:5672"
    try:
        url = urlsplit(text)
        host = url.hostname
        port = url.port
    except ValueError as malformed:
        raise MalformedVariableError(name, must_be=must_be) from malformed
    if url.scheme not in {"amqp", "amqps"} or not host or port == 0:
        raise MalformedVariableError(name, must_be=must_be)
    return text


def _exchange(name: str, text: str) -> str:
    if _EXCHANGE.fullmatch(text) is None:
        raise MalformedVariableError(
            name,
            must_be="an exchange name of up to 255 letters, digits, '-', '_', '.' and ':',"
            " not beginning with amq.",
        )
    return text


def _s3_url(name: str, text: str) -> str:
    """The storage's root: a path would sit before every key, and the keys be looked for in
    the wrong place."""
    url = urlsplit(_http_url(name, text, such_as="http://rustfs:9000"))
    if url.path not in {"", "/"} or url.query or url.fragment:
        raise MalformedVariableError(
            name, must_be="the S3 storage's root, without a path or a query"
        )
    return text


def _bucket(name: str, text: str) -> str:
    if _BUCKET.fullmatch(text) is None:
        raise MalformedVariableError(
            name,
            must_be="a bucket name of S3's rules: 3 to 63 lowercase letters, digits, dots"
            " and hyphens, starting and ending with a letter or a digit",
        )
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
