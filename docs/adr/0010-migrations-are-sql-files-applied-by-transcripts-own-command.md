# 0010. Migrations are SQL files applied in order by Transcript's own command

- Status: accepted
- Date: YYYY-MM-DD — when the decision reached `main`, taken from git history
- Implemented in: #PR

## Context

Transcript keeps its jobs and transcripts in PostgreSQL
([0005](0005-a-transcription-is-a-job-claimed-from-postgresql-by-a-worker.md)) and talks to
it through psycopg, without an ORM. Its schema changes with the tickets, and a migration
that reached `main` may have run somewhere, so it is never edited (`bin/verify-fast`).

## Decision

- **A migration is a SQL file in `src/transcript/postgres/migrations/`, shipped inside the
  package** and read with `importlib.resources`, so that the image holds only the
  installed environment (uv's `--no-editable`, no source tree). It is named by a five-digit
  number and lowercase words (`00001_create_transcriptions.sql`); a file named otherwise, or
  a number taken twice, refuses them all before any is applied.
- **`transcript migrate` applies the files the database lacks, in order, each in a
  transaction of its own**, and records each in `schema_migrations`; a second run changes
  nothing. Two runs at once wait on an advisory lock, so each file runs once.
- **Migrations only go forward.** A mistake is undone by a new migration.
- Compose runs `migrate` before the API and the worker start.

## Alternatives considered

- **Alembic.** Revisions, downgrades and autogeneration, but it brings SQLAlchemy to a
  service with no ORM, and its migrations are Python where the schema is SQL.
- **yoyo-migrations or another small tool.** One more dependency for some fifty lines that
  a test pins.

## Consequences

- The runner is Transcript's own code, tested against a real PostgreSQL.
- No downgrade: rolling back a release that migrated means a forward fix.
- A migration that cannot run in a transaction (`CREATE INDEX CONCURRENTLY`) needs the
  runner to learn it; revisit with the first such index on a large table.
