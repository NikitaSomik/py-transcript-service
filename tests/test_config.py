from datetime import timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.running import monoliths_signing_key
from transcript.config import (
    ApiConfig,
    ListenAddress,
    MalformedVariableError,
    MissingVariablesError,
    S3Credentials,
    WorkerConfig,
    api_config,
    database_url,
    worker_config,
)

MONOLITHS_PUBLIC_KEY = monoliths_signing_key().public_key()
API_ENVIRONMENT = {
    "LISTEN_ADDR": "127.0.0.1:8080",
    "DATABASE_URL": "postgresql://transcript:s3cret@db:5432/transcript",
    "S3_URL": "http://rustfs:9000",
    "RECORDINGS_TOKEN": "s3cret-shared-with-meet",
    "ACCESS_TOKEN_PUBLIC_KEY": MONOLITHS_PUBLIC_KEY.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode(),
    "MONOLITH_URL": "http://nginx",
    "TRANSCRIPT_SERVICE_TOKEN": "s3cret-shared-with-the-monolith",
    "RABBITMQ_URL": "amqp://transcript:s3cret@rabbitmq:5672/%2F",
    "ACCESS_SIGNALS_EXCHANGE": "access_signals",
}
A_PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\ns3cret\n-----END PRIVATE KEY-----\n"
AN_EC_PUBLIC_KEY = (
    ec.generate_private_key(ec.SECP256R1())
    .public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)


def test_the_api_reads_every_variable_it_needs() -> None:
    assert api_config(API_ENVIRONMENT) == ApiConfig(
        listen=ListenAddress(host="127.0.0.1", port=8080),
        database_url="postgresql://transcript:s3cret@db:5432/transcript",
        s3_url="http://rustfs:9000",
        recordings_token=API_ENVIRONMENT["RECORDINGS_TOKEN"],
        access_token_public_key=MONOLITHS_PUBLIC_KEY,
        monolith_url="http://nginx",
        transcript_service_token=API_ENVIRONMENT["TRANSCRIPT_SERVICE_TOKEN"],
        rabbitmq_url="amqp://transcript:s3cret@rabbitmq:5672/%2F",
        access_signals_exchange="access_signals",
    )


def test_the_api_takes_rabbitmq_over_tls_and_an_exchange_named_with_dots_and_colons() -> None:
    config = api_config(
        {
            **API_ENVIRONMENT,
            "RABBITMQ_URL": "amqps://transcript:s3cret@rabbitmq.internal",
            "ACCESS_SIGNALS_EXCHANGE": "platform.access:signals-2",
        }
    )

    assert config.rabbitmq_url == "amqps://transcript:s3cret@rabbitmq.internal"
    assert config.access_signals_exchange == "platform.access:signals-2"


def test_the_api_configuration_does_not_show_its_secrets() -> None:
    shown = repr(api_config(API_ENVIRONMENT))

    assert "s3cret" not in shown


@pytest.mark.parametrize("name", sorted(API_ENVIRONMENT))
def test_the_api_names_a_variable_that_is_missing(name: str) -> None:
    environ = {key: value for key, value in API_ENVIRONMENT.items() if key != name}

    with pytest.raises(MissingVariablesError) as refused:
        api_config(environ)

    assert str(refused.value) == f"missing required environment variables: {name}"


@pytest.mark.parametrize("name", sorted(API_ENVIRONMENT))
def test_an_empty_variable_counts_as_missing(name: str) -> None:
    with pytest.raises(MissingVariablesError, match=name):
        api_config({**API_ENVIRONMENT, name: ""})


def test_the_api_names_every_missing_variable_at_once() -> None:
    with pytest.raises(MissingVariablesError) as refused:
        api_config({})

    assert str(refused.value) == (
        "missing required environment variables:"
        " LISTEN_ADDR, DATABASE_URL, S3_URL, RECORDINGS_TOKEN, ACCESS_TOKEN_PUBLIC_KEY,"
        " MONOLITH_URL, TRANSCRIPT_SERVICE_TOKEN, RABBITMQ_URL, ACCESS_SIGNALS_EXCHANGE"
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param(
            "DATABASE_URL", "mysql://transcript:s3cret@db/transcript", id="not postgresql"
        ),
        pytest.param("DATABASE_URL", "transcript:s3cret@db/transcript", id="no scheme"),
        pytest.param("S3_URL", "ftp://transcript:s3cret@rustfs", id="not http"),
        pytest.param("S3_URL", "http://", id="no host"),
        pytest.param("S3_URL", "http://transcript:s3cret@rustfs:9000", id="credentials"),
        pytest.param("S3_URL", "http://rustfs:s3", id="a port that is not a number"),
        pytest.param("S3_URL", "http://rustfs:70000", id="a port too high"),
        pytest.param("S3_URL", "http://rustfs:0", id="port zero"),
        pytest.param("LISTEN_ADDR", "8080", id="no host and port"),
        pytest.param("LISTEN_ADDR", ":8080", id="no host before the port"),
        pytest.param("LISTEN_ADDR", "127.0.0.1:http", id="a listen port that is not a number"),
        pytest.param("LISTEN_ADDR", "127.0.0.1:0", id="listen port zero"),
        pytest.param("LISTEN_ADDR", "127.0.0.1:65536", id="a listen port too high"),
        pytest.param("ACCESS_TOKEN_PUBLIC_KEY", "/run/secrets/s3cret.pem", id="a path to a key"),
        pytest.param("ACCESS_TOKEN_PUBLIC_KEY", A_PRIVATE_KEY, id="a private key"),
        pytest.param(
            "ACCESS_TOKEN_PUBLIC_KEY",
            "-----BEGIN PUBLIC KEY-----\ns3cret\n-----END PUBLIC KEY-----\n",
            id="not a key",
        ),
        pytest.param("ACCESS_TOKEN_PUBLIC_KEY", AN_EC_PUBLIC_KEY, id="not an rsa key"),
        pytest.param("MONOLITH_URL", "ftp://transcript:s3cret@nginx", id="monolith not http"),
        pytest.param("MONOLITH_URL", "http://", id="monolith without a host"),
        pytest.param("MONOLITH_URL", "http://transcript:s3cret@nginx", id="monolith credentials"),
        pytest.param("MONOLITH_URL", "nginx:80", id="monolith without a scheme"),
        pytest.param("RABBITMQ_URL", "http://transcript:s3cret@rabbitmq", id="rabbitmq not amqp"),
        pytest.param("RABBITMQ_URL", "amqp://transcript:s3cret@", id="rabbitmq without a host"),
        pytest.param(
            "RABBITMQ_URL", "amqp://transcript:s3cret@rabbitmq:0", id="rabbitmq port zero"
        ),
        pytest.param(
            "RABBITMQ_URL", "amqp://transcript:s3cret@rabbitmq:amqp", id="rabbitmq port a word"
        ),
        pytest.param("ACCESS_SIGNALS_EXCHANGE", "access signals", id="an exchange with a space"),
        pytest.param("ACCESS_SIGNALS_EXCHANGE", "amq.fanout", id="an exchange of rabbitmq's own"),
        pytest.param("ACCESS_SIGNALS_EXCHANGE", "x" * 256, id="an exchange name too long"),
    ],
)
def test_a_malformed_variable_is_named_and_its_value_is_not_shown(name: str, value: str) -> None:
    with pytest.raises(MalformedVariableError) as refused:
        api_config({**API_ENVIRONMENT, name: value})

    message = str(refused.value)
    assert message.startswith(f"{name} must be ")
    assert "s3cret" not in message


WORKER_ENVIRONMENT = {
    "METRICS_LISTEN_ADDR": "127.0.0.1:9100",
    "DATABASE_URL": "postgresql://transcript:s3cret@db:5432/transcript",
    "S3_URL": "http://rustfs:9000",
    "S3_BUCKET": "recordings",
    "S3_REGION": "us-east-1",
    "S3_ACCESS_KEY_ID": "transcript",
    "S3_SECRET_ACCESS_KEY": "s3cret-of-the-bucket",
    "WHISPER_MODEL": "tiny",
    "WHISPER_MODEL_REVISION": "d90ca5fe260221311c53c58e660288d3deb8d356",
    "WHISPER_MODELS_DIR": "/models",
    "LEASE_SECONDS": "300",
    "LEASE_RENEWED_EVERY_SECONDS": "60",
}


def test_the_worker_reads_every_variable_it_needs() -> None:
    assert worker_config(WORKER_ENVIRONMENT) == WorkerConfig(
        metrics_listen=ListenAddress(host="127.0.0.1", port=9100),
        database_url="postgresql://transcript:s3cret@db:5432/transcript",
        s3_url="http://rustfs:9000",
        s3_bucket="recordings",
        s3_region="us-east-1",
        s3_credentials=S3Credentials(
            access_key_id="transcript", secret_access_key=WORKER_ENVIRONMENT["S3_SECRET_ACCESS_KEY"]
        ),
        whisper_model="tiny",
        whisper_model_revision="d90ca5fe260221311c53c58e660288d3deb8d356",
        whisper_models_dir="/models",
        lease=timedelta(minutes=5),
        lease_renewed_every=timedelta(minutes=1),
    )


def test_the_worker_takes_a_lease_of_a_day_renewed_just_under_half_of_it() -> None:
    config = worker_config(
        {**WORKER_ENVIRONMENT, "LEASE_SECONDS": "86400", "LEASE_RENEWED_EVERY_SECONDS": "43199"}
    )

    assert (config.lease, config.lease_renewed_every) == (
        timedelta(days=1),
        timedelta(hours=12, seconds=-1),
    )


def test_the_worker_takes_an_s3_url_ending_in_a_slash_and_a_bucket_with_dots() -> None:
    config = worker_config(
        {**WORKER_ENVIRONMENT, "S3_URL": "http://rustfs:9000/", "S3_BUCKET": "meet.recordings-1"}
    )

    assert (config.s3_url, config.s3_bucket) == ("http://rustfs:9000/", "meet.recordings-1")


def test_the_worker_configuration_does_not_show_its_secrets() -> None:
    shown = repr(worker_config(WORKER_ENVIRONMENT))

    assert "s3cret" not in shown


def test_the_worker_names_every_missing_variable_at_once() -> None:
    with pytest.raises(MissingVariablesError) as refused:
        worker_config({})

    assert str(refused.value) == (
        "missing required environment variables: METRICS_LISTEN_ADDR, DATABASE_URL, S3_URL,"
        " S3_BUCKET, S3_REGION, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY, WHISPER_MODEL,"
        " WHISPER_MODEL_REVISION, WHISPER_MODELS_DIR, LEASE_SECONDS, LEASE_RENEWED_EVERY_SECONDS"
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("METRICS_LISTEN_ADDR", "9100", id="metrics without a host"),
        pytest.param("METRICS_LISTEN_ADDR", "127.0.0.1:0", id="metrics on port 0"),
        pytest.param("METRICS_LISTEN_ADDR", "127.0.0.1:metrics", id="metrics port not a number"),
        pytest.param("DATABASE_URL", "mysql://db/transcript", id="database not postgresql"),
        pytest.param("S3_URL", "rustfs:9000", id="s3 without a scheme"),
        pytest.param("WHISPER_MODEL_REVISION", "main", id="revision a branch"),
        pytest.param("WHISPER_MODEL_REVISION", "d90ca5f", id="revision a short hash"),
        pytest.param(
            "WHISPER_MODEL_REVISION",
            "D90CA5FE260221311C53C58E660288D3DEB8D356",
            id="revision in upper case",
        ),
        pytest.param("LEASE_SECONDS", "five minutes", id="lease not a number"),
        pytest.param("LEASE_SECONDS", "0", id="lease of nothing"),
        pytest.param("LEASE_SECONDS", "²", id="lease a superscript digit"),
        pytest.param("LEASE_SECONDS", "9" * 20, id="lease past what time can count"),
        pytest.param("LEASE_SECONDS", "9" * 4301, id="lease longer than int reads"),
        pytest.param("METRICS_LISTEN_ADDR", "127.0.0.1:²", id="metrics port a superscript digit"),
        pytest.param(
            "METRICS_LISTEN_ADDR",
            "127.0.0.1:" + "9" * 4301,
            id="metrics port longer than int reads",
        ),
        pytest.param("LEASE_RENEWED_EVERY_SECONDS", "-60", id="renewal below zero"),
        pytest.param("LEASE_RENEWED_EVERY_SECONDS", "300", id="renewal as long as the lease"),
        pytest.param(
            "LEASE_RENEWED_EVERY_SECONDS", "151", id="renewal past half the lease, one try a lease"
        ),
        pytest.param(
            "LEASE_RENEWED_EVERY_SECONDS", "150", id="renewal of half the lease, retried at expiry"
        ),
        pytest.param(
            "LEASE_RENEWED_EVERY_SECONDS", "5" + "0" * 13, id="renewal too long to double"
        ),
        pytest.param("LEASE_SECONDS", "86401", id="lease longer than a day"),
        pytest.param("S3_URL", "http://rustfs:9000/recordings", id="s3 url with a path"),
        pytest.param("S3_URL", "http://rustfs:9000?region=eu", id="s3 url with a query"),
        pytest.param("S3_BUCKET", "recordings/meet", id="bucket with a slash"),
        pytest.param("S3_BUCKET", "Recordings", id="bucket in capitals"),
        pytest.param("S3_BUCKET", "re", id="bucket too short"),
        pytest.param("S3_BUCKET", "-recordings", id="bucket starting with a hyphen"),
        pytest.param("LEASE_SECONDS", "1" + "0" * 12, id="lease past what a date can reach"),
    ],
)
def test_the_worker_refuses_a_malformed_variable(name: str, value: str) -> None:
    with pytest.raises(MalformedVariableError, match=rf"^{name} must be "):
        worker_config(WORKER_ENVIRONMENT | {name: value})


def test_the_migrations_refuse_a_database_url_that_is_not_postgresql() -> None:
    with pytest.raises(MalformedVariableError) as refused:
        database_url({"DATABASE_URL": "mysql://transcript:s3cret@db/transcript"})

    assert str(refused.value) == "DATABASE_URL must be a postgresql:// URL"


def test_the_migrations_need_only_the_database_url() -> None:
    url = "postgres://transcript:s3cret@db/transcript"
    assert database_url({"DATABASE_URL": url}) == url


def test_the_migrations_name_the_database_url_when_missing() -> None:
    with pytest.raises(MissingVariablesError, match="DATABASE_URL"):
        database_url({})
