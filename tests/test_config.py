import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.running import monoliths_signing_key
from transcript.config import (
    ApiConfig,
    ListenAddress,
    MalformedVariableError,
    MissingVariablesError,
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
    )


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
        " MONOLITH_URL, TRANSCRIPT_SERVICE_TOKEN"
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
    ],
)
def test_a_malformed_variable_is_named_and_its_value_is_not_shown(name: str, value: str) -> None:
    with pytest.raises(MalformedVariableError) as refused:
        api_config({**API_ENVIRONMENT, name: value})

    message = str(refused.value)
    assert message.startswith(f"{name} must be ")
    assert "s3cret" not in message


def test_the_worker_reads_the_address_of_its_metrics() -> None:
    assert worker_config({"METRICS_LISTEN_ADDR": "127.0.0.1:9100"}) == WorkerConfig(
        metrics_listen=ListenAddress(host="127.0.0.1", port=9100)
    )


def test_the_worker_names_the_address_of_its_metrics_when_missing() -> None:
    with pytest.raises(MissingVariablesError, match="METRICS_LISTEN_ADDR"):
        worker_config(API_ENVIRONMENT)


@pytest.mark.parametrize("value", ["9100", "127.0.0.1:0", "127.0.0.1:metrics"])
def test_the_worker_refuses_a_malformed_address_of_its_metrics(value: str) -> None:
    with pytest.raises(MalformedVariableError, match=r"^METRICS_LISTEN_ADDR must be "):
        worker_config({"METRICS_LISTEN_ADDR": value})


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
