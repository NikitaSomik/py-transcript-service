import re
from importlib import resources
from importlib.resources.abc import Traversable

import psycopg

_NAME = re.compile(r"(?P<number>\d{5})_[a-z0-9_]+\.sql")

# Held for the whole run, so that two runs at once apply each migration once.
_ONE_RUN_AT_A_TIME = 7_019_000_001


class MalformedMigrationError(Exception):
    pass


def packaged_migrations() -> Traversable:
    """The SQL files shipped inside the package, so that the image needs no source tree."""
    return resources.files("transcript.postgres") / "migrations"


def apply_migrations(database_url: str, directory: Traversable) -> list[str]:
    """Apply the migrations of `directory` that the database lacks, in order, each in a
    transaction of its own, and return their names."""
    migrations = _migrations_in(directory)
    applied: list[str] = []
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("SELECT pg_advisory_lock(%s)", (_ONE_RUN_AT_A_TIME,))
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " name text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {name for (name,) in connection.execute("SELECT name FROM schema_migrations")}
        for migration in migrations:
            name = migration.name.removesuffix(".sql")
            if name in done:
                continue
            with connection.transaction():
                connection.execute(migration.read_bytes())
                connection.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (name,))
            applied.append(name)
    return applied


def _migrations_in(directory: Traversable) -> list[Traversable]:
    """The migrations in the order they apply; a file that is not named as one, or that
    takes another's number, refuses them all."""
    migrations = sorted(
        (path for path in directory.iterdir() if not path.name.startswith(".")),
        key=lambda path: path.name,
    )
    named_by_number: dict[str, str] = {}
    for migration in migrations:
        name = _NAME.fullmatch(migration.name)
        if name is None:
            raise MalformedMigrationError(
                f"{migration.name} is not named as a migration:"
                " five digits, an underscore, lowercase words and .sql"
            )
        taken_by = named_by_number.setdefault(name["number"], migration.name)
        if taken_by != migration.name:
            raise MalformedMigrationError(f"{taken_by} and {migration.name} take the same number")
    return migrations
