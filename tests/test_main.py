import psycopg
import pytest

from transcript.config import MissingVariablesError
from transcript.main import UnknownCommandError, run


@pytest.mark.parametrize(
    "command",
    [
        pytest.param([], id="none"),
        pytest.param(["serve"], id="unknown"),
        pytest.param(["migrate", "now"], id="too many"),
    ],
)
def test_run_refuses_a_command_it_does_not_have(command: list[str]) -> None:
    with pytest.raises(UnknownCommandError, match="api, worker or migrate"):
        run(command, {})


@pytest.mark.parametrize(
    ("command", "missing"),
    [
        pytest.param(
            ["api"],
            "LISTEN_ADDR, DATABASE_URL, S3_URL, RECORDINGS_TOKEN, ACCESS_TOKEN_PUBLIC_KEY,"
            " MONOLITH_URL, TRANSCRIPT_SERVICE_TOKEN, RABBITMQ_URL, ACCESS_SIGNALS_EXCHANGE",
            id="api",
        ),
        pytest.param(
            ["worker"],
            "METRICS_LISTEN_ADDR, DATABASE_URL, S3_URL, S3_BUCKET, S3_REGION, S3_ACCESS_KEY_ID,"
            " S3_SECRET_ACCESS_KEY, WHISPER_MODEL, WHISPER_MODEL_REVISION, WHISPER_MODELS_DIR,"
            " LEASE_SECONDS, LEASE_RENEWED_EVERY_SECONDS",
            id="worker",
        ),
        pytest.param(["migrate"], "DATABASE_URL", id="migrate"),
    ],
)
def test_run_stops_at_start_naming_what_is_missing(command: list[str], missing: str) -> None:
    with pytest.raises(MissingVariablesError) as refused:
        run(command, {})

    assert str(refused.value) == f"missing required environment variables: {missing}"


def test_migrate_brings_the_database_to_the_migrations_in_the_package(
    empty_database: str,
) -> None:
    run(["migrate"], {"DATABASE_URL": empty_database})
    run(["migrate"], {"DATABASE_URL": empty_database})

    with psycopg.connect(empty_database) as connection:
        row = connection.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()
    assert row == (True,)
