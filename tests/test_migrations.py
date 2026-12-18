import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from tests.conftest import the_url_of_another_database
from transcript.postgres.migrate import (
    MalformedMigrationError,
    apply_migrations,
    packaged_migrations,
)

FAILED_MEETING = uuid.UUID("0193a5c4-1111-7000-8000-000000000001")
QUEUED_MEETING = uuid.UUID("0193a5c4-2222-7000-8000-000000000002")


def write(directory: Path, name: str, statements: str) -> None:
    (directory / name).write_text(statements)


def columns_of(database_url: str, table: str) -> list[str]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    return [row[0] for row in rows]


@pytest.fixture
def two_migrations(tmp_path: Path) -> Path:
    write(
        tmp_path,
        "00002_recordings_remember_their_language.sql",
        "ALTER TABLE recordings ADD COLUMN language text NOT NULL;",
    )
    write(
        tmp_path,
        "00001_create_recordings.sql",
        "CREATE TABLE recordings (meeting_id uuid PRIMARY KEY);"
        " CREATE INDEX recordings_by_meeting ON recordings (meeting_id);",
    )
    return tmp_path


def test_the_migrations_are_applied_in_order(empty_database: str, two_migrations: Path) -> None:
    applied = apply_migrations(empty_database, two_migrations)

    assert applied == [
        "00001_create_recordings",
        "00002_recordings_remember_their_language",
    ]
    assert columns_of(empty_database, "recordings") == ["meeting_id", "language"]


def test_the_migrations_change_nothing_the_second_time(
    empty_database: str, two_migrations: Path
) -> None:
    apply_migrations(empty_database, two_migrations)

    assert apply_migrations(empty_database, two_migrations) == []
    assert columns_of(empty_database, "recordings") == ["meeting_id", "language"]


def test_only_a_new_migration_is_applied(empty_database: str, two_migrations: Path) -> None:
    apply_migrations(empty_database, two_migrations)
    write(
        two_migrations,
        "00003_recordings_remember_when.sql",
        "ALTER TABLE recordings ADD COLUMN handed_over_at timestamptz;",
    )

    assert apply_migrations(empty_database, two_migrations) == ["00003_recordings_remember_when"]
    assert columns_of(empty_database, "recordings") == [
        "meeting_id",
        "language",
        "handed_over_at",
    ]


def test_a_failing_migration_leaves_nothing_of_itself(
    empty_database: str, two_migrations: Path
) -> None:
    write(
        two_migrations,
        "00003_half_done.sql",
        "ALTER TABLE recordings ADD COLUMN handed_over_at timestamptz;"
        " ALTER TABLE no_such_table ADD COLUMN x int;",
    )

    with pytest.raises(psycopg.errors.UndefinedTable):
        apply_migrations(empty_database, two_migrations)

    assert columns_of(empty_database, "recordings") == ["meeting_id", "language"]
    (two_migrations / "00003_half_done.sql").unlink()
    assert apply_migrations(empty_database, two_migrations) == []


def test_two_runs_at_once_apply_each_migration_once(
    empty_database: str, two_migrations: Path
) -> None:
    applied: list[list[str]] = []

    def apply() -> None:
        applied.append(apply_migrations(empty_database, two_migrations))

    runs = [threading.Thread(target=apply) for _ in range(2)]
    for run in runs:
        run.start()
    for run in runs:
        run.join()

    assert sorted(applied) == [
        [],
        ["00001_create_recordings", "00002_recordings_remember_their_language"],
    ]


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("1_create_recordings.sql", id="number too short"),
        pytest.param("00003-create-recordings.sql", id="dashes"),
        pytest.param("00003_Create_Recordings.sql", id="capitals"),
        pytest.param("00003_create_recordings.SQL", id="not .sql"),
        pytest.param("00002_another_second.sql", id="a number taken"),
    ],
)
def test_a_malformed_migration_is_refused_before_any_is_applied(
    empty_database: str, two_migrations: Path, name: str
) -> None:
    write(two_migrations, name, "CREATE TABLE refused (id int);")

    with pytest.raises(MalformedMigrationError, match=name):
        apply_migrations(empty_database, two_migrations)

    assert columns_of(empty_database, "recordings") == []


def test_a_missing_directory_of_migrations_is_refused(empty_database: str, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        apply_migrations(empty_database, tmp_path / "missing")


def test_a_hidden_file_among_the_migrations_is_not_one(
    empty_database: str, two_migrations: Path
) -> None:
    write(two_migrations, ".gitkeep", "")

    assert len(apply_migrations(empty_database, two_migrations)) == 2


def test_a_test_database_named_in_the_query_gives_way_to_the_new_one() -> None:
    url = (
        "postgresql://transcript:secret@127.0.0.1:5434/transcript?dbname=transcript&sslmode=disable"
    )

    assert the_url_of_another_database(url, "other") == (
        "postgresql://transcript:secret@127.0.0.1:5434/other?sslmode=disable"
    )


def test_the_other_options_of_a_test_database_keep_their_encoding() -> None:
    url = "postgresql://transcript@127.0.0.1/transcript?dbname=transcript&sslrootcert=/certs/my%20ca.pem"

    assert the_url_of_another_database(url, "other") == (
        "postgresql://transcript@127.0.0.1/other?sslrootcert=/certs/my%20ca.pem"
    )


def the_packaged_migrations_up_to(directory: Path, last: str) -> Path:
    for migration in packaged_migrations().iterdir():
        if migration.name.endswith(".sql") and migration.name <= last:
            write(directory, migration.name, migration.read_text())
    return directory


def test_a_transcription_failed_before_finished_at_was_kept_is_finished_when_it_was_created(
    empty_database: str, tmp_path: Path
) -> None:
    apply_migrations(
        empty_database,
        the_packaged_migrations_up_to(
            tmp_path, "00003_let_a_transcription_wait_before_its_next_attempt.sql"
        ),
    )
    created_at = datetime(2026, 12, 1, 10, 41, 10, tzinfo=UTC)
    with psycopg.connect(empty_database) as connection:
        connection.execute(
            "INSERT INTO transcriptions (id, meeting_id, workspace_id, status, created_at)"
            " VALUES (%s, %s, %s, 'failed', %s), (%s, %s, %s, 'queued', %s)",
            (
                *(uuid.uuid4(), FAILED_MEETING, uuid.uuid4(), created_at),
                *(uuid.uuid4(), QUEUED_MEETING, uuid.uuid4(), created_at),
            ),
        )

    apply_migrations(empty_database, packaged_migrations())

    with psycopg.connect(empty_database) as connection:
        rows = connection.execute(
            "SELECT meeting_id, finished_at FROM transcriptions ORDER BY status"
        ).fetchall()
    assert rows == [(FAILED_MEETING, created_at), (QUEUED_MEETING, None)]


@pytest.mark.parametrize(
    ("status", "finished_at"),
    [
        pytest.param("failed", None, id="failed without finished_at"),
        pytest.param(
            "queued", datetime(2026, 12, 1, 10, 44, 52, tzinfo=UTC), id="queued with finished_at"
        ),
    ],
)
def test_finished_at_is_kept_only_for_a_final_transcription(
    migrated_database: str, status: str, finished_at: datetime | None
) -> None:
    with (
        psycopg.connect(migrated_database) as connection,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        connection.execute(
            "INSERT INTO transcriptions (id, meeting_id, workspace_id, status, finished_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), status, finished_at),
        )
